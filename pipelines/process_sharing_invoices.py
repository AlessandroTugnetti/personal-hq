from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import pdfplumber

from config.settings import load_settings
from utils.file_utils import get_logger, write_master_csv


SHARING_BILL_COLUMNS = [
    "timestamp",
    "month",
    "invoice_no",
    "invoice_date",
    "due_date",
    "period_start",
    "period_end",
    "provider",
    "account_json",
    "description",
    "shared_consumption_wh",
    "shared_consumption_kwh",
    "energy_unit_price_eur_per_wh",
    "energy_unit_price_eur_per_kwh",
    "energy_amount_eur",
    "service_unit_price_eur_per_wh",
    "service_unit_price_eur_per_kwh",
    "service_amount_eur",
    "subtotal_eur",
    "total_htva_eur",
    "tva_eur",
    "total_bill_eur",
    "all_in_eur_per_kwh",
    "source",
]
SHARING_INVOICE_KEY = ["provider", "invoice_no"]

FRENCH_MONTHS = {
    "janvier": 1,
    "février": 2,
    "fevrier": 2,
    "mars": 3,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "août": 8,
    "aout": 8,
    "septembre": 9,
    "octobre": 10,
    "novembre": 11,
    "décembre": 12,
    "decembre": 12,
}


def _clean_text(text: str) -> str:
    return text.replace("\x00", "-").replace("\u202f", " ").replace("\xa0", " ")


def _parse_french_date(value: str | None) -> pd.Timestamp | None:
    if not value:
        return None
    text = value.strip().lower()
    iso = pd.to_datetime(text, format="%Y-%m-%d", errors="coerce")
    if pd.notna(iso):
        return pd.Timestamp(iso)
    match = re.fullmatch(r"(\d{1,2})\s+([a-zéûîôàèùç]+)\s+(\d{4})", text)
    if not match:
        return None
    month = FRENCH_MONTHS.get(match.group(2))
    if month is None:
        return None
    return pd.Timestamp(year=int(match.group(3)), month=month, day=int(match.group(1)))


def _parse_decimal(value: str | None, *, decimal_comma: bool = True) -> float | None:
    if value is None:
        return None
    cleaned = value.strip().replace(" ", "")
    if not cleaned:
        return None
    if decimal_comma:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_wh_quantity(value: str | None) -> float | None:
    if value is None:
        return None
    cleaned = value.strip().replace(" ", "")
    if not cleaned:
        return None
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
        cleaned = re.sub(r"[.,]", "", cleaned)
    elif "," in cleaned and "." not in cleaned:
        cleaned = cleaned.replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _resolve_unit_price_per_kwh(
    raw_unit_price: float | None,
    amount_eur: float | None,
    quantity_kwh: float | None,
) -> float | None:
    """Resolve invoice unit prices whose printed unit changed between PDF versions."""
    if raw_unit_price is None:
        if amount_eur is None or quantity_kwh in (None, 0):
            return None
        return amount_eur / quantity_kwh
    candidates = (raw_unit_price, raw_unit_price * 1000.0, raw_unit_price / 1000.0)
    if amount_eur is None or quantity_kwh in (None, 0):
        return raw_unit_price * 1000.0
    observed = amount_eur / quantity_kwh
    return min(candidates, key=lambda candidate: abs(candidate - observed))


def _extract_pdf_text(file_bytes: bytes) -> str:
    pages: list[str] = []
    with pdfplumber.open(BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            pages.append(page.extract_text(x_tolerance=1, y_tolerance=3) or "")
    return _clean_text("\n".join(pages))


def process_sharing_invoice_pdf_bytes(file_bytes: bytes, source_name: str) -> pd.DataFrame:
    text = _extract_pdf_text(file_bytes)
    if "WattSwap" not in text or "énergie partagée" not in text:
        return pd.DataFrame(columns=SHARING_BILL_COLUMNS)

    invoice_no = None
    invoice_match = re.search(r"Numéro de facture\s+([A-Z0-9]+-?\d+)", text, flags=re.IGNORECASE)
    if invoice_match:
        invoice_no = invoice_match.group(1).replace("--", "-")

    account = {}
    for key, label in (
        ("contract_no", r"(?:Numéro|N°)[ ]+(?:de[ ]+)?contrat|Contract number"),
        ("customer_no", r"(?:Numéro|N°)[ ]+(?:de[ ]+)?client|Customer number"),
        ("pod", r"(?:Numéro[ ]+(?:de[ ]+)?)?POD"),
    ):
        match = re.search(rf"^(?:{label})(?:[ \t]*[:#][ \t]*|[ \t]+)([A-Z0-9]+(?:[-/][A-Z0-9]+)*)[ \t]*$",
                          text, flags=re.IGNORECASE | re.MULTILINE)
        if match:
            account[key] = match.group(1)

    invoice_date = _parse_french_date((re.search(r"Date d'émission\s+([^\n]+)", text, flags=re.IGNORECASE) or [None, None])[1])
    due_date = _parse_french_date((re.search(r"Date d'échéance\s+([^\n]+)", text, flags=re.IGNORECASE) or [None, None])[1])

    period_match = re.search(r"période du\s+(\d{4}-\d{2}-\d{2})\s+au\s+(\d{4}-\d{2}-\d{2})", text, flags=re.IGNORECASE)
    period_start = _parse_french_date(period_match.group(1)) if period_match else None
    period_end = _parse_french_date(period_match.group(2)) if period_match else None

    consumption_match = re.search(
        r"(Consommation\s+-\s+CE nationale\s+-\s+[^\n]+?)\s+([\d.,]+)\s+([\d.,]+)\s*€\s+([\d.,]+)\s*€",
        text,
        flags=re.IGNORECASE,
    )
    service_match = re.search(r"Frais de service\s+([\d.]+)\s+([\d.,]+)\s*€\s+([\d.,]+)\s*€", text, flags=re.IGNORECASE)

    shared_consumption_wh = _parse_wh_quantity(consumption_match.group(2)) if consumption_match else None
    shared_consumption_kwh = shared_consumption_wh / 1000.0 if shared_consumption_wh is not None else None
    energy_unit_price_eur_per_wh = _parse_decimal(consumption_match.group(3), decimal_comma=False) if consumption_match else None
    energy_amount_eur = _parse_decimal(consumption_match.group(4), decimal_comma=True) if consumption_match else None
    service_unit_price_eur_per_wh = _parse_decimal(service_match.group(2), decimal_comma=False) if service_match else None
    service_amount_eur = _parse_decimal(service_match.group(3), decimal_comma=True) if service_match else None

    subtotal_eur = _parse_decimal((re.search(r"Sous-total\s+([\d.,]+)\s*€", text, flags=re.IGNORECASE) or [None, None])[1], decimal_comma=True)
    total_htva_eur = _parse_decimal((re.search(r"Total hors taxes\s+([\d.,]+)\s*€", text, flags=re.IGNORECASE) or [None, None])[1], decimal_comma=True)
    tva_eur = _parse_decimal((re.search(r"TVA[^\n]*\s+([\d.,]+)\s*€", text, flags=re.IGNORECASE) or [None, None])[1], decimal_comma=True)
    total_bill_eur = _parse_decimal((re.search(r"Montant dû\s+([\d.,]+)\s*€", text, flags=re.IGNORECASE) or [None, None])[1], decimal_comma=True)

    if service_amount_eur is None and energy_amount_eur is not None and total_htva_eur is not None:
        service_amount_eur = round(total_htva_eur - energy_amount_eur, 2)
    energy_unit_price_eur_per_kwh = _resolve_unit_price_per_kwh(
        energy_unit_price_eur_per_wh,
        energy_amount_eur,
        shared_consumption_kwh,
    )
    service_unit_price_eur_per_kwh = _resolve_unit_price_per_kwh(
        service_unit_price_eur_per_wh,
        service_amount_eur,
        shared_consumption_kwh,
    )

    row = {
        "timestamp": period_end.normalize() if isinstance(period_end, pd.Timestamp) else pd.NaT,
        "month": period_end.strftime("%Y-%m") if isinstance(period_end, pd.Timestamp) else pd.NA,
        "invoice_no": invoice_no,
        "invoice_date": invoice_date,
        "due_date": due_date,
        "period_start": period_start,
        "period_end": period_end,
        "provider": "WattSwap",
        "account_json": json.dumps(account) if account else pd.NA,
        "description": consumption_match.group(1).strip() if consumption_match else pd.NA,
        "shared_consumption_wh": shared_consumption_wh,
        "shared_consumption_kwh": shared_consumption_kwh,
        "energy_unit_price_eur_per_wh": energy_unit_price_eur_per_kwh / 1000.0 if energy_unit_price_eur_per_kwh is not None else pd.NA,
        "energy_unit_price_eur_per_kwh": energy_unit_price_eur_per_kwh,
        "energy_amount_eur": energy_amount_eur,
        "service_unit_price_eur_per_wh": service_unit_price_eur_per_kwh / 1000.0 if service_unit_price_eur_per_kwh is not None else pd.NA,
        "service_unit_price_eur_per_kwh": service_unit_price_eur_per_kwh,
        "service_amount_eur": service_amount_eur,
        "subtotal_eur": subtotal_eur,
        "total_htva_eur": total_htva_eur,
        "tva_eur": tva_eur,
        "total_bill_eur": total_bill_eur,
        "all_in_eur_per_kwh": total_bill_eur / shared_consumption_kwh if total_bill_eur is not None and shared_consumption_kwh else pd.NA,
        "source": source_name,
    }
    frame = pd.DataFrame([row], columns=SHARING_BILL_COLUMNS)
    validate_sharing_bills_dataframe(frame)
    return frame


def validate_sharing_bills_dataframe(dataframe: pd.DataFrame) -> None:
    if dataframe.empty:
        return
    duplicates = dataframe.duplicated(subset=SHARING_INVOICE_KEY).sum()
    if duplicates:
        raise ValueError("Sharing bills must contain one row per provider and invoice number.")
    for row in dataframe.itertuples(index=False):
        if pd.isna(row.invoice_no):
            raise ValueError("Sharing invoice number could not be extracted.")
        if pd.notna(row.shared_consumption_wh) and pd.notna(row.shared_consumption_kwh):
            if abs(row.shared_consumption_wh / 1000.0 - row.shared_consumption_kwh) > 0.0001:
                raise ValueError(f"Sharing invoice quantity conversion failed for invoice {row.invoice_no}.")
        if pd.notna(row.energy_amount_eur) and pd.notna(row.service_amount_eur) and pd.notna(row.total_bill_eur):
            if abs((row.energy_amount_eur + row.service_amount_eur) - row.total_bill_eur) > 0.02:
                raise ValueError(f"Sharing invoice total identity failed for invoice {row.invoice_no}.")
        if pd.notna(row.energy_amount_eur) and pd.notna(row.energy_unit_price_eur_per_kwh) and pd.notna(row.shared_consumption_kwh):
            if abs((row.energy_unit_price_eur_per_kwh * row.shared_consumption_kwh) - row.energy_amount_eur) > 0.02:
                raise ValueError(f"Sharing energy unit price failed for invoice {row.invoice_no}.")


def normalize_sharing_bills_dataframe(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return pd.DataFrame(columns=SHARING_BILL_COLUMNS)
    frame = dataframe.copy()
    for column in ("timestamp", "invoice_date", "due_date", "period_start", "period_end"):
        if column in frame.columns:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    for column in SHARING_BILL_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    numeric_columns = [
        "shared_consumption_wh",
        "shared_consumption_kwh",
        "energy_unit_price_eur_per_wh",
        "energy_unit_price_eur_per_kwh",
        "energy_amount_eur",
        "service_unit_price_eur_per_wh",
        "service_unit_price_eur_per_kwh",
        "service_amount_eur",
        "subtotal_eur",
        "total_htva_eur",
        "tva_eur",
        "total_bill_eur",
        "all_in_eur_per_kwh",
    ]
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    missing_service_amount = (
        frame["service_amount_eur"].isna()
        & frame["energy_amount_eur"].notna()
        & frame["total_htva_eur"].notna()
    )
    frame.loc[missing_service_amount, "service_amount_eur"] = (
        frame.loc[missing_service_amount, "total_htva_eur"]
        - frame.loc[missing_service_amount, "energy_amount_eur"]
    ).round(2)
    for prefix in ("energy", "service"):
        amount_column = f"{prefix}_amount_eur"
        wh_column = f"{prefix}_unit_price_eur_per_wh"
        kwh_column = f"{prefix}_unit_price_eur_per_kwh"
        for index in frame.index:
            raw_prices = [frame.at[index, wh_column], frame.at[index, kwh_column]]
            raw_prices = [float(value) for value in raw_prices if pd.notna(value)]
            amount = frame.at[index, amount_column]
            quantity = frame.at[index, "shared_consumption_kwh"]
            if pd.notna(amount) and pd.notna(quantity) and quantity != 0:
                observed = float(amount) / float(quantity)
                candidates = {
                    candidate
                    for raw_price in raw_prices
                    for candidate in (raw_price, raw_price * 1000.0, raw_price / 1000.0)
                }
                unit_price = min(candidates, key=lambda candidate: abs(candidate - observed)) if candidates else observed
                frame.at[index, kwh_column] = unit_price
                frame.at[index, wh_column] = unit_price / 1000.0
    frame["invoice_no"] = frame["invoice_no"].astype("string")
    frame["month"] = frame["month"].astype("string")
    frame["provider"] = frame["provider"].astype("string").fillna("WattSwap")
    frame["source"] = frame["source"].astype("string").fillna("sharing_invoice_pdf")
    frame = frame.dropna(subset=["invoice_no"]).drop_duplicates(subset=SHARING_INVOICE_KEY, keep="first")
    return frame.sort_values("period_end", na_position="last").reset_index(drop=True)[SHARING_BILL_COLUMNS]


def append_uploaded_sharing_invoice(file_name: str, file_bytes: bytes) -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("invoice_parsing", settings.paths.logs_dir)
    parsed = process_sharing_invoice_pdf_bytes(file_bytes, file_name)
    if parsed.empty:
        return parsed
    if settings.paths.electricity_sharing_bills_master.exists():
        header = pd.read_csv(settings.paths.electricity_sharing_bills_master, nrows=0)
        parse_dates = [column for column in ("timestamp", "invoice_date", "due_date", "period_start", "period_end") if column in header.columns]
        existing = pd.read_csv(settings.paths.electricity_sharing_bills_master, parse_dates=parse_dates)
    else:
        existing = pd.DataFrame()
    repaired_existing = normalize_sharing_bills_dataframe(existing)
    incoming = parsed.iloc[0]
    matching = repaired_existing.loc[
        repaired_existing["provider"].eq(incoming["provider"])
        & repaired_existing["invoice_no"].eq(incoming["invoice_no"])
    ]
    if not matching.empty:
        stored = matching.iloc[0]
        for column in ("period_start", "period_end"):
            if pd.notna(stored[column]) and pd.notna(incoming[column]) and stored[column] != incoming[column]:
                raise ValueError(f"Sharing invoice {incoming['invoice_no']} already exists with different billing details.")
        for column in ("shared_consumption_kwh", "energy_amount_eur", "service_amount_eur", "total_bill_eur"):
            if pd.notna(stored[column]) and pd.notna(incoming[column]) and abs(stored[column] - incoming[column]) > 0.001:
                raise ValueError(f"Sharing invoice {incoming['invoice_no']} already exists with different billing details.")
        if len(repaired_existing) != len(existing):
            validate_sharing_bills_dataframe(repaired_existing)
            write_master_csv(settings.paths.electricity_sharing_bills_master, repaired_existing)
        logger.info("Skipped existing sharing invoice pdf=%s invoice=%s", file_name, incoming["invoice_no"])
        return parsed
    combined = normalize_sharing_bills_dataframe(pd.concat([repaired_existing, parsed], ignore_index=True))
    validate_sharing_bills_dataframe(combined)
    write_master_csv(settings.paths.electricity_sharing_bills_master, combined)
    logger.info("Parsed uploaded sharing invoice pdf=%s rows=%s", file_name, len(parsed))
    return parsed


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", nargs="+", type=Path)
    args = parser.parse_args()
    rows = [process_sharing_invoice_pdf_bytes(path.read_bytes(), path.name) for path in args.pdf]
    print(pd.concat(rows, ignore_index=True).to_string(index=False))
