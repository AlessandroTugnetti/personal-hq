from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd

from config.settings import load_settings
from utils.file_utils import get_logger, interval_keys, normalize_metering_timestamps


DTYPE_MAP = {
    "consumption_kwh": "float32",
    "power_kw": "float32",
    "active_consumption_kwh": "float32",
    "active_power_kw": "float32",
    "active_production_kwh": "float32",
    "active_production_power_kw": "float32",
    "reactive_consumption_kvarh": "float32",
    "reactive_consumption_kvar": "float32",
    "reactive_production_kvarh": "float32",
    "reactive_production_kvar": "float32",
    "shared_consumption_air_kwh": "float32",
    "shared_consumption_air_power_kw": "float32",
    "shared_consumption_cel_kwh": "float32",
    "shared_consumption_cel_power_kw": "float32",
    "shared_consumption_acr_kwh": "float32",
    "shared_consumption_acr_power_kw": "float32",
    "shared_consumption_kwh": "float32",
    "shared_consumption_power_kw": "float32",
    "remaining_grid_consumption_kwh": "float32",
    "remaining_grid_consumption_power_kw": "float32",
    "remaining_supplier_consumption_kwh": "float32",
    "remaining_supplier_consumption_power_kw": "float32",
    "gas_volume_m3": "float32",
    "gas_standard_volume_nm3": "float32",
    "gas_energy_kwh": "float32",
    "gas_production_m3": "float32",
    "gas_production_nm3": "float32",
    "gas_production_kwh": "float32",
    "bill_amount_eur": "float32",
    "invoice_id": "string",
    "source": "category",
}

BILLS_DTYPE_MAP = {
    "month": "string",
    "invoice_no": "string",
    "tariff_name": "string",
    "source": "category",
}

THRESHOLD_KW = 3.0
SOURCE_PRECEDENCE = {
    "leneda_electricity": 0,
    "leneda_gas": 0,
    "legacy_leneda_electricity": 1,
    "legacy_leneda_gas": 1,
}

METRIC_LABELS = {
    "power_kw": "Active consumption power (kW)",
    "consumption_kwh": "Active consumption energy (kWh)",
    "active_power_kw": "Active consumption power (kW)",
    "active_consumption_kwh": "Active consumption energy (kWh)",
    "active_production_power_kw": "Active production power (kW)",
    "active_production_kwh": "Active production energy (kWh)",
    "reactive_consumption_kvar": "Reactive consumption (kVAR)",
    "reactive_consumption_kvarh": "Reactive consumption energy (kVARh)",
    "reactive_production_kvar": "Reactive production (kVAR)",
    "reactive_production_kvarh": "Reactive production energy (kVARh)",
    "shared_consumption_air_power_kw": "Shared consumption AIR power (kW)",
    "shared_consumption_air_kwh": "Shared consumption AIR energy (kWh)",
    "shared_consumption_cel_power_kw": "Shared consumption CEL power (kW)",
    "shared_consumption_cel_kwh": "Shared consumption CEL energy (kWh)",
    "shared_consumption_acr_power_kw": "Shared consumption ACR/ACF/AC1 power (kW)",
    "shared_consumption_acr_kwh": "Shared consumption ACR/ACF/AC1 energy (kWh)",
    "shared_consumption_power_kw": "Shared electricity power (kW)",
    "shared_consumption_kwh": "Shared electricity energy (kWh)",
    "remaining_grid_consumption_power_kw": "Remaining grid-billed power (kW)",
    "remaining_grid_consumption_kwh": "Remaining grid-billed energy (kWh)",
    "remaining_supplier_consumption_power_kw": "Remaining supplier-invoiced power (kW)",
    "remaining_supplier_consumption_kwh": "Remaining supplier-invoiced energy (kWh)",
    "gas_volume_m3": "Gas consumed volume (m3)",
    "gas_standard_volume_nm3": "Gas consumed standard volume (Nm3)",
    "gas_energy_kwh": "Gas consumed energy (kWh)",
    "gas_production_m3": "Gas produced volume (m3)",
    "gas_production_nm3": "Gas produced standard volume (Nm3)",
    "gas_production_kwh": "Gas produced energy (kWh)",
}

METRIC_ORDER = [
    "active_power_kw",
    "power_kw",
    "active_consumption_kwh",
    "consumption_kwh",
    "shared_consumption_power_kw",
    "shared_consumption_kwh",
    "remaining_grid_consumption_power_kw",
    "remaining_grid_consumption_kwh",
    "remaining_supplier_consumption_power_kw",
    "remaining_supplier_consumption_kwh",
    "active_production_power_kw",
    "active_production_kwh",
    "reactive_consumption_kvar",
    "reactive_consumption_kvarh",
    "reactive_production_kvar",
    "reactive_production_kvarh",
    "shared_consumption_air_power_kw",
    "shared_consumption_air_kwh",
    "shared_consumption_cel_power_kw",
    "shared_consumption_cel_kwh",
    "shared_consumption_acr_power_kw",
    "shared_consumption_acr_kwh",
    "gas_standard_volume_nm3",
    "gas_volume_m3",
    "gas_energy_kwh",
    "gas_production_nm3",
    "gas_production_m3",
    "gas_production_kwh",
]


@dataclass(frozen=True)
class MetricSpec:
    column: str
    label: str
    unit: str


def metric_unit(column: str) -> str:
    lowered = column.lower()
    if lowered.endswith("_kw") or lowered == "power_kw":
        return "kW"
    if lowered.endswith("_kwh") or lowered == "consumption_kwh":
        return "kWh"
    if lowered.endswith("_kvar"):
        return "kVAR"
    if lowered.endswith("_kvarh"):
        return "kVARh"
    if lowered.endswith("_nm3"):
        return "Nm3"
    if lowered.endswith("_m3"):
        return "m3"
    return ""


def metric_axis_title(column: str) -> str:
    return METRIC_LABELS.get(column, column.replace("_", " ").title())


def metric_is_power_kw(column: str) -> bool:
    return column in {"power_kw", "active_power_kw"}


def available_metric_specs(frame: pd.DataFrame, energy_type: str) -> list[MetricSpec]:
    if frame.empty:
        return []
    metric_order = METRIC_ORDER
    if energy_type == "gas":
        metric_order = [
            "gas_standard_volume_nm3",
            "gas_volume_m3",
            "gas_energy_kwh",
            "gas_production_nm3",
            "gas_production_m3",
            "gas_production_kwh",
            "consumption_kwh",
        ]
    ordered = [column for column in metric_order if column in frame.columns]
    extras = [
        column
        for column in frame.columns
        if column not in ordered and column not in {"timestamp", "timestamp_utc", "source"} and pd.api.types.is_numeric_dtype(pd.to_numeric(frame[column], errors="coerce"))
    ]
    specs: list[MetricSpec] = []
    for column in [*ordered, *sorted(extras)]:
        if column not in frame.columns:
            continue
        numeric = pd.to_numeric(frame[column], errors="coerce")
        if numeric.notna().any():
            specs.append(MetricSpec(column=column, label=metric_axis_title(column), unit=metric_unit(column)))
    if not specs and "consumption_kwh" in frame.columns:
        specs.append(MetricSpec(column="consumption_kwh", label=metric_axis_title("consumption_kwh"), unit="kWh"))
    return specs


def default_metric_column(frame: pd.DataFrame, energy_type: str) -> str:
    specs = available_metric_specs(frame, energy_type)
    if specs:
        return specs[0].column
    return "power_kw" if energy_type == "electricity" else "consumption_kwh"


@dataclass(frozen=True)
class PreparedEnergyData:
    energy_type: str
    signature: tuple[int, int]
    frame: pd.DataFrame
    source_kind: pd.Series
    metering_mask: pd.Series
    invoice_mask: pd.Series
    timestamps: pd.Series
    normalized_day: pd.Series
    weekday_index: pd.Series
    hour_index: pd.Series
    minute_index: pd.Series
    slot_15_index: pd.Series
    month_index: pd.Series
    day_of_month: pd.Series
    year: pd.Series
    base_threshold_kw: pd.Series | None
    exceedance_threshold_kw: pd.Series | None


_FRAME_CACHE: dict[str, tuple[tuple[int, int], pd.DataFrame]] = {}
_PREPARED_CACHE: dict[str, PreparedEnergyData] = {}
_AGGREGATION_CACHE: dict[tuple, pd.DataFrame] = {}
_BILLS_CACHE: dict[str, tuple[tuple[int, int], pd.DataFrame]] = {}
_GAS_ADVANCES_CACHE: tuple[tuple[int, int], pd.DataFrame] | None = None


def _file_signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def _dataset_path(energy_type: str) -> Path:
    settings = load_settings()
    return settings.paths.electricity_master if energy_type == "electricity" else settings.paths.gas_master


def _load_raw_frame(path: Path) -> pd.DataFrame:
    header = pd.read_csv(path, nrows=0)
    dtype_map = {key: value for key, value in DTYPE_MAP.items() if key in header.columns}
    parse_dates = [
        column
        for column in ("timestamp", "billing_period_start", "billing_period_end")
        if column in header.columns
    ]
    frame = pd.read_csv(
        path,
        dtype=dtype_map,
        parse_dates=parse_dates,
        low_memory=False,
    )
    if "timestamp" in frame.columns:
        frame = frame.sort_values("timestamp").reset_index(drop=True)
    return frame


def _source_rank(source: object) -> int:
    normalized = str(source).strip().lower()
    if normalized in SOURCE_PRECEDENCE:
        return SOURCE_PRECEDENCE[normalized]
    if normalized.startswith("leneda_"):
        return 0
    if normalized.startswith("legacy_leneda_"):
        return 1
    return 9


def resolve_source_conflicts(frame: pd.DataFrame, energy_type: str) -> pd.DataFrame:
    if frame.empty or "timestamp" not in frame.columns:
        return frame
    timezone = load_settings().timezone
    if "source" not in frame.columns:
        return normalize_metering_timestamps(frame, timezone).sort_values("timestamp", na_position="last").reset_index(drop=True)
    source_values = frame["source"].astype("string").fillna("unknown")
    invoice_mask = source_values.str.contains("invoice", case=False, na=False)
    metering = frame.loc[~invoice_mask].copy()
    invoices = frame.loc[invoice_mask].copy()
    if not invoices.empty:
        invoices["timestamp"] = normalize_metering_timestamps(invoices, timezone)["timestamp"]
    if metering.empty:
        return invoices
    metering = normalize_metering_timestamps(metering, timezone)
    metering["_interval_key"] = interval_keys(metering)
    metering["source_rank"] = source_values.loc[~invoice_mask].map(_source_rank).astype("int16")
    duplicate_mask = metering.duplicated(subset=["_interval_key"], keep=False)
    if bool(duplicate_mask.any()):
        logger = get_logger("performance", load_settings().paths.logs_dir)
        conflict_summary = (
            metering.loc[duplicate_mask, ["timestamp", "source", "source_rank"]]
            .sort_values(["timestamp", "source_rank", "source"])
            .groupby("timestamp", dropna=False)["source"]
            .agg(lambda values: " | ".join(map(str, values)))
            .reset_index(name="sources")
        )
        logger.warning(
            "source conflicts resolved | energy=%s duplicates=%s sample=%s",
            energy_type,
            int(len(conflict_summary)),
            conflict_summary.head(10).to_dict("records"),
        )
    metering = (
        metering.sort_values(["timestamp", "source_rank", "source"])
        .drop_duplicates(subset=["_interval_key"], keep="first")
        .drop(columns=["source_rank", "_interval_key"])
    )
    resolved = pd.concat([metering, invoices], ignore_index=True)
    return resolved.sort_values("timestamp", na_position="last").reset_index(drop=True)


def normalize_leneda_intervals(frame: pd.DataFrame, energy_type: str) -> pd.DataFrame:
    """Fill missing electricity aliases without replacing measured energy.

    Energy calculated by ingestion uses the actual provider interval. The
    legacy quarter-hour assumption is used only when no energy is available.
    Gas energy and volume are separate measurements and never aliases.
    """
    if frame.empty or energy_type != "electricity" or "source" not in frame:
        return frame
    normalized = frame.copy()
    source_values = normalized["source"].astype("string").fillna("")
    leneda_mask = source_values.str.contains("leneda", case=False, na=False)
    for column in ("power_kw", "active_power_kw", "consumption_kwh", "active_consumption_kwh"):
        if column not in normalized:
            normalized[column] = float("nan")
        normalized[column] = pd.to_numeric(normalized[column], errors="coerce")
    active_power = normalized["active_power_kw"].fillna(normalized["power_kw"])
    energy = normalized["active_consumption_kwh"].fillna(normalized["consumption_kwh"])
    energy = energy.fillna(active_power / 4.0)
    normalized.loc[leneda_mask, "active_power_kw"] = active_power.loc[leneda_mask]
    normalized.loc[leneda_mask, "power_kw"] = active_power.loc[leneda_mask]
    normalized.loc[leneda_mask, "active_consumption_kwh"] = energy.loc[leneda_mask]
    normalized.loc[leneda_mask, "consumption_kwh"] = energy.loc[leneda_mask]
    return normalized


def _load_bills_frame(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    header = pd.read_csv(path, nrows=0)
    dtype_map = {key: value for key, value in BILLS_DTYPE_MAP.items() if key in header.columns}
    parse_dates = [
        column
        for column in ("invoice_date", "period_start", "period_end", "timestamp", "due_date", "contract_start", "contract_end_date")
        if column in header.columns
    ]
    frame = pd.read_csv(
        path,
        dtype=dtype_map,
        parse_dates=parse_dates,
        low_memory=False,
    )
    if path.name == "electricity_bills_master.csv" and "line_items_json" in frame.columns:
        from pipelines.process_invoices import expand_electricity_bills_storage

        frame = expand_electricity_bills_storage(frame)
    if path.name == "gas_bills_master.csv" and "account_json" in frame.columns:
        from pipelines.process_gas import expand_gas_bills_storage

        frame = expand_gas_bills_storage(frame)
    if "period_end" in frame.columns:
        frame = frame.sort_values("period_end").reset_index(drop=True)
    return frame


def load_canonical_data_cached(energy_type: str) -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("performance", settings.paths.logs_dir)
    path = _dataset_path(energy_type)
    if not path.exists():
        return pd.DataFrame({"timestamp": pd.Series(dtype="datetime64[ns]")})
    signature = _file_signature(path)
    cached = _FRAME_CACHE.get(energy_type)
    if cached and cached[0] == signature:
        return cached[1]

    started = perf_counter()
    frame = _load_raw_frame(path)
    frame = normalize_leneda_intervals(frame, energy_type)
    frame = resolve_source_conflicts(frame, energy_type)
    frame.attrs["data_signature"] = signature
    frame.attrs["energy_type"] = energy_type
    _FRAME_CACHE[energy_type] = (signature, frame)
    logger.info("raw data load | energy=%s rows=%s elapsed=%.3fs", energy_type, len(frame), perf_counter() - started)
    _PREPARED_CACHE.pop(energy_type, None)
    return frame


def preprocess_energy_data(energy_type: str) -> PreparedEnergyData:
    settings = load_settings()
    logger = get_logger("performance", settings.paths.logs_dir)
    cached = _PREPARED_CACHE.get(energy_type)
    current_frame = load_canonical_data_cached(energy_type)
    signature = current_frame.attrs.get("data_signature", (0, 0))
    if cached and cached.signature == signature:
        return cached

    started = perf_counter()
    frame = current_frame.copy()
    if "source" not in frame.columns:
        frame["source"] = pd.Series(["metering"] * len(frame), index=frame.index, dtype="string")
    source_values = frame["source"].astype("string").fillna("unknown")
    invoice_mask = source_values.str.contains("invoice", case=False, na=False)
    metering_mask = ~invoice_mask
    source_kind = pd.Series(np.where(invoice_mask.to_numpy(), "invoice", "metering"), index=frame.index, dtype="string")
    timestamps = pd.to_datetime(
        frame.get("timestamp", pd.Series(pd.NaT, index=frame.index)), errors="coerce"
    )
    valid_timestamp_mask = timestamps.notna()
    normalized_day = timestamps.dt.normalize()
    weekday_index = pd.Series(pd.array([pd.NA] * len(frame), dtype="Int8"), index=frame.index)
    weekday_index.loc[valid_timestamp_mask] = timestamps.loc[valid_timestamp_mask].dt.dayofweek.astype("Int8")
    hour_index = pd.Series(pd.array([pd.NA] * len(frame), dtype="Int8"), index=frame.index)
    hour_index.loc[valid_timestamp_mask] = timestamps.loc[valid_timestamp_mask].dt.hour.astype("Int8")
    minute_index = pd.Series(pd.array([pd.NA] * len(frame), dtype="Int8"), index=frame.index)
    minute_index.loc[valid_timestamp_mask] = timestamps.loc[valid_timestamp_mask].dt.minute.astype("Int8")
    slot_15_index = pd.Series(pd.array([pd.NA] * len(frame), dtype="Int16"), index=frame.index)
    valid_intraday_mask = valid_timestamp_mask & metering_mask
    if bool(valid_intraday_mask.any()):
        valid_hours = hour_index.loc[valid_intraday_mask].astype("Int16")
        valid_minutes = minute_index.loc[valid_intraday_mask].astype("Int16")
        slot_15_index.loc[valid_intraday_mask] = (valid_hours * 4 + (valid_minutes // 15)).astype("Int16")
    month_index = pd.Series(pd.array([pd.NA] * len(frame), dtype="Int8"), index=frame.index)
    month_index.loc[valid_timestamp_mask] = timestamps.loc[valid_timestamp_mask].dt.month.astype("Int8")
    day_of_month = pd.Series(pd.array([pd.NA] * len(frame), dtype="Int8"), index=frame.index)
    day_of_month.loc[valid_timestamp_mask] = timestamps.loc[valid_timestamp_mask].dt.day.astype("Int8")
    year = pd.Series(pd.array([pd.NA] * len(frame), dtype="Int16"), index=frame.index)
    year.loc[valid_timestamp_mask] = timestamps.loc[valid_timestamp_mask].dt.year.astype("Int16")

    base_threshold_kw = None
    exceedance_threshold_kw = None
    if energy_type == "electricity" and "power_kw" in frame.columns:
        power = pd.to_numeric(frame["power_kw"], errors="coerce").astype("float32")
        base_threshold_kw = pd.Series(np.minimum(power.to_numpy(dtype="float32", na_value=np.nan), THRESHOLD_KW), index=frame.index, dtype="float32")
        exceedance_threshold_kw = pd.Series(np.maximum(power.to_numpy(dtype="float32", na_value=np.nan) - THRESHOLD_KW, 0.0), index=frame.index, dtype="float32")

    prepared = PreparedEnergyData(
        energy_type=energy_type,
        signature=signature,
        frame=frame,
        source_kind=source_kind,
        metering_mask=metering_mask.astype(bool),
        invoice_mask=invoice_mask.astype(bool),
        timestamps=timestamps,
        normalized_day=normalized_day,
        weekday_index=weekday_index,
        hour_index=hour_index,
        minute_index=minute_index,
        slot_15_index=slot_15_index,
        month_index=month_index,
        day_of_month=day_of_month,
        year=year,
        base_threshold_kw=base_threshold_kw,
        exceedance_threshold_kw=exceedance_threshold_kw,
    )
    _PREPARED_CACHE[energy_type] = prepared
    logger.info("preprocessing | energy=%s rows=%s elapsed=%.3fs", energy_type, len(frame), perf_counter() - started)
    return prepared


def get_cached_aggregation(
    energy_type: str,
    cache_key: tuple,
    builder,
) -> pd.DataFrame:
    prepared = preprocess_energy_data(energy_type)
    full_key = (energy_type, prepared.signature, *cache_key)
    cached = _AGGREGATION_CACHE.get(full_key)
    if cached is not None:
        return cached
    settings = load_settings()
    logger = get_logger("performance", settings.paths.logs_dir)
    started = perf_counter()
    result = builder(prepared)
    _AGGREGATION_CACHE[full_key] = result
    logger.info("aggregation | energy=%s key=%s elapsed=%.3fs", energy_type, cache_key, perf_counter() - started)
    return result


def load_energy_data(energy_type: str) -> pd.DataFrame:
    return load_canonical_data_cached(energy_type)


def load_electricity_bills_data() -> pd.DataFrame:
    return _load_cached_bills_frame("electricity", load_settings().paths.electricity_bills_master)


def load_electricity_sharing_bills_data() -> pd.DataFrame:
    return _load_cached_bills_frame("electricity_sharing", load_settings().paths.electricity_sharing_bills_master)


def load_gas_bills_data() -> pd.DataFrame:
    return _load_cached_bills_frame("gas", load_settings().paths.gas_bills_master)


def load_gas_advance_history() -> pd.DataFrame:
    global _GAS_ADVANCES_CACHE
    settings = load_settings()
    logger = get_logger("performance", settings.paths.logs_dir)
    path = settings.paths.gas_advances_master
    if not path.exists():
        return pd.DataFrame()
    signature = _file_signature(path)
    if _GAS_ADVANCES_CACHE and _GAS_ADVANCES_CACHE[0] == signature:
        return _GAS_ADVANCES_CACHE[1]
    started = perf_counter()
    frame = pd.read_csv(path, dtype={"month": "string", "invoice_no": "string", "source": "category"}, low_memory=False)
    frame.attrs["data_signature"] = signature
    _GAS_ADVANCES_CACHE = (signature, frame)
    logger.info("raw gas advances load | rows=%s elapsed=%.3fs", len(frame), perf_counter() - started)
    return frame


def _load_cached_bills_frame(bills_key: str, path: Path) -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("performance", settings.paths.logs_dir)
    if not path.exists():
        return pd.DataFrame()
    signature = _file_signature(path)
    cached = _BILLS_CACHE.get(bills_key)
    if cached and cached[0] == signature:
        return cached[1]
    started = perf_counter()
    frame = _load_bills_frame(path)
    frame.attrs["data_signature"] = signature
    _BILLS_CACHE[bills_key] = (signature, frame)
    logger.info("raw bills load | energy=%s rows=%s elapsed=%.3fs", bills_key, len(frame), perf_counter() - started)
    return frame


def clear_data_cache(energy_type: str | None = None) -> None:
    global _GAS_ADVANCES_CACHE
    if energy_type is None:
        _FRAME_CACHE.clear()
        _PREPARED_CACHE.clear()
        _AGGREGATION_CACHE.clear()
        _BILLS_CACHE.clear()
        _GAS_ADVANCES_CACHE = None
        return
    _FRAME_CACHE.pop(energy_type, None)
    _PREPARED_CACHE.pop(energy_type, None)
    stale_keys = [key for key in _AGGREGATION_CACHE if key and key[0] == energy_type]
    for key in stale_keys:
        _AGGREGATION_CACHE.pop(key, None)
    if energy_type == "electricity":
        _BILLS_CACHE.pop("electricity", None)
        _BILLS_CACHE.pop("electricity_sharing", None)
    if energy_type == "gas":
        _BILLS_CACHE.pop("gas", None)
        _GAS_ADVANCES_CACHE = None
