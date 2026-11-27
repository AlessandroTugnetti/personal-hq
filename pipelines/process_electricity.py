from __future__ import annotations

import pandas as pd
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import load_settings
from pipelines.sync_levenda_data import legacy_raw_to_master, sync_energy_dataset_range
from utils.data_validation import MASTER_COLUMNS, build_validation_report
from utils.file_utils import append_and_deduplicate, get_logger, normalize_metering_timestamps, write_master_csv


DEDUP_COLUMNS = ["timestamp", "source"]
REFRESH_OVERLAP_DAYS = 2


def _read_existing_master(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    header = pd.read_csv(path, nrows=0)
    parse_dates = ["timestamp"] if "timestamp" in header.columns else []
    return pd.read_csv(path, parse_dates=parse_dates, low_memory=False)


def _incremental_start(settings, path: Path) -> pd.Timestamp:
    existing = _read_existing_master(path)
    default_start = pd.Timestamp(settings.historical_start_date, tz=settings.timezone)
    if existing.empty or "timestamp" not in existing.columns:
        return default_start
    if "timestamp_utc" in existing.columns:
        latest = pd.to_datetime(existing["timestamp_utc"], utc=True, errors="coerce").dropna()
    else:
        latest = pd.to_datetime(existing["timestamp"], errors="coerce").dropna()
    if latest.empty:
        return default_start
    latest_ts = pd.Timestamp(latest.max())
    if latest_ts.tzinfo is None:
        latest_ts = latest_ts.tz_localize(settings.timezone, ambiguous=False, nonexistent="shift_forward")
    else:
        latest_ts = latest_ts.tz_convert(settings.timezone)
    return max(default_start, latest_ts - pd.Timedelta(days=REFRESH_OVERLAP_DAYS))


def process_electricity() -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("data_ingestion", settings.paths.logs_dir)
    sync_start = _incremental_start(settings, settings.paths.electricity_master)
    live = sync_energy_dataset_range(
        settings,
        "electricity",
        start=sync_start,
        end=pd.Timestamp.now(tz="UTC").floor("15min").tz_convert(settings.timezone),
    )
    if live.empty:
        raw_path = settings.paths.root / "data" / "raw" / "leneda_raw.parquet"
        live = legacy_raw_to_master(raw_path, "electricity")
        if live.empty:
            existing = _read_existing_master(settings.paths.electricity_master)
            if not existing.empty:
                logger.info("Electricity live sync returned no rows; keeping existing master rows=%s", len(existing))
                return existing
            missing = settings.missing_leneda_fields("electricity")
            if missing:
                raise ValueError(
                    "Electricity live sync is not configured. Missing "
                    + ", ".join(missing)
                    + f". No fallback raw file was found at {raw_path}."
                )
            raise ValueError(f"Electricity live sync returned no rows and no fallback raw file was found at {raw_path}.")
    live = normalize_metering_timestamps(live, settings.timezone)
    required_columns = MASTER_COLUMNS["electricity"]
    for column in required_columns:
        if column not in live.columns:
            live[column] = pd.NA
    live = live[required_columns].copy()
    validation = build_validation_report(live, "electricity")
    if validation.missing_columns:
        raise ValueError(f"Electricity schema validation failed: {validation.missing_columns}")
    combined = append_and_deduplicate(settings.paths.electricity_master, live, DEDUP_COLUMNS, preserve_nonmissing=True)
    source_values = combined.get("source", pd.Series(dtype="string")).astype("string").fillna("")
    leneda_mask = source_values.str.contains("leneda", case=False, na=False)
    if "active_power_kw" in combined.columns and "power_kw" in combined.columns:
        missing = leneda_mask & pd.to_numeric(combined["active_power_kw"], errors="coerce").isna()
        combined.loc[missing, "active_power_kw"] = pd.to_numeric(combined.loc[missing, "power_kw"], errors="coerce")
    if "active_consumption_kwh" in combined.columns and "consumption_kwh" in combined.columns:
        missing = leneda_mask & pd.to_numeric(combined["active_consumption_kwh"], errors="coerce").isna()
        combined.loc[missing, "active_consumption_kwh"] = pd.to_numeric(combined.loc[missing, "consumption_kwh"], errors="coerce")
    combined = combined[required_columns].copy()
    write_master_csv(settings.paths.electricity_master, combined)
    logger.info("Processed electricity master rows=%s duplicates=%s", len(combined), validation.duplicate_rows)
    return combined


if __name__ == "__main__":
    process_electricity()
