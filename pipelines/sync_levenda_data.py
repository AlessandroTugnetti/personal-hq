from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import requests

from config.settings import Settings, load_settings
from utils.file_utils import get_logger


PRIMARY_OBIS = {
    "electricity": "1-1:1.29.0",
    "gas": "7-1:99.23.15",
}


@dataclass(frozen=True)
class LenedaSeriesConfig:
    energy_type: str
    metering_point: str
    obis_code: str
    value_column: str = "consumption_kwh"
    energy_column: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class LenedaMeasureDefinition:
    obis_code: str
    value_column: str
    energy_column: str | None
    source: str
    description: str


ELECTRICITY_MEASURES = [
    LenedaMeasureDefinition("1-1:1.29.0", "active_power_kw", "active_consumption_kwh", "leneda_electricity", "Measured active consumption"),
    LenedaMeasureDefinition("1-1:2.29.0", "active_production_power_kw", "active_production_kwh", "leneda_electricity", "Measured active production"),
    LenedaMeasureDefinition("1-1:3.29.0", "reactive_consumption_kvar", "reactive_consumption_kvarh", "leneda_electricity", "Measured reactive consumption"),
    LenedaMeasureDefinition("1-1:4.29.0", "reactive_production_kvar", "reactive_production_kvarh", "leneda_electricity", "Measured reactive production"),
    LenedaMeasureDefinition("1-65:1.29.1", "shared_consumption_air_power_kw", "shared_consumption_air_kwh", "leneda_electricity", "Shared consumption layer 1 AIR"),
    LenedaMeasureDefinition("1-65:1.29.2", "shared_consumption_cel_power_kw", "shared_consumption_cel_kwh", "leneda_electricity", "Shared consumption layer 3 CEL"),
    LenedaMeasureDefinition("1-65:1.29.3", "shared_consumption_acr_power_kw", "shared_consumption_acr_kwh", "leneda_electricity", "Shared consumption layer 2 ACR/ACF/AC1"),
    LenedaMeasureDefinition("1-65:1.29.4", "shared_consumption_power_kw", "shared_consumption_kwh", "leneda_electricity", "Shared consumption layer 4 APS/CER/CEN"),
    LenedaMeasureDefinition("1-65:1.29.8", "remaining_grid_consumption_power_kw", "remaining_grid_consumption_kwh", "leneda_electricity", "Remaining grid-billed consumption after sharing"),
    LenedaMeasureDefinition("1-65:1.29.9", "remaining_supplier_consumption_power_kw", "remaining_supplier_consumption_kwh", "leneda_electricity", "Remaining supplier-invoiced consumption after sharing"),
]

GAS_MEASURES = [
    LenedaMeasureDefinition("7-1:99.23.15", "gas_volume_m3", None, "leneda_gas", "Measured consumed volume"),
    LenedaMeasureDefinition("7-1:99.23.17", "gas_standard_volume_nm3", None, "leneda_gas", "Measured consumed standard volume"),
    LenedaMeasureDefinition("7-20:99.33.17", "gas_energy_kwh", None, "leneda_gas", "Measured consumed energy"),
    LenedaMeasureDefinition("7-1:99.26.15", "gas_production_m3", None, "leneda_gas", "Measured produced volume"),
    LenedaMeasureDefinition("7-1:99.26.17", "gas_production_nm3", None, "leneda_gas", "Measured produced standard volume"),
    LenedaMeasureDefinition("7-20:99.26.17", "gas_production_kwh", None, "leneda_gas", "Measured produced energy"),
]


def measure_definitions(energy_type: str) -> list[LenedaMeasureDefinition]:
    return ELECTRICITY_MEASURES if energy_type == "electricity" else GAS_MEASURES


def month_chunks(start: pd.Timestamp, end: pd.Timestamp) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Split a Leneda half-open time range into calendar-month requests.

    Leneda treats ``startDateTime`` as inclusive and ``endDateTime`` as
    exclusive, and rejects zero-duration ranges. Keeping month boundaries as
    the exclusive end avoids the old ``23:45 -> 23:45`` request when an
    incremental refresh started on the final interval of a month.
    """
    chunks: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    cursor = start
    while cursor < end:
        month_start = cursor.normalize().replace(day=1)
        next_month = month_start + pd.offsets.MonthBegin(1)
        chunk_end = min(end, next_month)
        if chunk_end <= cursor:
            raise ValueError(f"Invalid Leneda chunk boundary: {cursor=} {chunk_end=}")
        chunks.append((cursor, chunk_end))
        cursor = chunk_end
    return chunks


def fetch_time_series(
    settings: Settings,
    *,
    metering_point: str,
    obis_code: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> dict:
    url = f"{settings.base_url}/metering-points/{metering_point}/time-series"
    headers = {
        "X-API-KEY": settings.api_key,
        "X-ENERGY-ID": settings.energy_id,
        "Accept": "application/json",
    }
    params = {
        "obisCode": obis_code,
        "startDateTime": start.tz_convert("UTC").isoformat().replace("+00:00", "Z"),
        "endDateTime": end.tz_convert("UTC").isoformat().replace("+00:00", "Z"),
    }
    response = requests.get(url, headers=headers, params=params, timeout=settings.request_timeout_seconds)
    response.raise_for_status()
    return response.json()


def normalize_payload(
    payload: dict,
    energy_type: str,
    timezone: str,
    config: LenedaSeriesConfig | None = None,
) -> pd.DataFrame:
    items = payload.get("items", [])
    if not items:
        return pd.DataFrame()
    value_column = config.value_column if config is not None else "consumption_kwh"
    energy_column = config.energy_column if config is not None else ("consumption_kwh" if payload.get("unit") == "kW" else None)
    source = config.source if config is not None and config.source else f"leneda_{energy_type}"
    started = pd.to_datetime([item.get("startedAt") for item in items], utc=True).tz_convert(timezone)
    interval = pd.Timedelta(payload.get("intervalLength", "PT15M"))
    ended = started + interval
    values = pd.to_numeric(pd.Series([item.get("value") for item in items]), errors="coerce").astype(float)
    frame = pd.DataFrame(
        {
            "timestamp": started,
            value_column: values,
            "bill_amount_eur": pd.Series([float("nan")] * len(values), dtype="float64"),
            "billing_period_start": pd.NaT,
            "billing_period_end": pd.NaT,
            "invoice_id": pd.Series([pd.NA] * len(values), dtype="string"),
            "source": pd.Series([source] * len(values), dtype="string"),
            "interval_end": ended,
            "reading_unit": payload.get("unit"),
        }
    )
    if str(payload.get("unit", "")).casefold() in {"kw", "kvar"}:
        frame["power_kw"] = frame[value_column] if value_column in {"active_power_kw", "consumption_kwh"} else pd.Series([float("nan")] * len(values), dtype="float64")
        duration_hours = (pd.to_datetime(frame["interval_end"], utc=True) - pd.to_datetime(frame["timestamp"], utc=True)).dt.total_seconds() / 3600.0
        if energy_column is not None:
            frame[energy_column] = frame[value_column] * duration_hours
            if energy_column == "active_consumption_kwh":
                frame["consumption_kwh"] = frame[energy_column]
        elif "consumption_kwh" not in frame.columns:
            frame["consumption_kwh"] = pd.Series([float("nan")] * len(values), dtype="float64")
    else:
        if value_column == "gas_energy_kwh":
            frame["consumption_kwh"] = frame[value_column]
        elif "consumption_kwh" not in frame.columns:
            frame["consumption_kwh"] = pd.Series([float("nan")] * len(values), dtype="float64")
        if "power_kw" not in frame.columns:
            frame["power_kw"] = pd.Series([float("nan")] * len(values), dtype="float64")
    if "consumption_kwh" not in frame.columns:
        frame["consumption_kwh"] = float("nan")
    return frame.drop(columns=["interval_end"])


def sync_energy_series(settings: Settings, config: LenedaSeriesConfig) -> pd.DataFrame:
    logger = get_logger("data_ingestion", settings.paths.logs_dir)
    missing_fields = settings.missing_leneda_fields(config.energy_type)
    if missing_fields:
        logger.warning(
            "Leneda live sync configuration is incomplete for %s; missing=%s",
            config.energy_type,
            ", ".join(missing_fields),
        )
        return pd.DataFrame()
    start = pd.Timestamp(settings.historical_start_date, tz=settings.timezone)
    end = pd.Timestamp.now(tz="UTC").floor("15min").tz_convert(settings.timezone)
    return sync_energy_series_range(settings, config, start=start, end=end)


def sync_energy_series_range(
    settings: Settings,
    config: LenedaSeriesConfig,
    *,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> pd.DataFrame:
    logger = get_logger("data_ingestion", settings.paths.logs_dir)
    missing_fields = settings.missing_leneda_fields(config.energy_type)
    if missing_fields:
        logger.warning(
            "Leneda live sync configuration is incomplete for %s; missing=%s",
            config.energy_type,
            ", ".join(missing_fields),
        )
        return pd.DataFrame()
    start = pd.Timestamp(start)
    end = pd.Timestamp(end)
    if start.tzinfo is None:
        start = start.tz_localize(settings.timezone)
    else:
        start = start.tz_convert(settings.timezone)
    if end.tzinfo is None:
        end = end.tz_localize(settings.timezone)
    else:
        end = end.tz_convert(settings.timezone)
    end = min(end, pd.Timestamp.now(tz="UTC").floor("15min").tz_convert(settings.timezone))
    if start > end:
        logger.info("No %s live sync needed; start=%s end=%s", config.energy_type, start.isoformat(), end.isoformat())
        return pd.DataFrame()
    frames: list[pd.DataFrame] = []
    for chunk_start, chunk_end in month_chunks(start, end):
        try:
            payload = fetch_time_series(
                settings,
                metering_point=config.metering_point,
                obis_code=config.obis_code,
                start=chunk_start,
                end=chunk_end,
            )
        except requests.RequestException as exc:
            logger.warning(
                "Live Leneda sync failed for %s chunk %s -> %s. Refresh aborted; existing ledger remains unchanged. error=%s",
                config.energy_type,
                chunk_start.isoformat(),
                chunk_end.isoformat(),
                exc,
            )
            raise
        item_count = len(payload.get("items", []))
        frames.append(normalize_payload(payload, config.energy_type, settings.timezone, config))
        logger.info(
            "Fetched %s chunk %s -> %s rows=%s unit=%s obis=%s",
            config.energy_type,
            chunk_start.isoformat(),
            chunk_end.isoformat(),
            item_count,
            payload.get("unit"),
            config.obis_code,
        )
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def sync_energy_dataset_range(
    settings: Settings,
    energy_type: str,
    *,
    start: pd.Timestamp,
    end: pd.Timestamp,
    definitions: Iterable[LenedaMeasureDefinition] | None = None,
) -> pd.DataFrame:
    logger = get_logger("data_ingestion", settings.paths.logs_dir)
    base = series_config(settings, energy_type)
    frames: list[pd.DataFrame] = []
    for definition in definitions or measure_definitions(energy_type):
        config = LenedaSeriesConfig(
            energy_type=base.energy_type,
            metering_point=base.metering_point,
            obis_code=definition.obis_code,
            value_column=definition.value_column,
            energy_column=definition.energy_column,
            source=definition.source,
        )
        frame = sync_energy_series_range(settings, config, start=start, end=end)
        if frame.empty:
            logger.info("%s live sync OBIS %s returned no rows", energy_type.title(), definition.obis_code)
            continue
        metric_columns = [definition.value_column]
        if definition.energy_column is not None:
            metric_columns.append(definition.energy_column)
        keep = [column for column in ["timestamp", *metric_columns] if column in frame.columns]
        frames.append(frame.loc[:, keep].copy())
        logger.info("%s live sync selected OBIS %s rows=%s column=%s", energy_type.title(), definition.obis_code, len(frame), definition.value_column)
    if not frames:
        return pd.DataFrame()

    merged = frames[0]
    for frame in frames[1:]:
        value_columns = [column for column in frame.columns if column != "timestamp"]
        merged = merged.merge(frame[["timestamp", *value_columns]], on="timestamp", how="outer")
    source = f"leneda_{energy_type}"
    merged["source"] = source
    if "active_consumption_kwh" in merged.columns:
        merged["consumption_kwh"] = merged["active_consumption_kwh"]
    elif "gas_energy_kwh" in merged.columns:
        merged["consumption_kwh"] = merged["gas_energy_kwh"]
    else:
        merged["consumption_kwh"] = pd.NA
    if "active_power_kw" in merged.columns:
        merged["power_kw"] = merged["active_power_kw"]
    elif "power_kw" not in merged.columns:
        merged["power_kw"] = pd.NA
    return merged.sort_values("timestamp").reset_index(drop=True)


def legacy_raw_to_master(raw_path: Path, energy_type: str) -> pd.DataFrame:
    if not raw_path.exists():
        return pd.DataFrame()
    frame = pd.read_parquet(raw_path)
    frame = frame[frame["energy_type"] == energy_type].copy().reset_index(drop=True)
    if frame.empty:
        return frame
    frame["timestamp"] = pd.to_datetime(frame["timestamp_start"])
    master = pd.DataFrame(
        {
            "timestamp": frame["timestamp"],
            "consumption_kwh": pd.to_numeric(frame["value"], errors="coerce"),
            "power_kw": pd.to_numeric(frame["value"], errors="coerce") if energy_type == "electricity" else pd.Series([float("nan")] * len(frame), dtype="float64"),
            "bill_amount_eur": pd.Series([float("nan")] * len(frame), dtype="float64"),
            "billing_period_start": pd.NaT,
            "billing_period_end": pd.NaT,
            "invoice_id": pd.Series([pd.NA] * len(frame), dtype="string"),
            "source": pd.Series([f"legacy_leneda_{energy_type}"] * len(frame), dtype="string"),
        }
    )
    units = frame["unit"].astype("string").str.strip().str.casefold().str.replace("³", "3", regex=False)
    if energy_type == "electricity":
        power_rows = units.eq("kw")
        energy_rows = units.eq("kwh")
        if not (power_rows | energy_rows).fillna(False).all():
            raise ValueError("Unsupported legacy electricity reading unit")
        duration_hours = (
            pd.to_datetime(frame["timestamp_end"], utc=True) - pd.to_datetime(frame["timestamp_start"], utc=True)
        ).dt.total_seconds() / 3600.0
        power_durations = duration_hours.loc[power_rows]
        if power_durations.isna().any() or (power_durations <= 0).any():
            raise ValueError("Legacy electricity power readings require a positive, finite duration")
        master.loc[power_rows, "consumption_kwh"] = master.loc[power_rows, "power_kw"] * duration_hours.loc[power_rows]
        master.loc[energy_rows, "power_kw"] = float("nan")
    else:
        unit_columns = {"m3": "gas_volume_m3", "nm3": "gas_standard_volume_nm3", "kwh": "gas_energy_kwh"}
        if not units.isin(unit_columns).all():
            raise ValueError("Unsupported legacy gas reading unit; energy and volume cannot be inferred")
        master["consumption_kwh"] = float("nan")
        for unit, column in unit_columns.items():
            master[column] = pd.to_numeric(frame["value"], errors="coerce").where(units.eq(unit))
        master["consumption_kwh"] = master["gas_energy_kwh"]
    return master


def series_config(settings: Settings, energy_type: str) -> LenedaSeriesConfig:
    metering_point = settings.electricity_metering_point if energy_type == "electricity" else settings.gas_metering_point
    return LenedaSeriesConfig(
        energy_type=energy_type,
        metering_point=metering_point,
        obis_code=PRIMARY_OBIS[energy_type],
        value_column="active_power_kw" if energy_type == "electricity" else "gas_volume_m3",
        energy_column="active_consumption_kwh" if energy_type == "electricity" else None,
        source=f"leneda_{energy_type}",
    )


def load_settings_and_series(energy_type: str) -> tuple[Settings, LenedaSeriesConfig]:
    settings = load_settings()
    return settings, series_config(settings, energy_type)
