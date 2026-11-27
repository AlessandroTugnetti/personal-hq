from __future__ import annotations

import logging
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

import utils.file_utils as file_utils
import utils.data_loader as data_loader
import pipelines.sync_levenda_data as sync_module


@pytest.fixture(autouse=True)
def synthetic_settings(monkeypatch, tmp_path):
    settings = SimpleNamespace(timezone="Europe/Luxembourg", paths=SimpleNamespace(logs_dir=tmp_path))
    monkeypatch.setattr(file_utils, "load_settings", lambda: settings)
    monkeypatch.setattr(data_loader, "load_settings", lambda: settings)
    monkeypatch.setattr(data_loader, "get_logger", lambda *args: logging.getLogger("synthetic"))
    monkeypatch.setattr(sync_module, "get_logger", lambda *args: logging.getLogger("synthetic"))

from app.plots import build_intraday_slot_labels, map_slot_index_to_time_label
from pipelines.sync_levenda_data import month_chunks, normalize_payload
from utils.data_loader import resolve_source_conflicts
from utils.file_utils import _normalize_datetime_columns


def test_normalize_payload_matches_local_started_at_for_2026_03_04() -> None:
    payload = {
        "unit": "kW",
        "intervalLength": "PT15M",
        "items": [
            {"startedAt": "2026-03-03T23:00:00Z", "value": 0.64},
            {"startedAt": "2026-03-03T23:15:00Z", "value": 0.184},
        ],
    }
    frame = normalize_payload(payload, "electricity", "Europe/Luxembourg")
    assert frame.loc[0, "timestamp"] == pd.Timestamp("2026-03-04 00:00:00+01:00")
    assert frame.loc[1, "timestamp"] == pd.Timestamp("2026-03-04 00:15:00+01:00")
    assert frame.loc[0, "power_kw"] == 0.64
    assert frame.loc[0, "consumption_kwh"] == 0.16


def test_month_chunks_use_exclusive_month_boundaries_without_zero_length_ranges() -> None:
    timezone = "Europe/Luxembourg"
    start = pd.Timestamp("2026-06-30 23:45", tz=timezone)
    end = pd.Timestamp("2026-08-02 00:00", tz=timezone)

    chunks = month_chunks(start, end)

    assert chunks == [
        (start, pd.Timestamp("2026-07-01 00:00", tz=timezone)),
        (pd.Timestamp("2026-07-01 00:00", tz=timezone), pd.Timestamp("2026-08-01 00:00", tz=timezone)),
        (pd.Timestamp("2026-08-01 00:00", tz=timezone), end),
    ]
    assert all(chunk_start < chunk_end for chunk_start, chunk_end in chunks)


def test_month_chunks_return_no_request_for_empty_half_open_range() -> None:
    timestamp = pd.Timestamp("2026-07-01 00:00", tz="Europe/Luxembourg")
    assert month_chunks(timestamp, timestamp) == []


def test_normalize_datetime_columns_keeps_local_wall_time() -> None:
    frame = pd.DataFrame({"timestamp": [pd.Timestamp("2026-03-04 00:00:00+01:00")]})
    normalized = _normalize_datetime_columns(frame)
    assert normalized.loc[0, "timestamp"] == pd.Timestamp("2026-03-04 00:00:00")


def test_resolve_source_conflicts_prefers_leneda_source_for_same_timestamp() -> None:
    frame = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                [
                    "2026-03-04 00:00",
                    "2026-03-04 00:00",
                    "2026-03-04 00:15",
                    "2026-03-04 00:15",
                ]
            ),
            "consumption_kwh": [0.176, 0.057, 0.200, 0.037],
            "power_kw": [0.176, 0.228, 0.200, 0.148],
            "source": [
                "legacy_leneda_electricity",
                "leneda_electricity",
                "legacy_leneda_electricity",
                "leneda_electricity",
            ],
        }
    )
    resolved = resolve_source_conflicts(frame, "electricity")
    assert len(resolved) == 2
    assert resolved["source"].tolist() == ["leneda_electricity", "leneda_electricity"]
    assert resolved["power_kw"].tolist() == [0.228, 0.148]


def test_intraday_slot_mapping_uses_real_quarter_hour_labels() -> None:
    labels = build_intraday_slot_labels("15min")
    assert labels[0] == "00:00"
    assert labels[49] == "12:15"
    assert labels[95] == "23:45"
    assert map_slot_index_to_time_label(49, "15min") == "12:15"
    assert map_slot_index_to_time_label(23, "hour") == "23:00"


@pytest.mark.parametrize("energy_type", ["electricity", "gas"])
def test_autumn_intervals_survive_csv_and_loader(tmp_path, energy_type):
    path = tmp_path / "master.csv"
    readings = pd.DataFrame({
        "timestamp": pd.to_datetime(["2026-10-25T00:15Z", "2026-10-25T01:15Z"], utc=True),
        "consumption_kwh": [1., 2.], "source": [f"leneda_{energy_type}"] * 2,
    })
    file_utils.append_and_deduplicate(path, readings, ["timestamp", "source"], preserve_nonmissing=True)
    stored = pd.read_csv(path, parse_dates=["timestamp"])
    assert stored.timestamp.nunique() == 1
    assert stored.timestamp_utc.nunique() == 2
    resolved = data_loader.resolve_source_conflicts(stored, energy_type)
    assert len(resolved) == 2
    assert resolved.consumption_kwh.sum() == 3.
    # Updating one occurrence changes just that occurrence, including a zero.
    update = readings.iloc[:1].copy()
    update["consumption_kwh"] = 0.
    merged = file_utils.append_and_deduplicate(path, update, ["timestamp", "source"], preserve_nonmissing=True)
    assert len(merged) == 2
    assert merged.consumption_kwh.sum() == 2.


def test_partial_refresh_preserves_old_metrics_and_matches_legacy_naive_time(tmp_path):
    path = tmp_path / "master.csv"
    pd.DataFrame({"timestamp": ["2026-03-01 12:00"], "source": ["leneda_electricity"],
                  "active_power_kw": [4.], "consumption_kwh": [1.], "active_production_power_kw": [.1]}).to_csv(path, index=False)
    incoming = pd.DataFrame({"timestamp": [pd.Timestamp("2026-03-01T11:00Z")], "source": ["leneda_electricity"],
                             "active_power_kw": [pd.NA], "consumption_kwh": [pd.NA], "active_production_power_kw": [0.]})
    result = file_utils.append_and_deduplicate(path, incoming, ["timestamp", "source"], preserve_nonmissing=True)
    assert len(result) == 1
    assert result.active_power_kw.iloc[0] == 4.
    assert result.consumption_kwh.iloc[0] == 1.
    assert result.active_production_power_kw.iloc[0] == 0.


def test_ambiguous_legacy_timestamp_is_not_guessed_and_is_replaced_by_known_samples(tmp_path):
    path = tmp_path / "master.csv"
    pd.DataFrame({"timestamp": ["2026-10-25 02:15"], "source": ["leneda_electricity"], "consumption_kwh": [5.]}).to_csv(path,index=False)
    old = file_utils.normalize_metering_timestamps(pd.read_csv(path), "Europe/Luxembourg")
    assert old.timestamp_utc.isna().all()
    new = pd.DataFrame({"timestamp": pd.to_datetime(["2026-10-25T00:15Z", "2026-10-25T01:15Z"],utc=True),
                        "source": ["leneda_electricity"] * 2, "consumption_kwh": [1.,2.]})
    result = file_utils.append_and_deduplicate(path,new,["timestamp","source"],preserve_nonmissing=True)
    assert len(result) == 2
    assert result.consumption_kwh.sum() == 3.


def test_empty_series_does_not_delete_successful_metrics(monkeypatch):
    def fetched(settings, config, **kwargs):
        if config.value_column == "active_power_kw":
            return pd.DataFrame()
        return pd.DataFrame({"timestamp": [pd.Timestamp("2026-03-01T00:00Z")],
                             config.value_column: [.5], config.energy_column: [.125]})
    monkeypatch.setattr(sync_module, "sync_energy_series_range", fetched)
    settings = SimpleNamespace(electricity_metering_point="synthetic", paths=SimpleNamespace(logs_dir=None))
    result = sync_module.sync_energy_dataset_range(settings,"electricity",start=pd.Timestamp("2026-03-01"),
                                                   end=pd.Timestamp("2026-03-02"),definitions=sync_module.ELECTRICITY_MEASURES[:2])
    assert result.consumption_kwh.isna().all()
    assert result.active_production_power_kw.iloc[0] == .5


def test_failed_month_aborts_before_later_chunks(monkeypatch):
    calls = []
    def fetch(settings, **kwargs):
        calls.append(kwargs["start"])
        if len(calls) == 2:
            raise requests.ConnectionError("synthetic failure")
        return {"unit": "kW", "items": [{"startedAt": "2026-01-01T00:00Z", "value": 1.}]}
    monkeypatch.setattr(sync_module, "fetch_time_series", fetch)
    settings = SimpleNamespace(timezone="Europe/Luxembourg", paths=SimpleNamespace(logs_dir=None),
                               missing_leneda_fields=lambda energy: [])
    config = sync_module.LenedaSeriesConfig("electricity", "synthetic", "1-1:1.29.0")
    with pytest.raises(requests.ConnectionError, match="synthetic failure"):
        sync_module.sync_energy_series_range(settings,config,start=pd.Timestamp("2026-01-01",tz="UTC"),end=pd.Timestamp("2026-04-01",tz="UTC"))
    assert len(calls) == 2


@pytest.mark.parametrize("energy_type", ["electricity", "gas"])
def test_pipeline_persists_utc_identity_and_preserves_partial_update(tmp_path, monkeypatch, energy_type):
    import importlib
    module = importlib.import_module(f"pipelines.process_{energy_type}")
    path = tmp_path / "master.csv"
    paths = SimpleNamespace(root=tmp_path, logs_dir=tmp_path, electricity_master=path, gas_master=path)
    settings = SimpleNamespace(paths=paths,timezone="Europe/Luxembourg",historical_start_date="2026-01-01",missing_leneda_fields=lambda energy: [])
    monkeypatch.setattr(module,"load_settings",lambda:settings)
    monkeypatch.setattr(module,"get_logger",lambda *args:logging.getLogger("synthetic"))
    # Use past clock-change samples so the same regression also exercises
    # production incremental-start handling without relying on today's date.
    stamps = pd.to_datetime(["2025-10-26T00:15Z","2025-10-26T01:15Z"],utc=True)
    base = pd.DataFrame({"timestamp":stamps,"source":[f"leneda_{energy_type}"]*2,"consumption_kwh":[1.,2.]})
    if energy_type == "electricity":
        base["power_kw"] = [4.,8.]
        base["active_consumption_kwh"] = [1.,2.]
        base["active_power_kw"] = [4.,8.]
    else:
        base["gas_energy_kwh"] = [1.,2.]
    fetch_name = "sync_energy_dataset_range" if energy_type == "electricity" else "_sync_gas_with_obis_fallback"
    monkeypatch.setattr(module,fetch_name,lambda *args,**kwargs:base.copy())
    getattr(module,f"process_{energy_type}")()
    stored = pd.read_csv(path)
    assert len(stored) == 2
    assert stored.timestamp_utc.nunique() == 2
    partial = base[["timestamp","source"]].iloc[:1].copy()
    partial["active_production_power_kw" if energy_type == "electricity" else "gas_volume_m3"] = .5
    monkeypatch.setattr(module,fetch_name,lambda *args,**kwargs:partial.copy())
    getattr(module,f"process_{energy_type}")()
    assert pd.read_csv(path).consumption_kwh.sum() == 3.
    before = path.read_bytes()
    def failed(*args,**kwargs):
        raise requests.ConnectionError("synthetic failure")
    monkeypatch.setattr(module,fetch_name,failed)
    with pytest.raises(requests.ConnectionError):
        getattr(module,f"process_{energy_type}")()
    assert path.read_bytes() == before


def test_partial_ambiguous_refresh_does_not_erase_unidentified_history(tmp_path):
    path = tmp_path / "master.csv"
    pd.DataFrame({"timestamp": ["2026-10-25 02:15"], "source": ["leneda_electricity"], "consumption_kwh": [5.]}).to_csv(path,index=False)
    incoming = pd.DataFrame({"timestamp": [pd.Timestamp("2026-10-25T00:15Z")], "source": ["leneda_electricity"], "active_production_power_kw": [.5]})
    result = file_utils.append_and_deduplicate(path,incoming,["timestamp","source"],preserve_nonmissing=True)
    assert len(result) == 1
    assert result.loc[result.timestamp_utc.isna(), "consumption_kwh"].iloc[0] == 5.
