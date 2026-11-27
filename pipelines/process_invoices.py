from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import math
import numpy as np
import re
import sys
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import pdfplumber

from config.settings import load_settings
from utils.file_utils import append_and_deduplicate, get_logger


PAGE_SUFFIX_PATTERN = re.compile(r"(?:\.pdf)?-page-\d+$", re.IGNORECASE)
INVOICE_ID_PATTERN = re.compile(r"\b(?:D\d{9}|\d(?:[ \u00a0\u202f]?\d){9})\b")
INVOICE_DATE_PATTERN = re.compile(r"Date(?:\s+de)?\s*facture\s*:?\s*(\d{2}[./-]\d{2}[./-]\d{4})", re.IGNORECASE)
PERIOD_PATTERN = re.compile(r"Période\s*:?\s*(\d{2}\.\d{2}\.\d{4})\s*-\s*(\d{2}\.\d{2}\.\d{4})", re.IGNORECASE)
TOTAL_HTVA_PATTERN = re.compile(r"(?:Total|Décompte)\s+HTVA\s*(?:€|EUR)?\s+([()\-0-9., ]+)", re.IGNORECASE)
TVA_PATTERN = re.compile(r"\bTVA\b(?:\s+\d+(?:[.,]\d+)?%?)?\s+([()\-0-9., ]+)", re.IGNORECASE)
TOTAL_BILL_PATTERNS = [
    re.compile(r"Montant\s+total\s+([()\-0-9., ]+)", re.IGNORECASE),
    re.compile(r"Montant\s+à\s+payer\s+([()\-0-9., ]+)", re.IGNORECASE),
    re.compile(r"Total\s+facture\s+([()\-0-9., ]+)", re.IGNORECASE),
    re.compile(r"Fourniture\s+d['’]électricité(?:[^\n]*?)\s+([()\-0-9., ]+)\s*(?:EUR)?", re.IGNORECASE),
]
DISALLOWED_ID_CONTEXT = ("n°", "numéro", "pod", "compteur", "client", "habitation", "sag", "lu0000", "v174")
ALLOWED_PRICE_UNITS = ("Ct/kWh", "EUR/a", "EUR/kWh", "EUR/mois")
ALLOWED_QUANTITY_UNITS = ("kWh", "a", "mois", "kW", "A")

COMPONENT_DEFINITIONS = [
    ("energie_consommation_jour", "Consommation énergie jour"),
    ("prime_energy", "Prime énergie"),
    ("bonification", "Bonification domiciliation + facture électronique"),
    ("network_volumetric", "Redevance volumétrique réseau"),
    ("exceedance", "Supplément pour le dépassement"),
    ("fixed_3kw", "Redevance fixe puissance de référence 3 kW"),
    ("meter_rent", "Location compteur"),
    ("compensation_fund", "Fonds de compensation"),
    ("electricity_tax", "Taxe d'électricité"),
]

AMOUNT_COLUMNS = {
    "energie_consommation_jour": "energy_amount_eur",
    "prime_energy": "prime_energy_eur",
    "bonification": "bonification_eur",
    "network_volumetric": "network_volumetric_eur",
    "exceedance": "exceedance_eur",
    "fixed_3kw": "fixed_3kw_eur",
    "meter_rent": "meter_rent_eur",
    "compensation_fund": "compensation_fund_eur",
    "electricity_tax": "electricity_tax_eur",
}

BENCHMARK_COLUMNS = (
    "benchmark_1_person",
    "benchmark_2_persons",
    "benchmark_3_persons",
    "benchmark_4_persons",
    "benchmark_4plus_persons",
)

BILL_COLUMNS = [
    "account_json",
    "source_document",
    "source_pages",
    "payment_total_eur",
    "account_balance_eur",
    "tariff_name",
    "due_date",
    "contract_end_date",
    "reference_power_kw",
    "meter_intensity_a",
    "timestamp",
    "month",
    "invoice_no",
    "invoice_date",
    "period_start",
    "period_end",
    "total_htva_eur",
    "tva_eur",
    "total_bill_eur",
    "consumption_kwh",
    "energy_amount_eur",
    "prime_energy_eur",
    "bonification_eur",
    "network_volumetric_eur",
    "exceedance_eur",
    "exceedance_quantity_kwh",
    "exceedance_unit_price_ct_per_kwh",
    "exceedance_unit_price_source",
    "exceedance_eur_source",
    "fixed_3kw_eur",
    "meter_rent_eur",
    "compensation_fund_eur",
    "electricity_tax_eur",
    "all_in_eur_per_kwh",
    "energie_consommation_jour_quantity",
    "energie_consommation_jour_unit_price",
    "energie_consommation_jour_vat_percent",
    "energie_consommation_jour_amount_eur",
    "prime_energy_quantity",
    "prime_energy_unit_price",
    "prime_energy_vat_percent",
    "prime_energy_amount_eur",
    "bonification_quantity",
    "bonification_unit_price",
    "bonification_vat_percent",
    "bonification_amount_eur",
    "network_volumetric_quantity",
    "network_volumetric_unit_price",
    "network_volumetric_vat_percent",
    "network_volumetric_amount_eur",
    "exceedance_quantity",
    "exceedance_unit_price",
    "exceedance_vat_percent",
    "exceedance_amount_eur",
    "fixed_3kw_quantity",
    "fixed_3kw_unit_price",
    "fixed_3kw_vat_percent",
    "fixed_3kw_amount_eur",
    "meter_rent_quantity",
    "meter_rent_unit_price",
    "meter_rent_vat_percent",
    "meter_rent_amount_eur",
    "compensation_fund_quantity",
    "compensation_fund_unit_price",
    "compensation_fund_vat_percent",
    "compensation_fund_amount_eur",
    "electricity_tax_quantity",
    "electricity_tax_unit_price",
    "electricity_tax_vat_percent",
    "electricity_tax_amount_eur",
    "benchmark_1_person",
    "benchmark_2_persons",
    "benchmark_3_persons",
    "benchmark_4_persons",
    "benchmark_4plus_persons",
    "source",
]

ELECTRICITY_BILL_COMPACT_COLUMNS = [
    "account_json",
    "source_document",
    "source_pages",
    "payment_total_eur",
    "account_balance_eur",
    "tariff_name",
    "due_date",
    "contract_end_date",
    "reference_power_kw",
    "meter_intensity_a",
    "timestamp",
    "month",
    "invoice_no",
    "invoice_date",
    "period_start",
    "period_end",
    "total_htva_eur",
    "tva_eur",
    "total_bill_eur",
    "consumption_kwh",
    "all_in_eur_per_kwh",
    "exceedance_quantity_kwh",
    "exceedance_unit_price_ct_per_kwh",
    "exceedance_unit_price_source",
    "exceedance_eur_source",
    "source",
    "line_items_json",
    "benchmarks_json",
]

EXCEEDANCE_TARIFF_SCHEDULE = {
    **{f"2025-{month:02d}": {"price": 11.390, "source": "imputed_schedule"} for month in range(1, 13)},
    "2025-03": {"price": 11.390, "source": "observed_invoice"},
    "2025-06": {"price": 11.390, "source": "observed_invoice"},
    "2025-07": {"price": 11.390, "source": "observed_invoice"},
    "2025-08": {"price": 11.390, "source": "observed_invoice"},
    "2025-10": {"price": 11.390, "source": "observed_invoice"},
    "2025-12": {"price": 11.390, "source": "observed_invoice"},
    "2026-01": {"price": 7.650, "source": "observed_invoice"},
    "2026-02": {"price": 7.650, "source": "observed_invoice"},
}


@dataclass(frozen=True)
class ClassifiedPage:
    page_number: int
    role: str
    text: str


@dataclass(frozen=True)
class InvoiceHeader:
    invoice_no: str | None
    invoice_date: pd.Timestamp | None
    period_start: pd.Timestamp | None
    period_end: pd.Timestamp | None
    total_htva_eur: float | None
    tva_eur: float | None
    total_bill_eur: float | None


def _parse_eu_date(date_text: str | None) -> pd.Timestamp | None:
    if not date_text:
        return None
    normalized = str(date_text).strip().replace("/", ".").replace("-", ".")
    parsed = pd.to_datetime(normalized, format="%d.%m.%Y", errors="coerce")
    return None if pd.isna(parsed) else parsed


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


def _parse_french_long_date(day: str, month_name: str, year: str) -> pd.Timestamp | None:
    month = FRENCH_MONTHS.get(month_name.strip().lower())
    if month is None:
        return None
    return pd.Timestamp(year=int(year), month=month, day=int(day))


def parse_french_number(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip().replace("\u202f", " ").replace("\xa0", " ")
    if not text:
        return None
    if re.search(r"[eE][+-]?\d+", text):
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").replace(" ", "").replace(".", "").replace(",", ".")
    if text.startswith("-"):
        negative = True
        text = text[1:]
    if not re.fullmatch(r"\d+(?:\.\d+)?", text):
        return None
    value_float = float(text)
    return -value_float if negative else value_float


def _is_blank_storage_value(value: object) -> bool:
    if value is None or value is pd.NA:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(value, str) and value == ""


def _storage_value(value: object) -> object:
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        return value.isoformat()
    return value


def compact_electricity_bills_storage(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return pd.DataFrame(columns=ELECTRICITY_BILL_COMPACT_COLUMNS)
    rows: list[dict[str, object]] = []
    component_keys = [key for key, _ in COMPONENT_DEFINITIONS]
    benchmark_columns = [column for column in BENCHMARK_COLUMNS if column in dataframe.columns]
    for _, row in dataframe.iterrows():
        line_items: dict[str, dict[str, object]] = {}
        for key in component_keys:
            item: dict[str, object] = {}
            aliases = {
                "summary_amount_eur": AMOUNT_COLUMNS.get(key),
                "quantity": f"{key}_quantity",
                "unit_price": f"{key}_unit_price",
                "vat_percent": f"{key}_vat_percent",
                "amount_eur": f"{key}_amount_eur",
            }
            for alias, column in aliases.items():
                if column in dataframe.columns and not _is_blank_storage_value(row.get(column)):
                    item[alias] = _storage_value(row.get(column))
            if item:
                line_items[key] = item
        benchmarks = {
            column: _storage_value(row.get(column))
            for column in benchmark_columns
            if not _is_blank_storage_value(row.get(column))
        }
        base = {
            column: row.get(column, pd.NA)
            for column in ELECTRICITY_BILL_COMPACT_COLUMNS
            if column not in {"line_items_json", "benchmarks_json"}
        }
        base["line_items_json"] = json.dumps(line_items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        base["benchmarks_json"] = json.dumps(benchmarks, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        rows.append(base)
    return pd.DataFrame(rows, columns=ELECTRICITY_BILL_COMPACT_COLUMNS)


def expand_electricity_bills_storage(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty or "line_items_json" not in dataframe.columns:
        return dataframe.copy()
    rows: list[dict[str, object]] = []
    for _, row in dataframe.iterrows():
        expanded = {
            column: row.get(column, pd.NA)
            for column in dataframe.columns
            if column not in {"line_items_json", "benchmarks_json"}
        }
        raw_items = row.get("line_items_json", "{}")
        if not _is_blank_storage_value(raw_items):
            try:
                line_items = json.loads(str(raw_items))
            except json.JSONDecodeError:
                line_items = {}
            for key, item in line_items.items():
                summary_column = AMOUNT_COLUMNS.get(key)
                if summary_column and "summary_amount_eur" in item:
                    expanded[summary_column] = item["summary_amount_eur"]
                for alias in ("quantity", "unit_price", "vat_percent", "amount_eur"):
                    if alias in item:
                        expanded[f"{key}_{alias}"] = item[alias]
        raw_benchmarks = row.get("benchmarks_json", "{}")
        if not _is_blank_storage_value(raw_benchmarks):
            try:
                expanded.update(json.loads(str(raw_benchmarks)))
            except json.JSONDecodeError:
                pass
        rows.append(expanded)
    expanded_frame = pd.DataFrame(rows)
    for column in BILL_COLUMNS:
        if column not in expanded_frame.columns:
            expanded_frame[column] = pd.NA
    return expanded_frame[BILL_COLUMNS]


def sanitize_invoice_id(invoice_id: str | None) -> str | None:
    if invoice_id is None:
        return None
    cleaned = PAGE_SUFFIX_PATTERN.sub("", invoice_id.strip())
    if re.fullmatch(r"\d(?:[ \u00a0\u202f]?\d){9}", cleaned):
        cleaned = re.sub(r"\D", "", cleaned)
    return cleaned or None


def normalize_decimal_string(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().replace("\u202f", "").replace("\xa0", "").replace(" ", "")
    if "/" in cleaned:
        return cleaned
    return cleaned.replace(",", ".")


def normalize_historical_quantity(value: str | None, unit: str | None = None) -> str | None:
    normalized = normalize_decimal_string(value)
    if normalized is None:
        return None
    if "/" in normalized:
        return normalized
    if unit and unit.lower() == "kwh" and "," not in str(value) and re.fullmatch(r"-?[1-9]\.\d{3}", normalized):
        return normalized.replace(".", "")
    return normalized


def normalize_historical_consumption_value(value: str | None) -> str | None:
    return normalize_historical_quantity(value, "kWh")


def parse_normalized_number(value: str | None) -> float | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned or "/" in cleaned:
        return None
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", cleaned):
        return None
    return float(cleaned)


def _numeric_or_none(value: object) -> float | None:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, str):
        parsed = parse_normalized_number(normalize_decimal_string(value))
        return parsed
    try:
        if pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _effective_all_in_denominator(row: pd.Series | dict[str, object]) -> float | None:
    consumption = _numeric_or_none(row.get("consumption_kwh"))
    return consumption if consumption is not None and consumption > 0 else None


def reject_identifier_like_numbers(candidate: str | None, context_text: str = "") -> bool:
    if candidate is None:
        return True
    text = candidate.strip()
    if not text:
        return True
    if re.search(r"[eE][+-]?\d+", text):
        return True
    compact = re.sub(r"[^0-9]", "", text)
    lowered_context = context_text.lower()
    if any(keyword in lowered_context for keyword in DISALLOWED_ID_CONTEXT):
        if len(compact) >= 8 and "/" not in text:
            return True
    if len(compact) >= 10 and not any(unit.lower() in lowered_context for unit in [*ALLOWED_PRICE_UNITS, *ALLOWED_QUANTITY_UNITS]):
        return True
    return False


def _normalize_component_label(text: str) -> str:
    normalized = text.replace("Coûts de réseau", "Redevance volumétrique réseau")
    normalized = normalized.replace("Redevance fixe pour l’accès au réseau BT", "Redevance fixe puissance de référence 3 kW")
    normalized = normalized.replace("Consommation électricité jour", "Consommation énergie jour")
    normalized = normalized.replace("Prime mensuelle", "Prime énergie")
    normalized = normalized.replace("Remise Paperless", "Bonification domiciliation + facture électronique")
    normalized = re.sub(r"M[ée]canisme\s+de\s+compensation\s*-\s*A", "Fonds de compensation", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"Redevance\s+de\s+comptage\s+BT", "Location compteur", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"Redevance\s+volum[ée]trique\s*\*", "Redevance volumétrique réseau", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\bRedevance\s+fixe\b(?!\s+puissance)", "Redevance fixe puissance de référence 3 kW", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"Location compteur\s*\([^)]*\)", "Location compteur", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"Frais de location des appareils de mesure\s*\([^)]*\)", "Location compteur", normalized, flags=re.IGNORECASE)
    return normalized


def parse_billed_consumption_kwh(value: str | None) -> float | None:
    normalized = normalize_historical_consumption_value(value)
    return parse_normalized_number(normalized)


def classify_invoice_pages(page_texts: list[str]) -> list[ClassifiedPage]:
    classified: list[ClassifiedPage] = []
    for page_number, text in enumerate(page_texts, start=1):
        normalized = _normalize_component_label(text)
        label_hits = sum(1 for _, label in COMPONENT_DEFINITIONS if label.lower() in normalized.lower())
        if (INVOICE_ID_PATTERN.search(normalized) and _extract_invoice_date(normalized) is not None
                and (re.search(r"N[°o]\s*facture", normalized, re.IGNORECASE)
                     or re.search(r"Pour\s+la\s+p[ée]riode", normalized, re.IGNORECASE))):
            role = "header"
        elif label_hits >= 4 or ("montant (eur)" in normalized.lower() and "tva" in normalized.lower()):
            role = "billing_table"
        else:
            role = "informational"
        classified.append(ClassifiedPage(page_number=page_number, role=role, text=normalized))
    return classified


def extract_invoice_header(text: str) -> InvoiceHeader:
    invoice_match = INVOICE_ID_PATTERN.search(text)
    period_match = PERIOD_PATTERN.search(text)
    period_start = pd.to_datetime(period_match.group(1), format="%d.%m.%Y", errors="coerce") if period_match else None
    period_end = pd.to_datetime(period_match.group(2), format="%d.%m.%Y", errors="coerce") if period_match else None
    if period_match is None:
        long_period_match = re.search(
            r"Pour\s+la\s+p[ée]riode\s+du\s+(\d{1,2})\s+([A-Za-zéèêûùîïôöàç]+)\s+(\d{4})\s+au\s+(\d{1,2})\s+([A-Za-zéèêûùîïôöàç]+)\s+(\d{4})",
            text,
            flags=re.IGNORECASE,
        )
        if long_period_match:
            period_start = _parse_french_long_date(long_period_match.group(1), long_period_match.group(2), long_period_match.group(3))
            period_end = _parse_french_long_date(long_period_match.group(4), long_period_match.group(5), long_period_match.group(6))
    return InvoiceHeader(
        invoice_no=sanitize_invoice_id(invoice_match.group(0)) if invoice_match else None,
        invoice_date=_extract_invoice_date(text),
        period_start=None if period_start is None or pd.isna(period_start) else period_start,
        period_end=None if period_end is None or pd.isna(period_end) else period_end,
        total_htva_eur=_extract_amount_from_pattern(TOTAL_HTVA_PATTERN, text),
        tva_eur=_extract_tva_amount(text),
        total_bill_eur=_extract_total_bill(text),
    )


def _extract_date(pattern: re.Pattern[str], text: str) -> pd.Timestamp | None:
    match = pattern.search(text)
    if not match:
        return None
    value = pd.to_datetime(match.group(1), format="%d.%m.%Y", errors="coerce")
    return None if pd.isna(value) else value


def _extract_invoice_date(text: str) -> pd.Timestamp | None:
    patterns = [
        INVOICE_DATE_PATTERN,
        re.compile(r"Date\s*facture\s*:?\s*(\d{2}[./-]\d{2}[./-]\d{4})", re.IGNORECASE),
        re.compile(r"Date\s+d['’]émission\s*:?\s*(\d{2}[./-]\d{2}[./-]\d{4})", re.IGNORECASE),
        re.compile(r"Facture\s+du\s*(\d{2}[./-]\d{2}[./-]\d{4})", re.IGNORECASE),
    ]
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        parsed = _parse_eu_date(match.group(1))
        if parsed is not None:
            return parsed
    long_match = re.search(
        r"\b(?:Luxembourg,\s+le|Facture\s+du)\s+(\d{1,2})\s+([A-Za-zéèêûùîïôöàç]+)\s+(\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if long_match:
        return _parse_french_long_date(long_match.group(1), long_match.group(2), long_match.group(3))
    return None


def extract_electricity_account(text: str) -> dict[str, str]:
    """Keep printed account identifiers as text, separately from invoice totals."""
    text = text.replace("\u00a0", " ").replace("\u202f", " ")
    account = {}
    if re.search(r"leoenergy\.lu|leonergy\.lu|Leo\s+S\.A\.", text, re.I):
        account["provider"] = "Leo (Enovos)"
    elif re.search(r"\benovos\b", text, re.I):
        account["provider"] = "Enovos"
    refs = re.search(
        r"N[°o]\s*facture\s*:\s*N[°o]\s*client\s*:\s*Compte\s+client\s*:\s*\n?([\d ]+)",
        text, re.I,
    )
    if refs:
        groups = re.findall(r"\d+", refs.group(1))
        if len(groups) == 10:
            account.update(customer_no="".join(groups[4:7]), client_account="".join(groups[7:10]))
        elif len(groups) == 3:
            account.update(customer_no=groups[1], client_account=groups[2])
    for key, label in (("customer_no", r"N[°o]\s*client"),
                       ("client_account", r"Compte\s+client"),
                       ("installation_no", r"N[°o]\s*installation")):
        match = re.search(rf"{label}\s*:[ \t]*([\d][\d ]*)", text, re.I)
        if match:
            account[key] = re.sub(r"\s", "", match.group(1))
    pod = re.search(r"\bPOD\s*:\s*([A-Z0-9]+)", text, re.I)
    if pod:
        account["pod"] = pod.group(1)
    meter = re.search(r"N[°o]\s*compteur\s*:[^\n]*\n\s*([A-Z0-9]+)\s+\d{2}[./]", text, re.I)
    if meter:
        account["meter_no"] = meter.group(1)
    return account


def extract_invoice_metadata(text: str) -> dict[str, object]:
    tariff_match = re.search(r"\bTarif\s*:\s*([^\n]+)", text, flags=re.IGNORECASE)
    due_match = re.search(
        r"Date\s+d['’][ée]ch[ée]ance\s*:\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    contract_match = re.search(
        r"Fin\s+de\s+contrat\s*:\s*(\d{1,2})\s+([A-Za-zéèêûùîïôöàç]+)\s+(\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    power_match = re.search(
        r"(\d+(?:[.,]\d+)?)\s*kW\s+Puissance\s+de\s+Ref",
        text,
        flags=re.IGNORECASE,
    )
    intensity_match = re.search(
        r"(\d+(?:[.,]\d+)?)\s*A\s+Intensit[ée]\s*/\s*Phase",
        text,
        flags=re.IGNORECASE,
    )
    contract_end = None
    if contract_match:
        contract_end = _parse_french_long_date(
            contract_match.group(1), contract_match.group(2), contract_match.group(3)
        )
    return {
        "account_json": json.dumps(extract_electricity_account(text), ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        "tariff_name": tariff_match.group(1).strip() if tariff_match else pd.NA,
        "due_date": _parse_eu_date(due_match.group(1)) if due_match else pd.NaT,
        "contract_end_date": contract_end if contract_end is not None else pd.NaT,
        "reference_power_kw": parse_french_number(power_match.group(1)) if power_match else pd.NA,
        "meter_intensity_a": parse_french_number(intensity_match.group(1)) if intensity_match else pd.NA,
    }


def _extract_amount_from_pattern(pattern: re.Pattern[str], text: str) -> float | None:
    match = pattern.search(text)
    if not match:
        return None
    return parse_french_number(match.group(1))


def _extract_total_bill(text: str) -> float | None:
    for pattern in TOTAL_BILL_PATTERNS:
        value = _extract_amount_from_pattern(pattern, text)
        if value is not None:
            return value
    for line in text.splitlines():
        lowered = line.lower()
        if "fourniture d'électricité" not in lowered and "fourniture d’electricite" not in lowered:
            continue
        amounts = re.findall(r"-?\d+(?:[.,]\d+)?", line)
        for token in reversed(amounts):
            parsed = parse_french_number(token)
            if parsed is not None:
                return parsed
    return None


def _extract_tva_amount(text: str) -> float | None:
    for line in text.splitlines():
        line_clean = line.strip()
        lowered = line_clean.lower()
        if not lowered.startswith("tva"):
            continue
        if any(marker in lowered for marker in ("matricule", "identification", "autorisation", "rc ", " lu")):
            continue
        amounts = re.findall(r"-?\d+(?:[.,]\d+)?", line_clean)
        for token in reversed(amounts):
            parsed = parse_french_number(token)
            if parsed is None:
                continue
            if 0 <= abs(parsed) < 10000:
                return parsed
    fallback = _extract_amount_from_pattern(TVA_PATTERN, text)
    if fallback is not None and abs(fallback) < 10000:
        return fallback
    return None


def extract_benchmark_block(text: str) -> dict[str, float | None]:
    extracted: dict[str, float | None] = {}
    patterns = {
        "benchmark_1_person": re.compile(r"1\s+personne\s+(\d+)", re.IGNORECASE),
        "benchmark_2_persons": re.compile(r"2\s+personnes\s+(\d+)", re.IGNORECASE),
        "benchmark_3_persons": re.compile(r"3\s+personnes\s+(\d+)", re.IGNORECASE),
        "benchmark_4_persons": re.compile(r"4\s+personnes\s+(\d+)", re.IGNORECASE),
        "benchmark_4plus_persons": re.compile(r"4\+\s*personnes\s+(\d+)", re.IGNORECASE),
    }
    for column, pattern in patterns.items():
        match = pattern.search(text)
        extracted[column] = float(match.group(1)) if match else None
    return extracted


def extract_consumption_block(text: str) -> dict[str, object]:
    normalized = _normalize_component_label(text)
    match = re.search(
        r"P[ée]riode\s+Multiplicateur\s+Consommation\s+kWh(?P<block>.*?)(?:Montant\s+\(EUR\)|Energie\s+et\s+fourniture|Coûts\s+R[ée]seaux|Taxes|Consommation énergie jour|Prime énergie)",
        normalized,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return {"consumption_block_found": False, "consumption_kwh": pd.NA, "consumption_block_raw": pd.NA}
    block = match.group("block")
    line_match = re.search(
        r"(\d{2}\.\d{2}\.\d{4})\s*(?:-\s*)?(\d{2}\.\d{2}\.\d{4})\s+(\d+(?:[.,]\d+)?)\s+(\d+(?:[.,]\d+)?)",
        block,
        flags=re.IGNORECASE,
    )
    if not line_match:
        return {"consumption_block_found": True, "consumption_kwh": pd.NA, "consumption_block_raw": pd.NA}
    raw_consumption = line_match.group(4)
    consumption_kwh = parse_billed_consumption_kwh(raw_consumption)
    return {
        "consumption_block_found": True,
        "consumption_block_raw": normalize_historical_consumption_value(raw_consumption) if raw_consumption else pd.NA,
        "consumption_kwh": consumption_kwh if consumption_kwh is not None else pd.NA,
    }


def _extract_row_block(text: str, label: str, next_labels: list[str]) -> str | None:
    start = text.lower().find(label.lower())
    if start < 0:
        return None
    end = len(text)
    for next_label in next_labels:
        position = text.lower().find(next_label.lower(), start + len(label))
        if position != -1:
            end = min(end, position)
    totals_markers = [
        "total htva",
        "décompte htva",
        "decompte htva",
        "tva",
        "montant total",
        "consommations moyennes au luxembourg",
        "utilisation infrastructure réseau",
        "taxes réglementées",
        "taxes reglementees",
        "remise",
        "coûts réseau et comptage",
        "couts reseau et comptage",
    ]
    for marker in totals_markers:
        position = text.lower().find(marker, start + len(label))
        if position != -1:
            end = min(end, position)
    block = text[start:end].strip()
    lines = [line for line in block.splitlines() if line.strip()]
    if len(lines) > 1:
        pruned: list[str] = []
        detail_seen = False
        for line in lines:
            if detail_seen and re.fullmatch(r"\s*-?\d+(?:[.,]\d+)?\s*", line):
                continue
            pruned.append(line)
            if re.search(r"(?:Ct/kWh|EUR/a|EUR/kWh|EUR/mois)\b", line, flags=re.IGNORECASE):
                detail_seen = True
        block = "\n".join(pruned)
    return block


def _clean_row_text_for_parsing(row_text: str) -> str:
    cleaned = re.sub(r"\([^)]*(?:N°|n°|cpt|compteur|POD)[^)]*\)", "", row_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?:N°|n°)\s*(?:cpt|compteur|client|pod)?\s*:?\s*[A-Z0-9]{8,}", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:SAG\d{6,}|LU\d{10,}|V\d{6,}|D\d{9})\b", "", cleaned, flags=re.IGNORECASE)
    return cleaned


def _extract_quantity(row_text: str) -> str | None:
    for match in re.finditer(r"(-?\d+(?:[.,]\d+)?(?:/\d+)?)\s*(kWh|a|mois|kW|A)\b", row_text, flags=re.IGNORECASE):
        candidate = match.group(1)
        unit = match.group(2)
        context = row_text[max(0, match.start() - 20): match.end() + 20]
        if unit.lower() == "kw" and "référence" in context.lower():
            continue
        if not reject_identifier_like_numbers(candidate, context):
            return normalize_historical_quantity(candidate, unit)
    return None


def _extract_tariff_row_quantity(row_text: str) -> str | None:
    without_period = re.sub(
        r"\d{2}\.\d{2}\.\d{4}\s*-\s*\d{2}\.\d{2}\.\d{4}",
        " ",
        row_text,
        count=1,
    )
    match = re.search(
        r"(?<![A-Z0-9])(-?\d+(?:[.,]\d+)?(?:/\d+)?)\s+-?\d+(?:[.,]\d+)?\s*(Ct/kWh|EUR/a|EUR/kWh|EUR/mois)\b",
        without_period,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    candidate = match.group(1)
    price_unit = match.group(2).lower()
    unit = "kWh" if price_unit in {"ct/kwh", "eur/kwh"} else "a"
    return normalize_historical_quantity(candidate, unit)


def _extract_unit_price(row_text: str) -> str | None:
    for match in re.finditer(r"(-?\d+(?:[.,]\d+)?)\s*(Ct/kWh|EUR/a|EUR/kWh|EUR/mois)\b", row_text, flags=re.IGNORECASE):
        candidate = match.group(1)
        context = row_text[max(0, match.start() - 20): match.end() + 20]
        if not reject_identifier_like_numbers(candidate, context):
            return normalize_decimal_string(candidate)
    return None


def _extract_vat(row_text: str) -> float | None:
    unit_price_match = re.search(
        r"-?\d+(?:[.,]\d+)?\s*(?:Ct/kWh|EUR/a|EUR/kWh|EUR/mois)\s+(\d+(?:[.,]\d+)?)",
        row_text,
        flags=re.IGNORECASE,
    )
    if unit_price_match:
        parsed = parse_french_number(unit_price_match.group(1))
        if parsed is not None and 0 <= parsed <= 25:
            return parsed
    for match in re.finditer(r"(\d+(?:[.,]\d+)?)\s*%?", row_text):
        candidate = match.group(1)
        value = parse_french_number(candidate)
        if value is None:
            continue
        if 0 <= value <= 25:
            return value
    return None


def _extract_amount(row_text: str) -> float | None:
    numeric_matches = list(re.finditer(r"\(?-?\d+(?:[.,]\d+)?\)?", row_text))
    for match in reversed(numeric_matches):
        candidate = match.group(0)
        context = row_text[max(0, match.start() - 25): match.end() + 25]
        if reject_identifier_like_numbers(candidate, context):
            continue
        value = parse_french_number(candidate)
        if value is None:
            continue
        if abs(value) > 1_000_000:
            continue
        return value
    return None


def parse_component_row(component_key: str, row_text: str) -> dict[str, object]:
    cleaned = _clean_row_text_for_parsing(row_text)
    quantity = _extract_quantity(cleaned) or _extract_tariff_row_quantity(cleaned)
    unit_price = _extract_unit_price(cleaned)
    vat_percent = _extract_vat(cleaned)
    amount_eur = _extract_amount(cleaned)
    return {
        f"{component_key}_quantity": quantity if quantity is not None else pd.NA,
        f"{component_key}_unit_price": unit_price if unit_price is not None else pd.NA,
        f"{component_key}_vat_percent": vat_percent if vat_percent is not None else pd.NA,
        f"{component_key}_amount_eur": amount_eur if amount_eur is not None else pd.NA,
        AMOUNT_COLUMNS[component_key]: amount_eur if amount_eur is not None else pd.NA,
    }


def _extract_discount_lines(text: str) -> list[tuple[float, float | None]]:
    section_match = re.search(
        r"(?:^|\n)[ \t]*Remise\s+du\s+au\b(?P<section>.*?)(?:\n[ \t]*Utilisation\s+infrastructure\s+r[ée]seau|\n[ \t]*Co[uû]ts\s+r[ée]seau\s+et\s+comptage|\n[ \t]*(?:Total|D[ée]compte)\s+HTVA|\Z)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not section_match:
        return []

    discounts: list[tuple[float, float | None]] = []
    for line in section_match.group("section").splitlines():
        if not re.search(r"(?:Ct/kWh|EUR/a|EUR/kWh|EUR/mois)\b", line, flags=re.IGNORECASE):
            continue
        amount = _extract_amount(line)
        if amount is not None:
            discounts.append((amount, _extract_vat(line)))
    return discounts


def extract_exceedance_unit_price(row: pd.Series) -> tuple[float | None, str]:
    raw_unit_price = row.get("exceedance_unit_price")
    if isinstance(raw_unit_price, str):
        parsed = parse_normalized_number(raw_unit_price)
        if parsed is not None:
            amount = pd.to_numeric(pd.Series([row.get("exceedance_eur")]), errors="coerce").iloc[0]
            quantity = pd.to_numeric(pd.Series([row.get("exceedance_quantity_kwh")]), errors="coerce").iloc[0]
            if parsed < 1 and pd.notna(amount) and pd.notna(quantity) and abs((float(quantity) * parsed) - float(amount)) <= 0.05:
                parsed = round(parsed * 100.0, 6)
            return parsed, "observed_invoice"
    month = str(row.get("month") or "")
    if month in EXCEEDANCE_TARIFF_SCHEDULE:
        schedule = EXCEEDANCE_TARIFF_SCHEDULE[month]
        return float(schedule["price"]), str(schedule["source"])
    fallback = EXCEEDANCE_TARIFF_SCHEDULE["2025-01"]
    return float(fallback["price"]), str(fallback["source"])


def extract_billing_table(text: str) -> dict[str, object]:
    normalized = _normalize_component_label(text)
    extracted: dict[str, object] = {}
    labels = [label for _, label in COMPONENT_DEFINITIONS]
    for index, (component_key, label) in enumerate(COMPONENT_DEFINITIONS):
        next_labels = [other for other in labels if other != label]
        row_block = _extract_row_block(normalized, label, next_labels)
        row_fields = parse_component_row(component_key, row_block or label)
        extracted.update(row_fields)
    discount_lines = _extract_discount_lines(normalized)
    if discount_lines:
        discount_total = round(sum(amount for amount, _ in discount_lines), 2)
        discount_vat_rates = {vat for _, vat in discount_lines if vat is not None}
        extracted["bonification_eur"] = discount_total
        extracted["bonification_amount_eur"] = discount_total
        extracted["bonification_quantity"] = pd.NA
        extracted["bonification_unit_price"] = pd.NA
        extracted["bonification_vat_percent"] = discount_vat_rates.pop() if len(discount_vat_rates) == 1 else pd.NA
    consumption_raw = extracted.get("energie_consommation_jour_quantity")
    extracted["consumption_kwh"] = parse_normalized_number(consumption_raw) if isinstance(consumption_raw, str) else pd.NA
    exceedance_raw = extracted.get("exceedance_quantity")
    extracted["exceedance_quantity_kwh"] = parse_normalized_number(exceedance_raw) if isinstance(exceedance_raw, str) else pd.NA
    return extracted


def validate_billed_consumption(
    *,
    invoice_no: str,
    month: object,
    consumption_block_found: bool,
    block_value: object,
    fallback_value: object,
) -> dict[str, object]:
    fallback_used = False
    validation_status = "ok"
    extracted = block_value
    if extracted is pd.NA or extracted is None or (isinstance(extracted, float) and math.isnan(extracted)):
        if fallback_value is not pd.NA and fallback_value is not None and not (isinstance(fallback_value, float) and math.isnan(fallback_value)):
            extracted = fallback_value
            fallback_used = True
            validation_status = "fallback_used"
        elif consumption_block_found:
            validation_status = "missing_consumption_block_value"
    if extracted is not pd.NA and extracted is not None and not (isinstance(extracted, float) and math.isnan(extracted)):
        numeric = float(extracted)
        if numeric <= 0:
            validation_status = "invalid_non_positive"
        if fallback_value is not pd.NA and fallback_value is not None and not (isinstance(fallback_value, float) and math.isnan(fallback_value)):
            if abs(float(fallback_value) - numeric) > 1.0:
                validation_status = "block_fallback_mismatch"
    return {
        "invoice_no": invoice_no,
        "month": month,
        "consumption_block_found": consumption_block_found,
        "extracted_consumption_kwh": extracted,
        "fallback_used": fallback_used,
        "validation_status": validation_status,
    }


def _empty_bill_row() -> dict[str, object]:
    row = {column: pd.NA for column in BILL_COLUMNS}
    row["source"] = "invoice_pdf"
    row["timestamp"] = pd.NaT
    return row


def extract_invoice_pages(file_bytes: bytes) -> list[ClassifiedPage]:
    page_texts: list[str] = []
    with pdfplumber.open(BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            page_texts.append(page.extract_text() or "")
    return classify_invoice_pages(page_texts)


def consolidate_invoice_to_bills_row(pages: list[ClassifiedPage], source_name: str, sequence: int = 1) -> dict[str, object]:
    row = _empty_bill_row()
    header_text = "\n".join(page.text for page in pages if page.role == "header")
    billing_text = "\n".join(page.text for page in pages if page.role == "billing_table")
    info_text = "\n".join(page.text for page in pages if page.role != "informational")
    full_text = "\n".join(page.text for page in pages)
    header = extract_invoice_header(header_text or info_text or full_text)
    full_header = extract_invoice_header(full_text)
    if any(value is None for value in (header.invoice_date, header.total_htva_eur, header.tva_eur, header.total_bill_eur)):
        header = InvoiceHeader(
            invoice_no=header.invoice_no or full_header.invoice_no,
            invoice_date=header.invoice_date or full_header.invoice_date,
            period_start=header.period_start or full_header.period_start,
            period_end=header.period_end or full_header.period_end,
            total_htva_eur=header.total_htva_eur if header.total_htva_eur is not None else full_header.total_htva_eur,
            tva_eur=header.tva_eur if header.tva_eur is not None else full_header.tva_eur,
            total_bill_eur=header.total_bill_eur if header.total_bill_eur is not None else full_header.total_bill_eur,
        )
    row["invoice_no"] = header.invoice_no or f"{Path(source_name).stem}-invoice-{sequence}"
    row["invoice_date"] = header.invoice_date
    row["period_start"] = header.period_start
    row["period_end"] = header.period_end
    row["total_htva_eur"] = header.total_htva_eur
    row["tva_eur"] = header.tva_eur
    row["total_bill_eur"] = header.total_bill_eur
    if header.period_end is not None and not pd.isna(header.period_end):
        row["timestamp"] = pd.Timestamp(header.period_end).normalize()
        row["month"] = pd.Timestamp(header.period_end).strftime("%Y-%m")
    row.update(extract_benchmark_block(info_text))
    consumption_block = extract_consumption_block(billing_text)
    billing_fields = extract_billing_table(billing_text)
    row.update(billing_fields)
    consumption_diagnostic = validate_billed_consumption(
        invoice_no=str(row["invoice_no"]),
        month=row["month"],
        consumption_block_found=bool(consumption_block["consumption_block_found"]),
        block_value=consumption_block["consumption_kwh"],
        fallback_value=billing_fields.get("consumption_kwh"),
    )
    row["consumption_kwh"] = consumption_diagnostic["extracted_consumption_kwh"]
    if pd.notna(row.get("consumption_kwh")) and pd.notna(row.get("total_bill_eur")) and float(row["consumption_kwh"]) != 0:
        row["all_in_eur_per_kwh"] = round(float(row["total_bill_eur"]) / float(row["consumption_kwh"]), 4)
    row["source"] = "invoice_pdf"
    row["source_document"] = Path(source_name).name
    row["source_pages"] = ",".join(str(page.page_number) for page in pages)
    payment_total = _extract_amount_from_pattern(
        re.compile(r"Total\s+prélevé\s+le\s+\d{2}\.\d{2}\.\d{4}\s+([()\-0-9., ]+)", re.IGNORECASE), header_text
    )
    if payment_total is None:
        payment_total = _extract_amount_from_pattern(
            re.compile(r"Total\s+[àa]\s+payer(?:\s+TTC)?(?:\s+€)?\s+([()\-0-9., ]+)", re.IGNORECASE),
            header_text,
        )
    row["payment_total_eur"] = payment_total
    row["account_balance_eur"] = _extract_amount_from_pattern(
        re.compile(r"Solde\s+de\s+votre\s+compte\s+([()\-0-9., ]+)", re.IGNORECASE), header_text
    )
    row.update(extract_invoice_metadata(full_text))
    row["_consumption_diagnostic"] = consumption_diagnostic
    validate_invoice_row(row)
    return row


def group_pages_into_invoices(classified_pages: list[ClassifiedPage]) -> list[list[ClassifiedPage]]:
    groups: list[list[ClassifiedPage]] = []
    current: list[ClassifiedPage] = []
    seen_header = False
    for page in classified_pages:
        if page.role == "header" and seen_header and current:
            groups.append(current)
            current = [page]
            seen_header = True
            continue
        current.append(page)
        if page.role == "header":
            seen_header = True
    if current:
        groups.append(current)
    return groups


def consolidate_invoice_pages_to_bills(classified_pages: list[ClassifiedPage], source_name: str) -> pd.DataFrame:
    rows = [consolidate_invoice_to_bills_row(group, source_name, sequence=index) for index, group in enumerate(group_pages_into_invoices(classified_pages), start=1)]
    diagnostics = [row.pop("_consumption_diagnostic") for row in rows if "_consumption_diagnostic" in row]
    _write_consumption_diagnostics(diagnostics)
    return normalize_bills_dataframe(pd.DataFrame(rows))


def validate_invoice_row(row: dict[str, object]) -> None:
    invoice_no = sanitize_invoice_id(str(row.get("invoice_no"))) if row.get("invoice_no") is not pd.NA else None
    if not invoice_no or not re.fullmatch(r"(?:D\d{9}|\d{10})", invoice_no):
        raise ValueError("Invoice number is missing or malformed.")
    for field in ("invoice_date", "period_start", "period_end"):
        value = pd.to_datetime(row.get(field), errors="coerce")
        if pd.isna(value):
            raise ValueError(f"Invoice field '{field}' is missing or invalid.")
    numeric_fields = [
        "consumption_kwh",
        "total_htva_eur",
        "tva_eur",
        "total_bill_eur",
        "energy_amount_eur",
        "prime_energy_eur",
        "bonification_eur",
        "network_volumetric_eur",
        "exceedance_eur",
        "fixed_3kw_eur",
        "meter_rent_eur",
        "compensation_fund_eur",
        "electricity_tax_eur",
    ]
    for field in numeric_fields:
        value = row.get(field)
        if value is pd.NA or value is None or (isinstance(value, float) and math.isnan(value)):
            continue
        if isinstance(value, str) and re.search(r"[eE][+-]?\d+", value):
            raise ValueError(f"Invoice field '{field}' contains scientific-notation artifact.")
        numeric = float(value)
        if abs(numeric) > 1_000_000:
            raise ValueError(f"Invoice field '{field}' is implausibly large.")
    total_htva = row.get("total_htva_eur")
    tva = row.get("tva_eur")
    total_bill = row.get("total_bill_eur")
    if all(value is not None and value is not pd.NA and not (isinstance(value, float) and math.isnan(value)) for value in (total_htva, tva, total_bill)):
        if abs((float(total_htva) + float(tva)) - float(total_bill)) > 0.05:
            raise ValueError("Invoice totals do not reconcile: total_htva + tva != total_bill.")
    component_sum = 0.0
    component_count = 0
    for column in AMOUNT_COLUMNS.values():
        value = row.get(column)
        if value is None or value is pd.NA or (isinstance(value, float) and math.isnan(value)):
            continue
        component_sum += float(value)
        component_count += 1
    if component_count and total_htva is not None and total_htva is not pd.NA and not (isinstance(total_htva, float) and math.isnan(total_htva)):
        if abs(component_sum - float(total_htva)) > 0.15:
            raise ValueError("Invoice component amounts do not reconcile with total HTVA.")
    consumption_value = row.get("consumption_kwh")
    if consumption_value is not None and consumption_value is not pd.NA and not (isinstance(consumption_value, float) and math.isnan(consumption_value)):
        if float(consumption_value) <= 0:
            raise ValueError("Invoice billed consumption must be positive.")


def normalize_bills_dataframe(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return pd.DataFrame(columns=BILL_COLUMNS)
    bills = dataframe.copy()
    for column in BILL_COLUMNS:
        if column not in bills.columns:
            bills[column] = pd.NA
    for column in ("timestamp", "invoice_date", "period_start", "period_end", "due_date", "contract_end_date"):
        bills[column] = pd.to_datetime(bills[column], errors="coerce")
    bills["invoice_no"] = bills["invoice_no"].astype("string").map(sanitize_invoice_id)
    bills["month"] = bills["month"].astype("string")
    if bills["month"].isna().any():
        bills.loc[bills["month"].isna() & bills["period_end"].notna(), "month"] = bills.loc[
            bills["month"].isna() & bills["period_end"].notna(), "period_end"
        ].dt.strftime("%Y-%m")
    numeric_columns = [
        "payment_total_eur",
        "account_balance_eur",
        "reference_power_kw",
        "meter_intensity_a",
        "total_htva_eur",
        "tva_eur",
        "total_bill_eur",
        "consumption_kwh",
        "energy_amount_eur",
        "prime_energy_eur",
        "bonification_eur",
        "network_volumetric_eur",
        "exceedance_eur",
        "exceedance_quantity_kwh",
        "exceedance_unit_price_ct_per_kwh",
        "fixed_3kw_eur",
        "meter_rent_eur",
        "compensation_fund_eur",
        "electricity_tax_eur",
        "all_in_eur_per_kwh",
        "energie_consommation_jour_vat_percent",
        "energie_consommation_jour_amount_eur",
        "prime_energy_vat_percent",
        "prime_energy_amount_eur",
        "bonification_vat_percent",
        "bonification_amount_eur",
        "network_volumetric_vat_percent",
        "network_volumetric_amount_eur",
        "exceedance_vat_percent",
        "exceedance_amount_eur",
        "fixed_3kw_vat_percent",
        "fixed_3kw_amount_eur",
        "meter_rent_vat_percent",
        "meter_rent_amount_eur",
        "compensation_fund_vat_percent",
        "compensation_fund_amount_eur",
        "electricity_tax_vat_percent",
        "electricity_tax_amount_eur",
        "benchmark_1_person",
        "benchmark_2_persons",
        "benchmark_3_persons",
        "benchmark_4_persons",
        "benchmark_4plus_persons",
    ]
    for column in numeric_columns:
        bills[column] = pd.to_numeric(bills[column], errors="coerce")
    for column in [field for field in BILL_COLUMNS if field.endswith("_quantity") or field.endswith("_unit_price")]:
        bills[column] = bills[column].astype("string")
    denominators = bills.apply(_effective_all_in_denominator, axis=1)
    valid = bills["total_bill_eur"].notna() & pd.Series(denominators, index=bills.index).notna()
    bills.loc[valid, "all_in_eur_per_kwh"] = (
        bills.loc[valid, "total_bill_eur"] / pd.Series(denominators, index=bills.index).loc[valid]
    ).round(4)
    bills["source"] = bills["source"].astype("string").fillna("invoice_pdf")
    for column in ("exceedance_unit_price_source", "exceedance_eur_source"):
        bills[column] = bills[column].astype("string")
    bills = bills.dropna(subset=["invoice_no"])
    # Verified PDFs take precedence over imported historical rows.
    bills["_source_priority"] = bills["source"].eq("invoice_pdf").astype(int)
    bills = bills.sort_values("_source_priority", kind="stable")
    bills = bills.drop_duplicates(subset=["invoice_no"], keep="last").drop(columns="_source_priority")
    bills = bills.sort_values("period_end", na_position="last").reset_index(drop=True)
    return enrich_bills_with_exceedance_estimates(bills)[BILL_COLUMNS]


def process_invoice_pdf_bytes(file_bytes: bytes, source_name: str) -> pd.DataFrame:
    return consolidate_invoice_pages_to_bills(extract_invoice_pages(file_bytes), source_name)


def _load_monthly_exceedance_quantity_from_api() -> pd.DataFrame:
    settings = load_settings()
    path = settings.paths.electricity_master
    if not path.exists():
        return pd.DataFrame(columns=["month", "exceedance_quantity_kwh"])
    frame = pd.read_csv(path, parse_dates=["timestamp"])
    if frame.empty or "power_kw" not in frame.columns:
        return pd.DataFrame(columns=["month", "exceedance_quantity_kwh"])
    source_values = frame.get("source", pd.Series(["unknown"] * len(frame), dtype="string")).astype("string").fillna("unknown")
    metering = frame.loc[~source_values.str.contains("invoice", case=False, na=False)].copy()
    metering["timestamp"] = pd.to_datetime(metering["timestamp"], errors="coerce")
    metering["power_kw"] = pd.to_numeric(metering["power_kw"], errors="coerce")
    metering = metering.dropna(subset=["timestamp", "power_kw"])
    from utils.data_loader import resolve_source_conflicts

    metering = resolve_source_conflicts(metering, "electricity")
    if metering.empty:
        return pd.DataFrame(columns=["month", "exceedance_quantity_kwh"])
    metering["month"] = metering["timestamp"].dt.strftime("%Y-%m")
    missing_energy = pd.Series(float("nan"), index=metering.index)
    energy = pd.to_numeric(metering.get("active_consumption_kwh", missing_energy), errors="coerce")
    energy = energy.fillna(pd.to_numeric(metering.get("consumption_kwh", missing_energy), errors="coerce"))
    duration_hours = (energy / metering["power_kw"].where(metering["power_kw"].gt(0))).fillna(0.25)
    metering["exceedance_quantity_kwh"] = np.maximum(metering["power_kw"] - 3.0, 0.0) * duration_hours
    return (
        metering.groupby("month", as_index=False)["exceedance_quantity_kwh"]
        .sum()
        .sort_values("month")
        .reset_index(drop=True)
    )


def validate_exceedance_price_amount_identity(dataframe: pd.DataFrame) -> None:
    logger = get_logger("invoice_parsing", load_settings().paths.logs_dir)
    if dataframe.empty:
        return
    observed = dataframe[
        dataframe["exceedance_eur"].notna()
        & dataframe["exceedance_quantity_kwh"].notna()
        & dataframe["exceedance_unit_price_ct_per_kwh"].notna()
    ].copy()
    if observed.empty:
        return
    expected = observed["exceedance_quantity_kwh"] * observed["exceedance_unit_price_ct_per_kwh"] / 100.0
    mismatched = observed.loc[(expected - observed["exceedance_eur"]).abs() > 0.25, ["invoice_no", "month", "exceedance_quantity_kwh", "exceedance_unit_price_ct_per_kwh", "exceedance_eur"]]
    if not mismatched.empty:
        logger.warning("exceedance identity mismatches | rows=%s sample=%s", len(mismatched), mismatched.head(10).to_dict("records"))


def enrich_bills_with_exceedance_estimates(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return dataframe
    bills = dataframe.copy()
    complete_invoice = bills["source"].eq("invoice_pdf") & bills["total_htva_eur"].notna()
    monthly_exceedance = _load_monthly_exceedance_quantity_from_api()
    if not monthly_exceedance.empty:
        bills = bills.merge(monthly_exceedance, on="month", how="left", suffixes=("", "_api"))
        if "exceedance_quantity_kwh_api" in bills.columns:
            bills["exceedance_quantity_kwh"] = pd.to_numeric(bills.get("exceedance_quantity_kwh"), errors="coerce")
            missing_non_invoice_quantity = bills["exceedance_quantity_kwh"].isna() & ~complete_invoice
            bills.loc[missing_non_invoice_quantity, "exceedance_quantity_kwh"] = bills.loc[
                missing_non_invoice_quantity, "exceedance_quantity_kwh_api"
            ]
            bills = bills.drop(columns=["exceedance_quantity_kwh_api"])
    bills["exceedance_unit_price_ct_per_kwh"] = pd.to_numeric(bills.get("exceedance_unit_price_ct_per_kwh"), errors="coerce")
    unit_price_sources: list[str] = []
    unit_prices: list[float | None] = []
    for _, row in bills.iterrows():
        unit_price, source = extract_exceedance_unit_price(row)
        current = pd.to_numeric(pd.Series([row.get("exceedance_unit_price_ct_per_kwh")]), errors="coerce").iloc[0]
        unit_prices.append(float(current) if pd.notna(current) else unit_price)
        unit_price_sources.append(str(row.get("exceedance_unit_price_source")) if pd.notna(row.get("exceedance_unit_price_source")) else source)
    bills["exceedance_unit_price_ct_per_kwh"] = unit_prices
    bills["exceedance_unit_price_source"] = pd.Series(unit_price_sources, dtype="string")
    # A complete invoice is authoritative; local estimates are not billed charges.
    stale_estimate = complete_invoice & bills["exceedance_eur_source"].eq("estimated_from_leneda_api").fillna(False)
    bills.loc[stale_estimate, "exceedance_eur"] = np.nan
    bills.loc[stale_estimate, "exceedance_eur_source"] = pd.NA
    unbilled_exceedance = complete_invoice & bills["exceedance_eur"].isna()
    bills.loc[unbilled_exceedance, "exceedance_quantity_kwh"] = np.nan
    bills.loc[unbilled_exceedance, "exceedance_unit_price_ct_per_kwh"] = np.nan
    bills.loc[unbilled_exceedance, "exceedance_unit_price_source"] = pd.NA
    observed_mask = bills["exceedance_eur"].notna()
    bills.loc[observed_mask & bills["exceedance_eur_source"].isna(), "exceedance_eur_source"] = "observed_invoice"
    estimated_mask = (~complete_invoice) & bills["exceedance_eur"].isna() & bills["exceedance_quantity_kwh"].notna() & bills["exceedance_unit_price_ct_per_kwh"].notna()
    bills.loc[estimated_mask, "exceedance_eur"] = (
        bills.loc[estimated_mask, "exceedance_quantity_kwh"] * bills.loc[estimated_mask, "exceedance_unit_price_ct_per_kwh"] / 100.0
    ).round(2)
    bills.loc[estimated_mask, "exceedance_eur_source"] = "estimated_from_leneda_api"
    validate_exceedance_price_amount_identity(bills)
    return bills


def _write_consumption_diagnostics(diagnostics: list[dict[str, object]]) -> None:
    if not diagnostics:
        return
    settings = load_settings()
    pd.DataFrame(diagnostics).to_csv(settings.paths.logs_dir / "electricity_consumption_extraction_diagnostics.csv", index=False)


def validate_bills_dataframe(dataframe: pd.DataFrame) -> None:
    if dataframe.empty:
        return
    duplicates = dataframe.duplicated(subset=["invoice_no", "source"]).sum()
    if duplicates:
        raise ValueError("Bills layer must contain one row per invoice number and source.")
    bad_ids = dataframe["invoice_no"].astype("string").str.contains(PAGE_SUFFIX_PATTERN, na=False).sum()
    if bad_ids:
        raise ValueError("Bills layer must not contain page-suffixed invoice identifiers.")


def _write_bills_master(dataframe: pd.DataFrame) -> pd.DataFrame:
    settings = load_settings()
    normalized = normalize_bills_dataframe(expand_electricity_bills_storage(dataframe))
    validate_bills_dataframe(normalized)
    compact_electricity_bills_storage(normalized).to_csv(settings.paths.electricity_bills_master, index=False)
    return normalized


def process_invoices(pdf_paths: Iterable[Path] | None = None) -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("invoice_parsing", settings.paths.logs_dir)
    bills = pd.DataFrame(columns=BILL_COLUMNS)
    if settings.paths.electricity_bills_master.exists():
        header = pd.read_csv(settings.paths.electricity_bills_master, nrows=0)
        parse_dates = [column for column in ("timestamp", "invoice_date", "period_start", "period_end") if column in header.columns]
        bills = expand_electricity_bills_storage(
            pd.read_csv(settings.paths.electricity_bills_master, parse_dates=parse_dates)
        )
    new_rows = []
    for pdf_path in pdf_paths or []:
        parsed = process_invoice_pdf_bytes(pdf_path.read_bytes(), pdf_path.name)
        if not parsed.empty:
            new_rows.append(parsed)
    if new_rows:
        bills = pd.concat([bills, *new_rows], ignore_index=True)
    bills = _write_bills_master(bills)
    logger.info("Processed electricity bills rows=%s", len(bills))
    return bills


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description="Import electricity invoice PDFs")
    parser.add_argument("pdf", type=Path, nargs="+")
    process_invoices(parser.parse_args().pdf)
