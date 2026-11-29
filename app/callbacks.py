from __future__ import annotations

from collections.abc import Callable
from time import perf_counter

import pandas as pd

from app.plots import clear_figure_cache
from config.settings import load_settings
from pipelines.process_electricity import process_electricity
from pipelines.process_gas import append_uploaded_gas_settlement, process_gas
from pipelines.process_invoices import (
    compact_electricity_bills_storage,
    expand_electricity_bills_storage,
    normalize_bills_dataframe,
    process_invoice_pdf_bytes,
    validate_bills_dataframe,
)
from pipelines.process_sharing_invoices import append_uploaded_sharing_invoice as append_sharing_invoice_pdf
from utils.data_loader import clear_data_cache, load_electricity_bills_data, load_electricity_sharing_bills_data, load_energy_data, load_gas_advance_history, load_gas_bills_data
from utils.file_utils import get_logger, write_master_csv


def refresh_canonical_datasets(progress: Callable[[int, str], None]) -> tuple[pd.DataFrame, pd.DataFrame]:
    settings = load_settings()
    performance_logger = get_logger("performance", settings.paths.logs_dir)
    started = perf_counter()

    raw_exists = (settings.paths.data_dir / "raw" / "leneda_raw.parquet").is_file()
    for index, (energy, process, master) in enumerate((
        ("electricity", process_electricity, settings.paths.electricity_master),
        ("gas", process_gas, settings.paths.gas_master),
    )):
        progress(index, f"Refreshing {energy} readings")
        if settings.has_leneda_live_sync(energy) or raw_exists or master.is_file():
            process()
            clear_data_cache(energy)
    progress(2, "Loading updated readings and invoices")
    clear_figure_cache()

    stage_started = perf_counter()
    electricity = load_energy_data("electricity")
    gas = load_energy_data("gas")
    load_electricity_bills_data()
    load_electricity_sharing_bills_data()
    load_gas_bills_data()
    load_gas_advance_history()
    performance_logger.info("refresh stage | cache warmup | %.3fs", perf_counter() - stage_started)
    performance_logger.info("refresh total | %.3fs", perf_counter() - started)
    return electricity, gas


def append_uploaded_invoice(file_name: str, file_bytes: bytes) -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("invoice_parsing", settings.paths.logs_dir)
    frame = process_invoice_pdf_bytes(file_bytes, file_name)
    if frame.empty:
        return frame
    if settings.paths.electricity_bills_master.exists():
        header = pd.read_csv(settings.paths.electricity_bills_master, nrows=0)
        parse_dates = [column for column in ("timestamp", "invoice_date", "period_start", "period_end") if column in header.columns]
        existing = expand_electricity_bills_storage(pd.read_csv(settings.paths.electricity_bills_master, parse_dates=parse_dates))
    else:
        existing = pd.DataFrame()
    repaired = normalize_bills_dataframe(pd.concat([existing, frame], ignore_index=True))
    repaired = repaired.drop_duplicates(subset=["invoice_no", "source"], keep="last").sort_values("period_end")
    validate_bills_dataframe(repaired)
    write_master_csv(settings.paths.electricity_bills_master, compact_electricity_bills_storage(repaired))
    clear_data_cache()
    clear_figure_cache()
    load_electricity_bills_data()
    logger.info("Parsed uploaded invoice pdf=%s rows=%s", file_name, len(frame))
    return frame


def append_uploaded_sharing_invoice(file_name: str, file_bytes: bytes) -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("invoice_parsing", settings.paths.logs_dir)
    frame = append_sharing_invoice_pdf(file_name, file_bytes)
    clear_data_cache("electricity")
    clear_figure_cache()
    load_electricity_sharing_bills_data()
    logger.info("Parsed uploaded sharing invoice pdf=%s rows=%s", file_name, len(frame))
    return frame


def append_uploaded_gas_decompte(file_name: str, file_bytes: bytes, expected_invoice_kind: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    settings = load_settings()
    logger = get_logger("gas_invoice_parsing", settings.paths.logs_dir)
    bills, advances = append_uploaded_gas_settlement(file_name, file_bytes, expected_invoice_kind=expected_invoice_kind)
    clear_data_cache("gas")
    clear_figure_cache()
    load_gas_bills_data()
    load_gas_advance_history()
    logger.info("Parsed uploaded gas invoice pdf=%s rows=%s advances=%s", file_name, len(bills), len(advances))
    return bills, advances
