#!/usr/bin/env python3
"""Install, start, stop, or inspect Utilities' local Starlink LaunchAgent."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils.starlink_store import monitor_state, dish_latest
from utils.starlink_clients import ROUTER_PAUSE

REVISION = "52968dffb84b9c6300ee46f629a6c87263a47baa"
LABEL = "local.utilities.starlink"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
TOOLS = ROOT / ".tools"
UPSTREAM = TOOLS / "starlink-grpc-tools"
PYTHON = TOOLS / "starlink-venv" / "bin" / "python"


def run(args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def install():
    TOOLS.mkdir(exist_ok=True)
    if not (UPSTREAM / ".git").exists():
        run(["git", "clone", "--quiet", "https://github.com/sparky8512/starlink-grpc-tools.git", UPSTREAM])
    dirty = run(["git", "-C", UPSTREAM, "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True).stdout
    if dirty.strip():
        raise RuntimeError("Upstream checkout has local changes; refusing to overwrite it")
    run(["git", "-C", UPSTREAM, "checkout", "--quiet", "--detach", REVISION])
    if not PYTHON.exists():
        venv.EnvBuilder(with_pip=True).create(PYTHON.parent.parent)
    run([PYTHON, "-m", "pip", "install", "--requirement", ROOT / "requirements-starlink.lock"])
    run([PYTHON, "-m", "pip", "check"])
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    payload = {"Label": LABEL, "ProgramArguments": [str(PYTHON), str(ROOT / "scripts" / "starlink_monitor.py")],
               "WorkingDirectory": str(ROOT), "RunAtLoad": True, "KeepAlive": True,
               # Latency-sensitive sampling must not inherit launchd background timer throttling.
               "ThrottleInterval": 10, "ExitTimeOut": 25, "ProcessType": "Interactive",
               "StandardOutPath": str(ROOT / "logs" / "starlink-launchd.log"),
               "StandardErrorPath": str(ROOT / "logs" / "starlink-launchd.log"),
               "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"}}
    if PLIST.exists():
        old = plistlib.loads(PLIST.read_bytes())
        if old.get("ProgramArguments", [])[:2] != payload["ProgramArguments"]:
            raise RuntimeError("An unrelated LaunchAgent already uses this label")
    PLIST.write_bytes(plistlib.dumps(payload))
    os.chmod(PLIST, 0o600)
    print("Installed pinned collector and LaunchAgent:", PLIST)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "start", "stop", "status", "pause-router", "resume-router"])
    args = parser.parse_args()
    domain = f"gui/{os.getuid()}"
    if args.action == "install":
        install()
    elif args.action == "start":
        if not PLIST.exists():
            raise RuntimeError("Run install first")
        present = subprocess.run(["launchctl", "print", f"{domain}/{LABEL}"], capture_output=True)
        if present.returncode:
            run(["launchctl", "bootstrap", domain, PLIST])
        else:
            run(["launchctl", "kickstart", f"{domain}/{LABEL}"])
        print("Starlink collection enabled for this macOS user")
    elif args.action == "stop":
        present = subprocess.run(["launchctl", "print", f"{domain}/{LABEL}"], capture_output=True)
        if present.returncode == 0:
            run(["launchctl", "bootout", f"{domain}/{LABEL}"])
        print("Starlink collection stopped; history retained")
    elif args.action in ('pause-router', 'resume-router'):
        from utils.starlink_store import add_event
        if args.action == 'pause-router':
            ROUTER_PAUSE.parent.mkdir(parents=True, exist_ok=True)
            ROUTER_PAUSE.write_text('Router gRPC suspended for watchdog isolation test.\n')
            ROUTER_PAUSE.chmod(0o600)
        else:
            ROUTER_PAUSE.unlink(missing_ok=True)
        add_event(args.action, kind='router_diagnostics_mode')
        print('Router gRPC paused; dish and probes continue' if ROUTER_PAUSE.exists()
              else 'Router gRPC enabled; supervisor applies the change within one cycle')
    else:
        latest = dish_latest()
        # Exclude dish IDs, location and unrelated debug fields from terminal output.
        print(json.dumps({"monitor": monitor_state(),
                          "dish": {key: latest.get(key) for key in
                                   ("time", "state", "pop_ping_latency_ms", "pop_ping_drop_rate")}}, indent=2))


if __name__ == "__main__":
    main()
