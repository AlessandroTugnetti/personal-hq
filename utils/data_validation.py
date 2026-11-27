from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import pandas as pd

from utils.file_utils import interval_keys


MASTER_COLUMNS = {
    "electricity": [
        "timestamp",
        "timestamp_utc",
        "consumption_kwh",
        "power_kw",
        "active_consumption_kwh",
        "active_power_kw",
        "active_production_kwh",
        "active_production_power_kw",
        "reactive_consumption_kvarh",
        "reactive_consumption_kvar",
        "reactive_production_kvarh",
        "reactive_production_kvar",
        "shared_consumption_kwh",
        "shared_consumption_power_kw",
        "remaining_grid_consumption_kwh",
        "remaining_grid_consumption_power_kw",
        "remaining_supplier_consumption_kwh",
        "remaining_supplier_consumption_power_kw",
        "source",
    ],
    "gas": [
        "timestamp",
        "timestamp_utc",
        "consumption_kwh",
        "gas_volume_m3",
        "gas_standard_volume_nm3",
        "gas_energy_kwh",
        "gas_production_m3",
        "gas_production_nm3",
        "gas_production_kwh",
        "source",
    ],
}


@dataclass(frozen=True)
class ValidationReport:
    missing_timestamps: int
    duplicate_rows: int
    inconsistent_billing_periods: int
    missing_columns: list[str]


def validate_schema(dataframe: pd.DataFrame, required_columns: Iterable[str]) -> list[str]:
    return [column for column in required_columns if column not in dataframe.columns]


def count_missing_timestamps(dataframe: pd.DataFrame) -> int:
    return int(dataframe["timestamp"].isna().sum()) if "timestamp" in dataframe.columns else len(dataframe)


def count_duplicate_rows(dataframe: pd.DataFrame, subset: Iterable[str]) -> int:
    return int(dataframe.duplicated(subset=list(subset)).sum())


def count_inconsistent_billing_periods(dataframe: pd.DataFrame) -> int:
    if not {"billing_period_start", "billing_period_end"}.issubset(dataframe.columns):
        return 0
    starts = pd.to_datetime(dataframe["billing_period_start"], errors="coerce")
    ends = pd.to_datetime(dataframe["billing_period_end"], errors="coerce")
    invalid = starts.notna() & ends.notna() & (starts > ends)
    return int(invalid.sum())


def build_validation_report(dataframe: pd.DataFrame, energy_type: str) -> ValidationReport:
    required = MASTER_COLUMNS[energy_type]
    duplicate_subset = ["source"] if "source" in dataframe.columns else []
    checked = dataframe.assign(_interval_key=interval_keys(dataframe))
    duplicate_subset.insert(0, "_interval_key")
    return ValidationReport(
        missing_timestamps=count_missing_timestamps(dataframe),
        duplicate_rows=count_duplicate_rows(
            checked,
            duplicate_subset,
        ),
        inconsistent_billing_periods=count_inconsistent_billing_periods(dataframe),
        missing_columns=validate_schema(dataframe, required),
    )
