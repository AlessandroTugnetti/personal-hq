"""Synthetic telemetry regressions; never access the dish or private ledgers."""
import importlib.util
from pathlib import Path
import sqlite3
from datetime import date, datetime

import pytest
import pandas as pd

from utils import starlink_store as store


def dish_fixture(tmp_path):
    path = tmp_path / "dish.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute('''CREATE TABLE history (time INTEGER, id TEXT, counter INTEGER,
            pop_ping_latency_ms REAL, pop_ping_drop_rate REAL,
            downlink_throughput_bps REAL, uplink_throughput_bps REAL, power_w REAL,
            PRIMARY KEY(time,id))''')
        for when, loss in [(100, 0), (101, 1), (102, 1), (105, 1), (106, 0)]:
            conn.execute("INSERT INTO history VALUES (?,?,?,?,?,?,?,?)",
                         (when, "synthetic", when, None if loss else 20, loss, 1e6, 2e5, 30))
    return path


def test_native_loss_summary_preserves_missing_seconds_and_splits_episodes(tmp_path):
    path = dish_fixture(tmp_path)
    summary = store.history_summary(100, 107, path)
    assert summary["samples"] == 5  # missing seconds are not invented
    assert summary["full_drop_seconds"] == 3
    assert summary["latency_ms"] == 20  # absent RTT on full loss stays absent
    assert store.loss_episodes(100, 107, path) == [
        {"time": 105, "seconds": 1}, {"time": 101, "seconds": 2}]
    rows = store.history_series(100, 107, 1, path)
    assert [r["time"] for r in rows] == [100, 101, 102, 105, 106]
    assert rows[0]["download_mbps"] == 1
    assert store.history_series(100, 107, 5, path)[0]["worst_loss_pct"] == 100


def test_probes_keep_millisecond_samples_and_replace_late_timeout(tmp_path):
    path = tmp_path / "monitor.sqlite3"
    with store.connect_monitor(path) as conn:
        store.save_probes(conn, [("run", "router", 0, 100_123, None, 0),
                                 ("run", "router", 0, 100_129, 1.234, 1),
                                 ("run", "router", 1, 100_151, 2.345, 1)])
    raw = store.probe_series(100_000, 101_000, 100, path)
    assert len(raw) == 2
    assert [r["time_ms"] for r in raw] == [100_129, 100_151]
    assert raw[0]["latency_ms"] == 1.234
    assert all(r["loss_pct"] == 0 for r in raw)
    grouped = store.probe_series(100_000, 101_000, 1000, path)
    assert grouped[0]["samples"] == 2
    assert grouped[0]["max_latency_ms"] == 2.345


def test_empty_reads_do_not_create_databases_and_event_time_is_preserved(tmp_path):
    path = tmp_path / "missing.sqlite3"
    assert store.dish_latest(path) == {}
    assert store.history_series(0, 10, path=path) == []
    assert not path.exists()
    store.add_event("synthetic freeze", path=path, timestamp_ms=123456)
    assert store.events(0, 123457, path)[0] == {
        "time_ms": 123456, "kind": "video_freeze", "note": "synthetic freeze"}


def test_invalid_resolution_and_large_native_queries_are_bounded(tmp_path):
    path = dish_fixture(tmp_path)
    with pytest.raises(ValueError):
        store.history_series(0, 1000, 0, path)
    with pytest.raises(ValueError):
        store.history_series(0, 1_000_000, 1, path)
    with pytest.raises(ValueError):
        store.probe_series(0, 1_000_000_000, 100, path)


def test_ping_parser_preserves_rtt_precision_and_does_not_invent_samples():
    path = Path(__file__).resolve().parents[1] / "scripts" / "starlink_monitor.py"
    spec = importlib.util.spec_from_file_location("starlink_monitor_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.parse_ping("32 bytes: icmp_seq=12 ttl=64 time=1.234 ms") == (12, 1.234, 1)
    assert module.parse_ping("Request timeout for icmp_seq 13") == (13, None, 0)
    assert module.parse_ping("PING router: 24 data bytes") is None
    assert module.extend_sequence(0, 65535) == 65536
    assert module.extend_sequence(1, 65536) == 65537
    assert module.extend_sequence(65535, 65537) == 65535
    assert module.extend_sequence(0, 131071) == 131072


def test_calendar_bounds_preserve_dst_leap_year_and_repeated_hour():
    from app.starlink_periods import period_bounds
    spring = period_bounds("Day", date(2026, 3, 29))
    autumn = period_bounds("Day", date(2026, 10, 25))
    assert spring[1].timestamp() - spring[0].timestamp() == 23*3600
    assert autumn[1].timestamp() - autumn[0].timestamp() == 25*3600
    first = period_bounds("Hour", date(2026, 10, 25), 2, 0)
    second = period_bounds("Hour", date(2026, 10, 25), 2, 1)
    assert first[1].timestamp() == second[0].timestamp()
    assert second[1].timestamp() - second[0].timestamp() == 3600
    with pytest.raises(ValueError, match="does not exist"):
        period_bounds("Hour", date(2026, 3, 29), 2)
    feb = period_bounds("Month", date(2024, 2, 17))
    assert feb[0].day == 1 and feb[1].date() == date(2024, 3, 1)
    assert (feb[1]-feb[0]).days == 29
    year = period_bounds("Year", date(2024, 8, 1))
    assert year[0].date() == date(2024, 1, 1)
    assert year[1].date() == date(2025, 1, 1)


def test_period_profiles_weight_original_samples_preserve_peaks_and_unknown_slots():
    from app.starlink_periods import profile, TZ
    base = int(datetime(2026, 10, 28, 12, tzinfo=TZ).timestamp())
    rows = [{"time": base, "samples": 100, "latency_samples": 1, "latency_ms": 10,
             "max_latency_ms": 10, "loss_pct": 0, "full_drop_seconds": 0},
            {"time": base+3600, "samples": 900, "latency_samples": 9, "latency_ms": 100,
             "max_latency_ms": 300, "loss_pct": 50, "full_drop_seconds": 3}]
    mean = profile(rows, "Month", "latency_ms").set_index("slot")["value"]
    assert mean[28] == 91
    assert mean[27] != mean[27]
    assert profile(rows, "Month", "loss_pct").iloc[27].value == 45
    assert profile(rows, "Month", "max_latency_ms").iloc[27].value == 300
    assert profile(rows, "Month", "full_drop_seconds").iloc[27].value == 3


def test_lossless_archive_keeps_all_values_nulls_precision_and_late_replies(tmp_path):
    from utils.starlink_archive import archive_database, telemetry_query, archive_path
    path = tmp_path / "monitor.sqlite3"
    with store.connect_monitor(path) as conn:
        store.save_probes(conn, [("old", "router", i, 100_123+i*104, None if i == 2 else 1.234567890123, int(i != 2)) for i in range(10)])
    before = store.probe_series(0, 200000, 100, path)
    assert archive_database(path, 100.6, vacuum=True) == {"probes": 5}
    assert archive_path(path).exists()
    assert store.probe_series(0, 200000, 100, path) == before
    # Late timeout correction changes its timestamp across the cold/hot boundary.
    with store.connect_monitor(path) as conn:
        store.save_probes(conn, [("old", "router", 2, 100_999, 9.876543210987, 1)])
    rows = store.probe_series(0, 200000, 100, path)
    assert len(rows) == 10
    assert sum(r["latency_ms"] == 9.876543210987 for r in rows) == 1
    assert not any(r["time_ms"] == 100331 for r in rows)
    assert archive_database(path, 200) == {"probes": 6}
    assert store.probe_series(0, 200000, 100, path) == rows
    assert archive_database(path, 200) == {"probes": 0}
    raw = telemetry_query(path, "probes", 0, 200000, "SELECT * FROM probes ORDER BY sequence")
    assert len(raw) == 10 and raw[2]["rtt_ms"] == 9.876543210987


def test_archived_dish_queries_and_ten_year_old_period_remain_identical(tmp_path):
    from utils.starlink_archive import archive_database, telemetry_query
    from app.starlink_periods import profile
    path = dish_fixture(tmp_path)
    summary = store.history_summary(100, 107, path)
    episodes = store.loss_episodes(100, 107, path)
    series = store.history_series(100, 107, 5, path)
    original = telemetry_query(path, "history", 0, 1000, "SELECT * FROM history ORDER BY time")
    archive_database(path, 104, vacuum=True)
    assert store.history_summary(100, 107, path) == summary
    assert store.loss_episodes(100, 107, path) == episodes
    assert store.history_series(100, 107, 5, path) == series
    archive_database(path, 10*366*86400)
    assert telemetry_query(path, "history", 0, 1000, "SELECT * FROM history ORDER BY time") == original
    assert store.history_summary(100, 107, path)["download_bytes"] == 625000
    assert profile(store.history_series(100, 107, 5, path), "Year", "latency_ms").equals(profile(series, "Year", "latency_ms"))
    assert store.available_range('history', path) == {'first_time': 100, 'last_time': 106}


def test_failed_archive_verification_never_removes_originals(tmp_path, monkeypatch):
    import pyarrow as pa
    from utils import starlink_archive as archive
    path = dish_fixture(tmp_path)
    before = store.history_series(100, 107, 1, path)
    original = archive.arrow_rows
    def corrupt(info, rows):
        table = original(info, rows)
        # Duplicate a primary key in the transfer, forcing verification to fail.
        return pa.concat_tables([table, table.slice(0, 1)])
    monkeypatch.setattr(archive, 'arrow_rows', corrupt)
    with pytest.raises(ValueError, match='verification failed'):
        archive.archive_database(path, 200)
    # The persisted archive transaction was rolled back; the hot originals survive.
    monkeypatch.setattr(archive, 'arrow_rows', original)
    assert store.history_series(100, 107, 1, path) == before


def test_archive_compresses_original_samples_and_preserves_other_tables(tmp_path):
    from utils.starlink_archive import archive_database, telemetry_query
    path = tmp_path / 'monitor.sqlite3'
    with store.connect_monitor(path) as conn:
        store.save_probes(conn, [('synthetic-session', 'router', i, 1790000000123+i*104, 1.234567+i%31/1000, 1) for i in range(60000)])
        conn.execute('CREATE TABLE extra (time INTEGER, id TEXT, optional REAL, payload BLOB, PRIMARY KEY(time,id))')
        conn.execute('INSERT INTO extra VALUES (1, ?, NULL, ?)', ('synthetic', b'\x00\xff'))
    before = store.archive_bytes(tmp_path)
    archive_database(path, 2000000000, vacuum=True)
    after = store.archive_bytes(tmp_path)
    assert after < before/2
    rows = telemetry_query(path, 'probes', 0, 2000000000000, 'SELECT COUNT(*) n, MIN(time_ms) first_time, MAX(sequence) last_sequence FROM probes')
    assert rows == [{'n': 60000, 'first_time': 1790000000123, 'last_sequence': 59999}]
    assert telemetry_query(path, 'extra', 0, 10, 'SELECT * FROM extra') == [{'time': 1, 'id': 'synthetic', 'optional': None, 'payload': b'\x00\xff'}]


def test_archive_recovery_deduplicates_committed_copies_and_evolves_schema(tmp_path):
    from utils.starlink_archive import archive_database, telemetry_query
    path = dish_fixture(tmp_path)
    before = store.history_summary(100, 107, path)
    with sqlite3.connect(path) as conn:
        original = conn.execute('SELECT * FROM history').fetchall()
    archive_database(path, 200)
    # Simulate restart after cold commit but before removal of hot originals.
    with sqlite3.connect(path) as conn:
        conn.executemany('INSERT INTO history VALUES (?,?,?,?,?,?,?,?)', original)
    assert store.history_summary(100, 107, path) == before
    archive_database(path, 200)
    assert store.history_summary(100, 107, path) == before
    # New upstream columns are added without dropping older samples or fields.
    with sqlite3.connect(path) as conn:
        conn.execute('ALTER TABLE history ADD COLUMN new_sensor REAL')
        conn.execute('INSERT INTO history VALUES (?,?,?,?,?,?,?,?,?)', (201, 'synthetic', 201, 17.123456789, 0, 1e6, 2e5, 30, 12.345678901))
    archive_database(path, 300)
    rows = telemetry_query(path, 'history', 0, 300, 'SELECT time, new_sensor FROM history ORDER BY time')
    assert len(rows) == 6
    assert rows[0]['new_sensor'] is None
    assert rows[-1]['new_sensor'] == 12.345678901
    # Cold files alone still expose the historical dataset to the dashboard.
    path.unlink()
    assert store.history_summary(100, 107, path) == before


def test_modern_epoch_probe_buckets_do_not_round_or_lose_milliseconds(tmp_path):
    from utils.starlink_archive import archive_database
    path = tmp_path / 'monitor.sqlite3'
    base = 1793270000000
    with store.connect_monitor(path) as conn:
        store.save_probes(conn, [('test', 'internet', i, base+offset, 1.0000000001, 1) for i, offset in enumerate([123, 999, 1001])])
    before = store.probe_series(base, base+2000, 1000, path)
    archive_database(path, base/1000+1)
    assert store.probe_series(base, base+2000, 1000, path) == before
    assert [r['time_ms'] for r in before] == [base, base+1000]
    assert [r['samples'] for r in before] == [2, 1]


def synthetic_client(**changes):
    raw = {'mac_address': '00:00:00:00:00:01', 'name': 'Synthetic Wi-Fi',
           'role': 'CLIENT', 'iface': 'RF_5GHZ', 'active': False,
           'associated_time_s': 100, 'signal_strength': -63, 'snr': 0,
           'rx_stats_valid': True, 'tx_stats_valid': True,
           'rx_stats': {'bytes': '1000', 'throughput_mbps_last_15s_avg': 2.5, 'rate_mbps_last_15s': 240},
           'tx_stats': {'bytes': '2000', 'throughput_mbps_last_15s_avg': 0.3, 'rate_mbps_last_15s': 120}}
    raw.update(changes)
    return raw


def test_client_validity_does_not_confuse_active_dhcp_and_radio_association():
    from utils.starlink_clients import normalize
    row = normalize(synthetic_client())
    assert row['associated'] == 1  # real firmware may report active=False
    assert row['rssi'] == -63 and row['snr'] is None
    assert row['rx_bytes'] == 1000 and row['rx_mbps'] == 2.5
    for changes in [dict(rx_stats_valid=False, tx_stats_valid=False),
                    dict(associated_time_s=0), dict(iface='ETH')]:
        row = normalize(synthetic_client(dhcp_lease_active=True, **changes))
        assert not row['associated'] and row['rssi'] is None
    assert normalize(synthetic_client(signal_strength=0))['rssi'] is None
    assert normalize(synthetic_client(rx_stats_valid=False))['rx_mbps'] is None
    assert normalize(synthetic_client(rx_stats={'throughput_mbps_last_15s_avg': -1e-10}))['rx_mbps'] is None


def test_client_snapshots_preserve_unknown_fields_and_archive_original_blobs(tmp_path):
    from utils import starlink_clients as clients
    from utils.starlink_archive import archive_database, telemetry_query
    path = tmp_path / 'router.sqlite3'
    assert clients.latest(path=path) == {} and not path.exists()
    raw = synthetic_client(future_metric={'precise': 1.1234567890123},
                           config={'ssid': 'DO NOT STORE', 'password': 'DO NOT STORE'},
                           nested={'access_token': 'DO NOT STORE', 'signal': float('nan')})
    with clients.connect(path) as conn:
        clients.write_snapshot(conn, [raw], 100.125)
        clients.write_snapshot(conn, [raw], 100.125)
        clients.write_history(conn, raw['mac_address'], {'current': '5', 'rx_throughput_mbps': [1.5]}, 100.125)
        conn.execute('INSERT INTO router_samples VALUES (?,?)', (100.125, clients.packed({'future': True})))
    expected = clients.latest(path=path)['clients'][0]
    assert 'config' not in expected and expected['nested'] == {'signal': None}
    assert clients.unpacked(clients.packed(expected)) == expected
    assert path.stat().st_mode & 0o777 == 0o600
    before = clients.inventory(100, 101, path)
    assert before[0]['samples'] == 1
    assert clients.unpacked(before[0]['payload']) == expected
    archived = archive_database(path, 101)
    assert archived == {'router_samples': 1, 'client_history': 1, 'client_samples': 1}
    assert clients.inventory(100, 101, path) == before
    assert clients.latest(path=path)['clients'][0] == expected
    histories = telemetry_query(path, 'client_history', 100, 101,
                               'SELECT payload FROM client_history WHERE time>=? AND time<?', (100, 101))
    assert clients.unpacked(histories[0]['payload'])['current'] == '5'


def test_client_volumes_exclude_counter_reset_association_reset_and_collection_gaps(tmp_path):
    from utils import starlink_clients as clients
    path = tmp_path / 'router.sqlite3'
    with clients.connect(path) as conn:
        for when, count, associated in [(100,1000,10), (105,1100,15), (110,30,20),
                                        (115,50,1), (145,1000,31), (150,1200,36)]:
            raw = synthetic_client(associated_time_s=associated,
                                   rx_stats={'bytes': str(count)}, tx_stats={'bytes': str(count*2)})
            clients.write_snapshot(conn, [raw], when)
    summary = clients.sample_summary(raw['mac_address'], 100, 151, path)
    assert summary['observed_rx_bytes'] == 300
    assert summary['observed_tx_bytes'] == 600
    assert summary['samples'] == 6
    assert len(clients.series(raw['mac_address'], 100, 151, 5, path)) == 6
    with pytest.raises(ValueError):
        clients.series(raw['mac_address'], 100, 151, 1, path)
    with pytest.raises(ValueError):
        clients.series(raw['mac_address'], 0, 1_000_000, 5, path)


def test_client_native_history_rotates_each_ring_and_drops_unwritten_entries():
    import base64
    from utils.starlink_clients import history_frame_data
    rows = history_frame_data({'current': '6', 'rx_throughput_mbps': [4,5,2,3],
                               'tx_throughput_mbps': [40,50], 'rssi': base64.b64encode(bytes([200,201])).decode()})
    assert [r['counter'] for r in rows] == [2,3,4,5]
    assert [r['rx_throughput_mbps'] for r in rows] == [2,3,4,5]
    assert [r.get('tx_throughput_mbps') for r in rows] == [None,None,40,50]
    assert [r.get('rssi') for r in rows] == [None,None,-56,-55]
    assert history_frame_data({'current': '2', 'rx_throughput_mbps': [1,2,0,0]}) == [
        {'counter': 0, 'rx_throughput_mbps': 1}, {'counter': 1, 'rx_throughput_mbps': 2}]
    assert history_frame_data({}) == []


def test_router_denied_mesh_read_does_not_disable_controller_and_writes_are_rejected(monkeypatch):
    import sys
    from types import SimpleNamespace
    from google.protobuf import json_format
    spec = importlib.util.spec_from_file_location('starlink_router_test', Path(__file__).resolve().parents[1]/'scripts/starlink_router.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    denied = SimpleNamespace(name='PERMISSION_DENIED')
    class Denied(Exception):
        def code(self):
            return denied
    fake_grpc = SimpleNamespace(RpcError=Denied, StatusCode=SimpleNamespace(
        PERMISSION_DENIED=denied, UNIMPLEMENTED=object(), UNAUTHENTICATED=object()))
    monkeypatch.setitem(sys.modules, 'grpc', fake_grpc)
    monkeypatch.setattr(json_format, 'MessageToDict', lambda response, **kwargs: response)
    class Request:
        DESCRIPTOR = SimpleNamespace(fields_by_name={'get_status': True})
        def __init__(self, **kwargs):
            self.target_id = None
    calls = []
    def handle(request, **kwargs):
        calls.append(request.target_id)
        if request.target_id:
            raise Denied()
        return {'wifi_get_status': {'ok': True, 'config': {'password': 'NEVER STORE'}}}
    router = module.Router.__new__(module.Router)
    router.request_type, router.handle, router.unavailable = Request, handle, {}
    assert router.call('get_status', target='synthetic-node') is None
    assert router.call('get_status', target='synthetic-node') is None
    assert router.call('get_status') == {'wifi_get_status': {'ok': True}}
    assert calls == ['synthetic-node', None]
    with pytest.raises(ValueError):
        router.call('wifi_set_config')


def test_watchdog_baseline_disables_router_rpc_without_changing_probe_configuration(tmp_path):
    path = Path(__file__).resolve().parents[1] / 'scripts/starlink_monitor.py'
    spec = importlib.util.spec_from_file_location('starlink_monitor_baseline_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    pause = tmp_path / 'router-diagnostics.paused'
    assert module.router_diagnostics_command(None, pause) is None
    command = module.router_diagnostics_command('192.0.2.1', pause)
    assert command[-2:] == ['--address', '192.0.2.1:9000']
    pause.write_text('synthetic baseline')
    assert module.router_diagnostics_command('192.0.2.1', pause) is None
    pause.unlink()
    assert module.router_diagnostics_command('192.0.2.1', pause) == command


def test_dashboard_probe_chart_breaks_collection_gaps_and_keeps_precision():
    from app.views import telemetry_figure

    rows = [{"time_ms": 1001, "latency_ms": 12.3}, {"time_ms": 2102, "latency_ms": 42.1},
            {"time_ms": 15103, "latency_ms": 31.0}]
    trace = telemetry_figure(rows, [("latency_ms", "Latency")], "Probe latency", "ms",
                             time_field="time_ms", time_unit="ms", bucket=1).data[0]
    assert [value.microsecond for value in trace.x] == [1000, 102000, 102000, 103000]
    assert trace.y[:2] == (12.3, 42.1)
    assert not trace.connectgaps
