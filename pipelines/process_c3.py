from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from config.settings import load_settings
from utils.car_data import compact_c3_master, expand_c3_master
from utils.file_utils import get_logger, write_master_csv


LEGACY_C3_TABLES = {
    "DimCurrency.csv": "currency",
    "DimDate.csv": "date",
    "DimEventType.csv": "event_type",
    "DimServiceItem.csv": "service_item",
    "DimVehicle.csv": "vehicle",
    "DimVendor.csv": "vendor",
    "FactCompliance.csv": "compliance",
    "FactFueling.csv": "fueling",
    "FactMaintenance.csv": "maintenance",
    "FactMaintenanceItems.csv": "maintenance_item",
    "FactOdometer.csv": "odometer",
    "FactPlan.csv": "plan",
    "FactPlanItems.csv": "plan_item",
}

PARENT_KEY_MAP = {
    "maintenance_item": "MaintKey",
    "plan_item": "PlanKey",
}


def _read_legacy_table(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path, low_memory=False)


def _resolve_event_date(frame: pd.DataFrame) -> pd.Series:
    if "DateKey" in frame.columns:
        return pd.to_datetime(frame["DateKey"].astype("string"), format="%Y%m%d", errors="coerce")
    if "PlannedDateKey" in frame.columns:
        return pd.to_datetime(frame["PlannedDateKey"].astype("string"), format="%Y%m%d", errors="coerce")
    if "MustHaveByDateKey" in frame.columns:
        return pd.to_datetime(frame["MustHaveByDateKey"].astype("string"), format="%Y%m%d", errors="coerce")
    if "FirstRegistrationDate" in frame.columns:
        return pd.to_datetime(frame["FirstRegistrationDate"], errors="coerce")
    return pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns]")


def _normalize_legacy_table(frame: pd.DataFrame, source_name: str, record_type: str) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()
    normalized = frame.copy()
    id_column = normalized.columns[0]
    normalized["record_type"] = record_type
    normalized["source_table"] = Path(source_name).stem
    normalized["source"] = "c3_migrated_legacy"
    normalized["record_id"] = normalized[id_column].astype("string")
    parent_key = PARENT_KEY_MAP.get(record_type)
    normalized["parent_record_id"] = (
        normalized[parent_key].astype("string") if parent_key and parent_key in normalized.columns else pd.Series(pd.NA, index=normalized.index, dtype="string")
    )
    normalized["event_date"] = _resolve_event_date(normalized)
    return normalized


def build_c3_master_from_tables(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for source_name, record_type in LEGACY_C3_TABLES.items():
        frame = tables.get(source_name, pd.DataFrame())
        normalized = _normalize_legacy_table(frame, source_name, record_type)
        if not normalized.empty:
            frames.append(normalized)
    if not frames:
        return pd.DataFrame(
            columns=["record_type", "source_table", "source", "record_id", "parent_record_id", "event_date"]
        )
    master = pd.concat(frames, ignore_index=True, sort=False)
    preferred_prefix = ["record_type", "source_table", "source", "record_id", "parent_record_id", "event_date"]
    ordered = preferred_prefix + [column for column in master.columns if column not in preferred_prefix]
    master = master.loc[:, ordered].sort_values(["record_type", "event_date", "record_id"], na_position="last").reset_index(drop=True)
    return master


def build_c3_master_from_legacy(source_dir: Path) -> pd.DataFrame:
    tables = {filename: _read_legacy_table(source_dir / filename) for filename in LEGACY_C3_TABLES}
    return build_c3_master_from_tables(tables)


def migrate_legacy_c3(source_dir: Path) -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("data_ingestion", settings.paths.logs_dir)
    master = build_c3_master_from_legacy(source_dir)
    if master.empty:
        raise ValueError(f"No car records found in {source_dir}")
    write_master_csv(settings.paths.c3_master, compact_c3_master(master))
    logger.info("Processed c3 master rows=%s source_dir=%s", len(master), source_dir)
    return master


def process_c3() -> pd.DataFrame:
    path = load_settings().paths.c3_master
    if not path.exists():
        raise ValueError(f"Missing canonical c3 master at {path}")
    header = pd.read_csv(path, nrows=0)
    parse_dates = [column for column in ("event_date", "FirstRegistrationDate") if column in header.columns]
    return expand_c3_master(pd.read_csv(path, low_memory=False, parse_dates=parse_dates))


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description="Import a directory of vehicle CSV tables")
    parser.add_argument("source_dir", type=Path)
    migrate_legacy_c3(parser.parse_args().source_dir)
