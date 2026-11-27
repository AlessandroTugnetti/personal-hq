"""Local telemetry storage and bounded, read-only dashboard queries.

Dish data uses the unmodified upstream SQLite schema. Probes and annotations
live separately so upstream schema migrations cannot overwrite them.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time

from config.paths import get_paths
from utils.starlink_archive import telemetry_query, archive_path, archive_lock, quote

DATA = get_paths().data_dir / "starlink"
DISH_DB = DATA / "dish.sqlite3"
MONITOR_DB = DATA / "monitor.sqlite3"


def connect_monitor(path: Path = MONITOR_DB) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=100")
    conn.execute("PRAGMA journal_size_limit=65536")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS probes (
            session TEXT NOT NULL, target TEXT NOT NULL, sequence INTEGER NOT NULL,
            time_ms INTEGER NOT NULL, rtt_ms REAL, success INTEGER NOT NULL,
            PRIMARY KEY(session, target, sequence)
        );
        CREATE INDEX IF NOT EXISTS probes_time ON probes(time_ms);
        CREATE TABLE IF NOT EXISTS events (
            time_ms INTEGER NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS events_time ON events(time_ms);
        CREATE TABLE IF NOT EXISTS monitor_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    return conn


def save_state(conn: sqlite3.Connection, **values) -> None:
    conn.executemany("INSERT OR REPLACE INTO monitor_state VALUES (?, ?)",
                     [(key, json.dumps(value)) for key, value in values.items()])


def save_probes(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    # A very late reply can replace its earlier timeout, never double-count it.
    conn.executemany("INSERT OR REPLACE INTO probes VALUES (?, ?, ?, ?, ?, ?)", rows)


def add_event(note: str, kind: str = "video_freeze", path: Path = MONITOR_DB,
              timestamp_ms: int | None = None) -> None:
    with connect_monitor(path) as conn:
        conn.execute("INSERT INTO events VALUES (?, ?, ?)",
                     (timestamp_ms if timestamp_ms is not None else time.time_ns() // 1_000_000,
                      kind, note.strip()[:500]))


def read_query(path: Path, sql: str, params=()) -> list[dict]:
    if not path.exists():
        return []
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params)]


def monitor_state(path: Path = MONITOR_DB) -> dict:
    return {row["key"]: json.loads(row["value"])
            for row in read_query(path, "SELECT key, value FROM monitor_state")}


def dish_latest(path: Path = DISH_DB) -> dict:
    if not path.exists():
        return {}
    tables = {r["name"] for r in read_query(path, "SELECT name FROM sqlite_master WHERE type='table'")}
    if "status" not in tables:
        return {}
    rows = read_query(path, 'SELECT * FROM status ORDER BY "time" DESC LIMIT 1')
    if not rows and archive_path(path).exists():
        rows = telemetry_query(path, 'status', 0, 32_503_680_000, 'SELECT * FROM status ORDER BY time DESC LIMIT 1')
    return rows[0] if rows else {}


def history_summary(start: float, end: float, path: Path = DISH_DB) -> dict:
    rows = telemetry_query(path, 'history', start, end, '''SELECT COUNT(*) samples, MIN(time) first_time,
        MAX(time) last_time, AVG(pop_ping_drop_rate) drop_fraction,
        AVG(pop_ping_latency_ms) latency_ms, MAX(pop_ping_latency_ms) max_latency_ms,
        SUM(CASE WHEN pop_ping_drop_rate > 0 THEN 1 ELSE 0 END) impaired_seconds,
        SUM(CASE WHEN pop_ping_drop_rate >= 1 THEN 1 ELSE 0 END) full_drop_seconds,
        SUM(downlink_throughput_bps) / 8.0 download_bytes,
        SUM(uplink_throughput_bps) / 8.0 upload_bytes
        FROM history WHERE time >= ? AND time < ?''', (start, end))
    return rows[0] if rows else {}


def history_series(start: float, end: float, bucket: int = 1, path: Path = DISH_DB) -> list[dict]:
    if bucket < 1:
        raise ValueError("Native dish history has one-second resolution")
    if (end - start) / bucket > 110_000:
        raise ValueError("Choose a shorter interval or a coarser chart resolution")
    return telemetry_query(path, 'history', start, end, '''SELECT CAST(FLOOR(time / CAST(? AS DOUBLE)) AS BIGINT) * ? AS time,
        COUNT(*) samples, COUNT(pop_ping_latency_ms) latency_samples, AVG(pop_ping_latency_ms) latency_ms,
        MAX(pop_ping_latency_ms) max_latency_ms,
        AVG(pop_ping_drop_rate) * 100 loss_pct,
        MAX(pop_ping_drop_rate) * 100 worst_loss_pct,
        SUM(CASE WHEN pop_ping_drop_rate >= 1 THEN 1 ELSE 0 END) full_drop_seconds,
        AVG(downlink_throughput_bps) / 1000000 download_mbps,
        AVG(uplink_throughput_bps) / 1000000 upload_mbps,
        AVG(power_w) power_w
        FROM history WHERE time >= ? AND time < ? GROUP BY 1 ORDER BY 1''',
                      (bucket, bucket, start, end))


def probe_series(start_ms: int, end_ms: int, bucket_ms: int = 1000,
                 path: Path = MONITOR_DB) -> list[dict]:
    if bucket_ms < 100 or (end_ms - start_ms) / bucket_ms > 110_000:
        raise ValueError("Choose a shorter interval for sub-second probe charts")
    if bucket_ms == 100:
        return telemetry_query(path, 'probes', start_ms, end_ms, '''SELECT time_ms, target, 1 samples,
            success latency_samples, rtt_ms latency_ms, rtt_ms max_latency_ms, (1-success)*100 loss_pct
            FROM probes WHERE time_ms >= ? AND time_ms < ? ORDER BY time_ms''',
                          (start_ms, end_ms))
    return telemetry_query(path, 'probes', start_ms, end_ms, '''SELECT CAST(FLOOR(time_ms / CAST(? AS DOUBLE)) AS BIGINT) * ? AS time_ms,
        target, COUNT(*) samples, COUNT(rtt_ms) latency_samples, AVG(rtt_ms) latency_ms, MAX(rtt_ms) max_latency_ms,
        (1 - AVG(success)) * 100 loss_pct FROM probes
        WHERE time_ms >= ? AND time_ms < ? GROUP BY 1, target ORDER BY 1''',
                      (bucket_ms, bucket_ms, start_ms, end_ms))


def events(start_ms: int, end_ms: int, path: Path = MONITOR_DB) -> list[dict]:
    return read_query(path, "SELECT * FROM events WHERE time_ms >= ? AND time_ms < ? ORDER BY time_ms DESC",
                      (start_ms, end_ms))


def loss_episodes(start: float, end: float, path: Path = DISH_DB) -> list[dict]:
    """Contiguous full-loss seconds, split across missing data or counter resets.

    These are measured full ping-loss episodes, not a claim about their cause.
    """
    return telemetry_query(path, 'history', start, end, '''WITH lost AS (
        SELECT time, id, counter,
            time - ROW_NUMBER() OVER (PARTITION BY id ORDER BY time) AS grp
        FROM history WHERE time >= ? AND time < ? AND pop_ping_drop_rate >= 1
    ) SELECT MIN(time) time, COUNT(*) AS "seconds" FROM lost GROUP BY id, grp, time-counter
      ORDER BY time DESC LIMIT 200''', (start, end))


def available_range(table: str, path: Path) -> dict:
    """Storage bounds without scanning or joining a decade of primary keys."""
    if not path.exists() and not archive_path(path).exists():
        return {}
    clock = "time_ms" if table == "probes" else "time"
    bounds = []
    with archive_lock(path):
        if path.exists() and read_query(path, "SELECT name FROM sqlite_master WHERE name=?", (table,)):
            row = read_query(path, f"SELECT MIN({quote(clock)}) first_time, MAX({quote(clock)}) last_time FROM {quote(table)}")[0]
            bounds.append((row['first_time'], row['last_time']))
        if archive_path(path).exists():
            import duckdb
            with duckdb.connect(str(archive_path(path)), read_only=True) as cold:
                exists = cold.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name=?", [table]).fetchall()[0][0]
                if exists:
                    bounds.extend(cold.execute(f"SELECT MIN({quote(clock)}), MAX({quote(clock)}) FROM {quote(table)}").fetchall())
    first = [a for a, _ in bounds if a is not None]
    last = [b for _, b in bounds if b is not None]
    return {'first_time': min(first), 'last_time': max(last)} if first else {}


def archive_bytes(directory: Path = DATA) -> int:
    return sum(p.stat().st_size for p in directory.glob("*")
               if p.is_file() and (".sqlite3" in p.name or ".duckdb" in p.name))
