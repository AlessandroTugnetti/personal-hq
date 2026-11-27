from __future__ import annotations

from functools import lru_cache
from contextlib import contextmanager
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import Iterable

import pandas as pd

from config.settings import load_settings


@lru_cache(maxsize=8)
def get_logger(name: str, log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(log_dir / f"{name}.log", maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


@contextmanager
def log_timing(logger: logging.Logger, stage: str):
    started = perf_counter()
    try:
        yield
    finally:
        elapsed = perf_counter() - started
        logger.info("%s | %.3fs", stage, elapsed)


def write_master_csv(path: Path, dataframe: pd.DataFrame) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    dataframe = _normalize_datetime_columns(dataframe)
    sort_column = "timestamp" if "timestamp" in dataframe.columns else ("period_end" if "period_end" in dataframe.columns else None)
    if sort_column is not None:
        dataframe = dataframe.sort_values(sort_column)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                            prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            dataframe.to_csv(handle, index=False)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return path


def _normalize_datetime_columns(dataframe: pd.DataFrame) -> pd.DataFrame:
    normalized = dataframe.copy()
    timezone = load_settings().timezone
    if "timestamp" in normalized.columns and "source" in normalized.columns:
        normalized = normalize_metering_timestamps(normalized, timezone)
    for column in ("timestamp", "billing_period_start", "billing_period_end", "invoice_date", "period_start", "period_end"):
        if column not in normalized.columns:
            continue
        normalized[column] = normalized[column].apply(lambda value: _normalize_datetime_value(value, timezone))
    return normalized


def normalize_metering_timestamps(dataframe: pd.DataFrame, timezone: str) -> pd.DataFrame:
    """Keep display wall time and an unambiguous UTC identity for metering rows.

    Legacy naive timestamps use the configured zone. An ambiguous legacy hour
    remains unidentified rather than guessing which occurrence it represented.
    """
    normalized = dataframe.copy()

    def utc_value(value):
        stamp = pd.Timestamp(value) if pd.notna(value) else pd.NaT
        if pd.isna(stamp):
            return pd.NaT
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize(timezone, ambiguous="NaT", nonexistent="NaT")
        return stamp.tz_convert("UTC") if pd.notna(stamp) else pd.NaT

    inferred = pd.to_datetime(normalized["timestamp"].map(utc_value), utc=True)
    recorded = pd.to_datetime(normalized.get("timestamp_utc", inferred), utc=True, errors="coerce")
    normalized["timestamp_utc"] = recorded.fillna(inferred)
    normalized["timestamp"] = normalized["timestamp"].map(lambda value: _normalize_datetime_value(value, timezone))
    return normalized


def interval_keys(dataframe: pd.DataFrame) -> pd.Series:
    """Prefer UTC identity, with an explicit fallback for unidentified old rows."""
    if "timestamp" not in dataframe.columns:
        return pd.Series([f"missing:{index}" for index in range(len(dataframe))], index=dataframe.index)
    fallback = "local:" + dataframe["timestamp"].astype(str)
    if "timestamp_utc" not in dataframe.columns:
        return fallback
    utc = pd.to_datetime(dataframe["timestamp_utc"], utc=True, errors="coerce")
    return ("utc:" + utc.astype(str)).where(utc.notna(), fallback)


def _normalize_datetime_value(value, timezone: str):
    if value is None or value is pd.NA:
        return pd.NaT
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        return pd.NaT
    if timestamp.tzinfo is None:
        return timestamp
    return timestamp.tz_convert(timezone).tz_localize(None)


def append_and_deduplicate(
    path: Path,
    dataframe: pd.DataFrame,
    subset: Iterable[str],
    *,
    preserve_nonmissing: bool = False,
) -> pd.DataFrame:
    path.parent.mkdir(parents=True, exist_ok=True)
    incoming = _normalize_datetime_columns(dataframe)
    if path.exists():
        header = pd.read_csv(path, nrows=0)
        parse_dates = [column for column in ("timestamp", "billing_period_start", "billing_period_end", "invoice_date", "period_start", "period_end") if column in header.columns]
        existing = pd.read_csv(path, parse_dates=parse_dates)
        existing = _normalize_datetime_columns(existing)
        combined = pd.concat([existing, incoming], ignore_index=True)
    else:
        combined = incoming.copy()
    sort_column = "timestamp" if "timestamp" in combined.columns else ("period_end" if "period_end" in combined.columns else None)
    dedup_columns = list(subset)
    if "timestamp" in dedup_columns and "timestamp_utc" in combined.columns:
        # New identifiable readings supersede an old ambiguous wall-time row
        # only when those actual readings are present in this refresh.
        known = incoming.loc[incoming["timestamp_utc"].notna()].copy()
        if "consumption_kwh" in known.columns:
            known = known.loc[known["consumption_kwh"].notna()]
        else:
            known = known.iloc[:0]
        # Require both occurrences with consumption, so a partial metric
        # response cannot erase the only retained historical reading.
        complete = known.groupby(["timestamp", "source"])["timestamp_utc"].nunique()
        complete_keys = set(complete.loc[complete.ge(2)].index)
        matched = pd.Series([(stamp, source) in complete_keys for stamp, source in
                             zip(combined["timestamp"], combined["source"])], index=combined.index)
        legacy_ambiguous = combined["timestamp_utc"].isna() & matched
        ambiguous_keys = set(zip(combined.loc[combined["timestamp_utc"].isna(), "timestamp"],
                                 combined.loc[combined["timestamp_utc"].isna(), "source"]))
        incomplete_keys = ambiguous_keys - complete_keys
        incomplete_known = combined["timestamp_utc"].notna() & pd.Series(
            [(stamp, source) in incomplete_keys for stamp, source in
             zip(combined["timestamp"], combined["source"])], index=combined.index)
        # Keep the unidentified old reading until both actual occurrences
        # can replace it. Adding a single known reading would double-count.
        combined = combined.loc[~legacy_ambiguous & ~incomplete_known].copy()
        combined["_interval_key"] = interval_keys(combined)
        dedup_columns = ["_interval_key" if column == "timestamp" else column for column in dedup_columns]
    if preserve_nonmissing:
        deduplicated = combined.groupby(dedup_columns, sort=False, dropna=False).last().reset_index()
    else:
        deduplicated = combined.drop_duplicates(subset=dedup_columns, keep="last")
    deduplicated = deduplicated.drop(columns=["_interval_key"], errors="ignore")
    if sort_column is not None:
        deduplicated = deduplicated.sort_values(sort_column)
    deduplicated.to_csv(path, index=False)
    return deduplicated.reset_index(drop=True)


def list_existing_files(paths: Iterable[Path]) -> list[Path]:
    return [path for path in paths if path.exists()]
