"""Router/client telemetry, preserved losslessly alongside the dish archive.

No gRPC dependency in this module: the dashboard reads the collector's local
database. RX/TX keep the router API's naming, not an assumed Internet direction.
"""
from __future__ import annotations

import base64
import json
import math
from pathlib import Path
import sqlite3
import time
import zlib

from utils.starlink_store import DATA, read_query
from utils.starlink_archive import telemetry_query

ROUTER_DB = DATA / 'router.sqlite3'
ROUTER_PAUSE = DATA / 'router-diagnostics.paused'


def scrub(value):
    """Never retain router credentials/config, including future firmware keys."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()
                if k.lower() != 'config' and not any(
                    part in k.lower() for part in ('password', 'secret', 'token', 'private_key', 'credential'))}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def packed(value):
    return zlib.compress(json.dumps(scrub(value), separators=(',', ':'), allow_nan=False).encode(), 6)


def unpacked(value):
    return json.loads(zlib.decompress(value))


def connect(path: Path = ROUTER_DB):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    path.chmod(0o600)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA journal_size_limit=65536')
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS router_state (key TEXT PRIMARY KEY, payload BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS router_samples (time REAL PRIMARY KEY, payload BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS client_history (
            time REAL NOT NULL, client_key TEXT NOT NULL, payload BLOB NOT NULL,
            PRIMARY KEY(time, client_key));
        CREATE TABLE IF NOT EXISTS client_samples (
            time REAL NOT NULL, client_key TEXT NOT NULL, name TEXT, interface TEXT,
            role TEXT, associated INTEGER, rssi REAL, snr REAL,
            rx_mbps REAL, tx_mbps REAL, rx_bytes INTEGER, tx_bytes INTEGER,
            link_rx_mbps REAL, link_tx_mbps REAL, associated_s REAL,
            payload BLOB NOT NULL, PRIMARY KEY(time, client_key));
        CREATE INDEX IF NOT EXISTS clients_by_device ON client_samples(client_key, time);
    ''')
    return conn


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def nonnegative(value):
    result = number(value)
    return result if result is not None and result >= 0 else None


def client_key(client):
    return str(client.get('mac_address') or client.get('device_id') or client.get('client_id') or '')


def normalize(client):
    rx, tx = client.get('rx_stats', {}), client.get('tx_stats', {})
    # active is false even for associated, working clients on some firmware.
    # A lease alone also does not establish that a device is online.
    valid_rx, valid_tx = client.get('rx_stats_valid') is True, client.get('tx_stats_valid') is True
    associated_s = number(client.get('associated_time_s'))
    interface = client.get('iface', 'UNKNOWN')
    wireless = interface.startswith('RF_')
    associated = bool(wireless and (valid_rx or valid_tx) and associated_s and associated_s > 0)
    rssi = number(client.get('signal_strength')) if associated else None
    # Zero dBm is a protobuf default, not a plausible received Wi-Fi signal.
    if rssi is not None and not -127 <= rssi < 0:
        rssi = None
    snr = number(client.get('snr')) if associated else None
    if snr == 0:
        snr = None
    return {
        'client_key': client_key(client),
        'name': client.get('given_name') or client.get('name') or client.get('ip_address') or 'Dispositivo senza nome',
        'interface': interface, 'role': client.get('role', 'UNKNOWN'),
        'associated': int(associated), 'rssi': rssi, 'snr': snr,
        'rx_mbps': nonnegative(rx.get('throughput_mbps_last_15s_avg')) if valid_rx else None,
        'tx_mbps': nonnegative(tx.get('throughput_mbps_last_15s_avg')) if valid_tx else None,
        'rx_bytes': int(rx['bytes']) if valid_rx and nonnegative(rx.get('bytes')) is not None else None,
        'tx_bytes': int(tx['bytes']) if valid_tx and nonnegative(tx.get('bytes')) is not None else None,
        'link_rx_mbps': nonnegative(rx.get('rate_mbps_last_15s')) if valid_rx else None,
        'link_tx_mbps': nonnegative(tx.get('rate_mbps_last_15s')) if valid_tx else None,
        'associated_s': associated_s if associated else None,
    }


def state(conn, key, value):
    conn.execute('INSERT OR REPLACE INTO router_state VALUES (?, ?)', (key, packed(value)))


def write_snapshot(conn, clients, timestamp=None):
    now = time.time() if timestamp is None else timestamp
    cleaned = scrub(clients)
    snapshot = {'time': now, 'clients': cleaned}
    state(conn, 'clients', snapshot)
    columns = ['client_key', 'name', 'interface', 'role', 'associated', 'rssi', 'snr',
               'rx_mbps', 'tx_mbps', 'rx_bytes', 'tx_bytes', 'link_rx_mbps', 'link_tx_mbps', 'associated_s']
    for client in cleaned:
        row = normalize(client)
        if not row['client_key']:
            continue
        conn.execute('INSERT OR REPLACE INTO client_samples VALUES (' + ','.join(['?']*16) + ')',
                     (now, *(row[k] for k in columns), packed(client)))


def write_history(conn, key, history, timestamp=None):
    now = time.time() if timestamp is None else timestamp
    value = {'time': now, 'history': history}
    state(conn, 'history:'+key, value)
    conn.execute('INSERT OR REPLACE INTO client_history VALUES (?, ?, ?)', (now, key, packed(history)))


def latest(key='clients', path: Path = ROUTER_DB):
    rows = read_query(path, 'SELECT payload FROM router_state WHERE key=?', (key,))
    return unpacked(rows[0]['payload']) if rows else {}


def inventory(start, end, path: Path = ROUTER_DB):
    return telemetry_query(path, 'client_samples', start, end, '''
        WITH ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY client_key ORDER BY time DESC) latest_row,
            MIN(time) OVER (PARTITION BY client_key) first_seen,
            COUNT(*) OVER (PARTITION BY client_key) samples
            FROM client_samples WHERE time >= ? AND time < ?)
        SELECT client_key, name, payload, time last_seen, first_seen, samples
        FROM ranked WHERE latest_row=1 ORDER BY last_seen DESC''', (start, end))


def series(key, start, end, bucket=5, path: Path = ROUTER_DB):
    if bucket < 5 or end <= start or (end-start)/bucket > 110_000:
        raise ValueError('Scegli un intervallo più breve o una risoluzione maggiore.')
    return telemetry_query(path, 'client_samples', start, end, '''
        SELECT FLOOR(time / ?) * ? time, COUNT(*) samples,
        AVG(rx_mbps) rx_mbps, AVG(tx_mbps) tx_mbps, AVG(rssi) rssi,
        MIN(rssi) worst_rssi, AVG(snr) snr, AVG(link_rx_mbps) link_rx_mbps,
        AVG(link_tx_mbps) link_tx_mbps, MAX(associated_s) associated_s,
        SUM(associated) associated_samples
        FROM client_samples WHERE client_key=? AND time>=? AND time<?
        GROUP BY 1 ORDER BY 1''', (bucket, bucket, key, start, end))


def sample_summary(key, start, end, path: Path = ROUTER_DB):
    # Counter differences, not average rate * missing wall time. Never count
    # negative resets, long collection gaps, or a new association as transfer.
    rows = telemetry_query(path, 'client_samples', start, end, '''
        WITH ordered AS (
            SELECT *, LAG(time) OVER w prev_time, LAG(rx_bytes) OVER w prev_rx,
            LAG(tx_bytes) OVER w prev_tx, LAG(associated_s) OVER w prev_associated
            FROM client_samples WHERE client_key=? AND time>=? AND time<?
            WINDOW w AS (ORDER BY time))
        SELECT COUNT(*) samples, MIN(time) first_time, MAX(time) last_time,
            MIN(rssi) worst_rssi, AVG(rssi) mean_rssi,
            SUM(CASE WHEN time-prev_time<=20 AND associated_s>=prev_associated
                AND rx_bytes>=prev_rx THEN rx_bytes-prev_rx ELSE NULL END) observed_rx_bytes,
            SUM(CASE WHEN time-prev_time<=20 AND associated_s>=prev_associated
                AND tx_bytes>=prev_tx THEN tx_bytes-prev_tx ELSE NULL END) observed_tx_bytes
        FROM ordered''', (key, start, end))
    return rows[0] if rows else {}


def history_frame_data(history):
    """Return native ring samples by counter, without inventing UTC timing."""
    values = {}
    for key in ('tx_throughput_mbps', 'rx_throughput_mbps', 'rx_rate_mbps', 'throughput_limited'):
        if history.get(key):
            values[key] = history[key]
    rssi = history.get('rssi')
    if rssi:
        raw = base64.b64decode(rssi)
        values['rssi'] = [n-256 if n > 127 else n for n in raw]
    current = int(history.get('current', 0))
    length = max((len(v) for v in values.values()), default=0)
    if not length:
        return []
    # Firmware uses circular arrays; current is the next write position.
    # Each available series is independently rotated and right-aligned.
    output = [{'counter': current-length+i} for i in range(length)]
    for name, data in values.items():
        size = len(data)
        ordered = data[current % size:] + data[:current % size]
        # Early boot buffers contain unwritten entries before counter zero.
        for i, value in enumerate(ordered):
            output[length-size+i][name] = value
    return [row for row in output if row['counter'] >= 0]
