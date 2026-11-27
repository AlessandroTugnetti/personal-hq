#!/usr/bin/env python3
"""Supervise the pinned upstream collector and macOS 100 ms ICMP probes.

Probe timestamps are UTC host receipt times in milliseconds. They are not dish
timestamps or measurements of another device’s Wi-Fi. No speed tests are run.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils.starlink_store import DATA, DISH_DB, MONITOR_DB, connect_monitor, save_probes, save_state
from utils.starlink_clients import ROUTER_PAUSE

UPSTREAM = ROOT / ".tools" / "starlink-grpc-tools"
STOP = threading.Event()
REPLY = re.compile(r"icmp_seq=(\d+).*?time[=<]([\d.]+)\s*ms")
TIMEOUT = re.compile(r"Request timeout for icmp_seq\s+(\d+)")


def parse_ping(line: str) -> tuple[int, float | None, int] | None:
    match = REPLY.search(line)
    if match:
        return int(match[1]), float(match[2]), 1
    match = TIMEOUT.search(line)
    if match:
        return int(match[1]), None, 0
    return None


def extend_sequence(sequence: int, highest: int) -> int:
    """Unwrap ping's 16-bit sequence, including late replies across the wrap."""
    if highest < 0:
        return sequence
    return sequence + ((highest - sequence + 32768) // 65536) * 65536


def gateway() -> str | None:
    try:
        result = subprocess.run(["/sbin/route", "-n", "get", "default"],
                                capture_output=True, text=True, timeout=3)
        match = re.search(r"gateway:\s+(\d+\.\d+\.\d+\.\d+)", result.stdout)
        return match[1] if result.returncode == 0 and match else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def router_diagnostics_command(router, pause_path=ROUTER_PAUSE):
    """A diagnostic baseline must issue no router gRPC requests at all."""
    if not router or pause_path.exists():
        return None
    return [sys.executable, '-u', str(ROOT / 'scripts/starlink_router.py'),
            '--address', f'{router}:9000']


def pipe_reader(process, target, session, rows, logger):
    highest = -1
    try:
        for line in process.stdout:
            parsed = parse_ping(line) if target else None
            if parsed:
                seq, rtt, success = parsed
                seq = extend_sequence(seq, highest)
                highest = max(highest, seq)
                row = (session, target, seq, time.time_ns() // 1_000_000, rtt, success)
                rows.put(row, timeout=5)
            elif line.strip():
                logger.info(json.dumps({"source": target or "dish", "message": line.strip()[:500]}))
    except (OSError, ValueError, queue.Full):
        logger.exception("Reader stopped")


def start_process(command, target, rows, logger):
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, bufsize=1, env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                                                         "LC_ALL": "C", "PYTHONUNBUFFERED": "1"})
    reader = threading.Thread(target=pipe_reader,
                              args=(process, target, uuid.uuid4().hex, rows, logger), daemon=True)
    reader.start()
    return process, reader


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe-interval", type=float, default=0.1)
    args = parser.parse_args()
    if args.probe_interval < 0.1:
        parser.error("macOS non-root probes require an interval of at least 0.1 seconds")
    DATA.mkdir(parents=True, exist_ok=True)
    lock = (DATA / "collector.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Starlink collector is already running", file=sys.stderr)
        return 2
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    logger = logging.getLogger("starlink")
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(log_dir / "starlink-collector.log", maxBytes=2_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logger.addHandler(handler)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: STOP.set())
    rows = queue.Queue(maxsize=20_000)
    children = {}
    retries = {}
    conn = connect_monitor()
    started_ms = time.time_ns() // 1_000_000
    save_state(conn, started_ms=started_ms, stopped_ms=None, pid=__import__("os").getpid(),
               probe_interval_ms=round(args.probe_interval * 1000), dish_interval_ms=1000)
    conn.execute("INSERT INTO events VALUES (?, 'collector_start', '')", (started_ms,))
    conn.commit()
    logger.info(json.dumps({"event": "collector_start", "probe_interval": args.probe_interval}))
    last_gateway_check = 0
    router = None
    try:
        while not STOP.is_set():
            now = time.monotonic()
            if now - last_gateway_check > 30:
                router = gateway()
                last_gateway_check = now
            commands = {"archive": [str(ROOT / ".venv/bin/python"), str(ROOT / "scripts/starlink_archive.py"), "--loop", "300"], "dish": [sys.executable, "-u", str(UPSTREAM / "dish_grpc_sqlite.py"),
                                  "-t", "1", str(DISH_DB), "status", "bulk_history"],
                        "internet": ["/sbin/ping", "-n", "-i", str(args.probe_interval),
                                     "-W", "1000", "-s", "24", "1.1.1.1"]}
            if router:
                commands["router"] = ["/sbin/ping", "-n", "-i", str(args.probe_interval),
                                       "-W", "1000", "-s", "24", router]
            router_command = router_diagnostics_command(router)
            if router_command:
                commands['clients'] = router_command
            for key in list(children):
                process, reader, old_command = children[key]
                if key not in commands or old_command != commands[key]:
                    stop_process(process)
                    reader.join(timeout=2)
                    del children[key]
            for key, command in commands.items():
                child = children.get(key)
                if child and child[0].poll() is not None:
                    logger.warning(json.dumps({"event": "child_exit", "child": key,
                                               "exit_code": child[0].returncode}))
                    child[1].join(timeout=2)
                    del children[key]
                    retries[key] = now + 10
                if key not in children and now >= retries.get(key, 0):
                    try:
                        process, reader = start_process(command, key if key in ("router", "internet") else None, rows, logger)
                        children[key] = process, reader, command
                    except OSError:
                        logger.exception("Could not start %s", key)
                        retries[key] = now + 10
            batch = []
            while len(batch) < 10_000:
                try:
                    batch.append(rows.get_nowait())
                except queue.Empty:
                    break
            with conn:
                save_probes(conn, batch)
                save_state(conn, heartbeat_ms=time.time_ns() // 1_000_000, router=router,
                           router_diagnostics_paused=ROUTER_PAUSE.exists(),
                           children={key: child[0].poll() is None for key, child in children.items()})
            STOP.wait(1)
    except Exception:
        logger.exception("Collector failed; launchd will retry")
        return 1
    finally:
        for process, reader, _ in children.values():
            stop_process(process)
            reader.join(timeout=2)
        batch = []
        while not rows.empty():
            batch.append(rows.get_nowait())
        with conn:
            save_probes(conn, batch)
            ended_ms = time.time_ns() // 1_000_000
            save_state(conn, stopped_ms=ended_ms)
            conn.execute("INSERT INTO events VALUES (?, 'collector_stop', '')", (ended_ms,))
        conn.close()
        logger.info(json.dumps({"event": "collector_stop"}))
        lock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
