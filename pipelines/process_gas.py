from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import pdfplumber

from config.settings import load_settings
from pipelines.sync_levenda_data import GAS_MEASURES, legacy_raw_to_master, sync_energy_dataset_range
from utils.data_validation import MASTER_COLUMNS, build_validation_report
from utils.file_utils import append_and_deduplicate, get_logger, normalize_metering_timestamps, write_master_csv


DEDUP_COLUMNS = ["timestamp", "source"]
GAS_BILL_DEDUP_COLUMNS = ["invoice_no", "source"]
GAS_ADVANCE_DEDUP_COLUMNS = ["month", "invoice_no", "advance_kind", "source"]
REFRESH_OVERLAP_DAYS = 2
GAS_OBIS_CANDIDATES = [
    "7-1:99.23.15",
    "7-1:99.23.17",
    "7-20:99.33.17",
]
SUMMARY_PAGE_HINTS = ("décompte annuel", "date facture", "date d'échéance", "somme à payer", "somme à recevoir")
DETAIL_PAGE_HINTS = ("total de votre consommation", "coût de l'énergie", "coût d'utilisation réseau", "avances facturées")
ENOVOS_MONTHLY_GAS_HINTS = ("facture de gaz", "acompte mensuel", "acompte pour la fourniture de gaz")
LINE_ITEM_ALIASES = {
    "frais_cloture": ["frais clôture de compte", "frais cloture de compte"],
    "cout_energie_consommation": ["coût de l'énergie", "prix du gaz", "coût de l’énergie"],
    "prime_puissance": ["prime de puissance"],
    "reseau_redevance_fixe": ["redevance fixe réseau", "redevance fixe", "coût d'utilisation réseau redevance fixe"],
    "reseau_composante_volume": ["composante volume", "coût d'utilisation réseau composante volume"],
    "reduction_domiciliation": ["réduction domiciliation"],
    "reduction_courrier_electronique": ["réduction courrier électronique"],
    "reduction_mysudenergie": ["réduction mysudenergie"],
    "taxe_gaz_naturel": ["taxe gaz naturel"],
    "taxe_co2": ["taxe co2"],
    "gouv_reseau_capacite": ["prise en charge réseau capacité", "prise en charge frais réseau par gouvernement capacité"],
    "gouv_reseau_volume": ["prise en charge réseau volume", "prise en charge frais réseau par gouvernement volume"],
    "gouv_reseau_redevance_fixe": ["prise en charge réseau redevance fixe", "prise en charge frais réseau par gouvernement redevance fixe"],
    "gouv_contribution_prix_gaz": ["contribution au prix du gaz par gouvernement", "gouvernement contribution prix gaz"],
}
IDENTIFIER_CONTEXT = ("n°", "numéro", "pod", "compteur", "client", "habitation", "contrat", "sag", "lu0000")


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


def _sync_gas_with_obis_fallback(settings, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    configured_codes = [
        code.strip()
        for code in str(getattr(settings, "gas_obis_codes", "") or "").split(",")
        if code.strip()
    ]
    if configured_codes:
        definitions = [definition for definition in GAS_MEASURES if definition.obis_code in configured_codes]
    else:
        definitions = GAS_MEASURES
    return sync_energy_dataset_range(settings, "gas", start=start, end=end, definitions=definitions)

GAS_BILL_COLUMNS = [
    "timestamp",
    "month",
    "invoice_kind",
    "invoice_no",
    "invoice_date",
    "due_date",
    "period_start",
    "period_end",
    "contract_no",
    "client_account",
    "customer_no",
    "tariff_name",
    "contract_start",
    "pod",
    "meter_no",
    "installation_power_kw",
    "metering_category",
    "correction_factor",
    "gaz_htva",
    "gaz_tva",
    "gaz_ttc",
    "avances_facturees_htva",
    "avances_facturees_tva",
    "avances_facturees_ttc",
    "balance_type",
    "balance_ttc",
    "next_advance_period_label",
    "advance_tariff_eur_per_m3_htva",
    "monthly_advance_htva",
    "monthly_advance_tva",
    "monthly_advance_ttc",
    "index_start",
    "index_end",
    "total_consumption_m3",
    "index_segment_1_start",
    "index_segment_1_end",
    "consumption_segment_1_m3",
    "index_segment_2_start",
    "index_segment_2_end",
    "consumption_segment_2_m3",
    "frais_cloture_htva",
    "cout_energie_consommation_htva",
    "prime_puissance_htva",
    "reseau_redevance_fixe_htva",
    "reseau_composante_volume_htva",
    "reduction_domiciliation_htva",
    "reduction_courrier_electronique_htva",
    "reduction_mysudenergie_htva",
    "taxe_gaz_naturel_htva",
    "taxe_co2_htva",
    "gouv_reseau_capacite_htva",
    "gouv_reseau_volume_htva",
    "gouv_reseau_redevance_fixe_htva",
    "gouv_contribution_prix_gaz_htva",
    "source",
]

GAS_ADVANCE_COLUMNS = [
    "month",
    "invoice_no",
    "advance_period_label",
    "advance_kind",
    "num_instalments",
    "amount_per_instalment_ttc",
    "subtotal_ttc",
    "source",
]

GAS_BILL_COMPACT_COLUMNS = [
    "timestamp",
    "month",
    "invoice_kind",
    "invoice_no",
    "invoice_date",
    "due_date",
    "period_start",
    "period_end",
    "balance_type",
    "balance_ttc",
    "total_consumption_m3",
    "monthly_advance_ttc",
    "source",
    "account_json",
    "totals_json",
    "meter_json",
    "line_items_json",
]


@dataclass(frozen=True)
class ClassifiedGasPage:
    page_number: int
    role: str
    text: str


def _parse_french_number(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip().replace("\u202f", "").replace("\xa0", "").replace(" ", "")
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").replace(",", ".")
    if text.startswith("-"):
        negative = True
        text = text[1:]
    if not re.fullmatch(r"\d+(?:\.\d+)?", text):
        return None
    parsed = float(text)
    return -parsed if negative else parsed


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


def _json_group(row: pd.Series, columns: list[str]) -> str:
    payload = {
        column: _storage_value(row.get(column))
        for column in columns
        if not _is_blank_storage_value(row.get(column))
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compact_gas_bills_storage(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return pd.DataFrame(columns=GAS_BILL_COMPACT_COLUMNS)
    account_columns = [
        "contract_no",
        "client_account",
        "customer_no",
        "tariff_name",
        "contract_start",
        "pod",
        "meter_no",
        "installation_power_kw",
        "metering_category",
        "correction_factor",
    ]
    totals_columns = [
        "gaz_htva",
        "gaz_tva",
        "gaz_ttc",
        "avances_facturees_htva",
        "avances_facturees_tva",
        "avances_facturees_ttc",
        "next_advance_period_label",
        "advance_tariff_eur_per_m3_htva",
        "monthly_advance_htva",
        "monthly_advance_tva",
    ]
    meter_columns = [
        "index_start",
        "index_end",
        "index_segment_1_start",
        "index_segment_1_end",
        "consumption_segment_1_m3",
        "index_segment_2_start",
        "index_segment_2_end",
        "consumption_segment_2_m3",
    ]
    line_item_columns = [
        column
        for column in GAS_BILL_COLUMNS
        if column.endswith("_htva")
        and column not in {"gaz_htva", "avances_facturees_htva", "monthly_advance_htva", "advance_tariff_eur_per_m3_htva"}
    ]
    rows: list[dict[str, object]] = []
    for _, row in dataframe.iterrows():
        base = {
            column: row.get(column, pd.NA)
            for column in GAS_BILL_COMPACT_COLUMNS
            if not column.endswith("_json")
        }
        base["account_json"] = _json_group(row, account_columns)
        base["totals_json"] = _json_group(row, totals_columns)
        base["meter_json"] = _json_group(row, meter_columns)
        base["line_items_json"] = _json_group(row, line_item_columns)
        rows.append(base)
    return pd.DataFrame(rows, columns=GAS_BILL_COMPACT_COLUMNS)


def expand_gas_bills_storage(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty or "account_json" not in dataframe.columns:
        return dataframe.copy()
    rows: list[dict[str, object]] = []
    json_columns = ["account_json", "totals_json", "meter_json", "line_items_json"]
    for _, row in dataframe.iterrows():
        expanded = {column: row.get(column, pd.NA) for column in dataframe.columns if column not in json_columns}
        for column in json_columns:
            raw_payload = row.get(column, "{}")
            if _is_blank_storage_value(raw_payload):
                continue
            try:
                expanded.update(json.loads(str(raw_payload)))
            except json.JSONDecodeError:
                pass
        rows.append(expanded)
    expanded_frame = pd.DataFrame(rows)
    for column in GAS_BILL_COLUMNS:
        if column not in expanded_frame.columns:
            expanded_frame[column] = pd.NA
    return expanded_frame[GAS_BILL_COLUMNS]


def infer_gas_invoice_kind(row: pd.Series) -> str:
    explicit = row.get("invoice_kind", pd.NA)
    if not _is_blank_storage_value(explicit):
        return str(explicit)
    source = str(row.get("source", "") or "")
    if source == "enovos_gas_monthly_advance_pdf":
        return "monthly_advance"
    if pd.notna(row.get("total_consumption_m3", pd.NA)) or pd.notna(row.get("avances_facturees_ttc", pd.NA)):
        return "annual_settlement"
    return "gas_invoice"


def _normalize_text(text: str) -> str:
    return text.replace("\u202f", " ").replace("\xa0", " ")


def _extract_date(label: str, text: str) -> pd.Timestamp | None:
    pattern = re.compile(rf"{label}\s*:?\s*(\d{{2}}[./]\d{{2}}[./]\d{{4}})", re.IGNORECASE)
    match = pattern.search(text)
    if not match:
        return None
    value = pd.to_datetime(match.group(1).replace("/", "."), format="%d.%m.%Y", errors="coerce")
    return None if pd.isna(value) else value


def _parse_french_text_date(value: str | None) -> pd.Timestamp | None:
    if not value:
        return None
    month_names = {
        "janvier": 1,
        "fevrier": 2,
        "février": 2,
        "mars": 3,
        "avril": 4,
        "mai": 5,
        "juin": 6,
        "juillet": 7,
        "aout": 8,
        "août": 8,
        "septembre": 9,
        "octobre": 10,
        "novembre": 11,
        "decembre": 12,
        "décembre": 12,
    }
    match = re.search(r"(\d{1,2})\s+([A-Za-zÀ-ÿ]+)\s+(\d{4})", value, flags=re.IGNORECASE)
    if not match:
        return None
    month = month_names.get(match.group(2).strip().lower())
    if month is None:
        return None
    return pd.Timestamp(year=int(match.group(3)), month=month, day=int(match.group(1)))


def _extract_period(text: str) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    match = re.search(
        r"P[ée]riode\s*:?\s*(?:du\s+)?(\d{2}[./]\d{2}[./]\d{4})\s*(?:-|au)\s*(\d{2}[./]\d{2}[./]\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None, None
    start = pd.to_datetime(match.group(1).replace("/", "."), format="%d.%m.%Y", errors="coerce")
    end = pd.to_datetime(match.group(2).replace("/", "."), format="%d.%m.%Y", errors="coerce")
    return (None if pd.isna(start) else start, None if pd.isna(end) else end)


def _extract_labeled_amount(label: str, text: str) -> float | None:
    pattern = re.compile(rf"{label}\s*:?\s*(-?\(?\d+(?:[.,]\d+)?\)?)", re.IGNORECASE)
    match = pattern.search(text)
    return _parse_french_number(match.group(1)) if match else None


def _extract_spaced_identifier(label: str, text: str) -> str | object:
    match = re.search(rf"{label}\s*:?\s*([0-9][0-9 ]+)", text, flags=re.IGNORECASE)
    return re.sub(r"\D", "", match.group(1)) if match else pd.NA


def _extract_text_value(label: str, text: str) -> str | object:
    match = re.search(rf"{label}\s*:?\s*(.+)$", text, flags=re.IGNORECASE | re.MULTILINE)
    if not match:
        return pd.NA
    value = match.group(1).strip()
    value = re.split(r"\s{2,}(?=[A-ZÀ-Ý])|Avances factur[ée]es", value, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    return value or pd.NA


def _extract_triplet(label: str, text: str) -> tuple[float | None, float | None, float | None]:
    number = r"-?\(?\d(?:[\d ]*\d)?(?:[.,]\d+)?\)?"
    pattern = re.compile(
        rf"{label}\s+(?:HTVA\s*)?({number})\s*€?\s+(?:TVA\s*)?({number})\s*€?\s+(?:TTC\s*)?({number})\s*€?",
        re.IGNORECASE,
    )
    match = pattern.search(text)
    if not match:
        return None, None, None
    return tuple(_parse_french_number(match.group(index)) for index in (1, 2, 3))


def _extract_enovos_reference_numbers(text: str) -> dict[str, object]:
    match = re.search(r"N[°o]\s*facture\s*:?\s*N[°o]\s*client\s*:?\s*Compte\s+client\s*:?\s*\n?\s*([0-9 ]+)", text, flags=re.IGNORECASE)
    if not match:
        return {"invoice_no": None, "customer_no": pd.NA, "client_account": pd.NA}
    groups = re.findall(r"\d+", match.group(1))
    if len(groups) >= 10:
        return {
            "invoice_no": "".join(groups[:4]),
            "customer_no": "".join(groups[4:7]),
            "client_account": "".join(groups[7:10]),
        }
    return {
        "invoice_no": re.sub(r"\D", "", match.group(1)),
        "customer_no": pd.NA,
        "client_account": pd.NA,
    }


def _extract_enovos_gas_month(text: str) -> pd.Timestamp | None:
    match = re.search(r"mois\s+de\s+facturation\s+([A-Za-zÀ-ÿ]+)\s+(\d{4})", text, flags=re.IGNORECASE)
    if not match:
        return None
    month_names = {
        "janvier": 1,
        "fevrier": 2,
        "février": 2,
        "mars": 3,
        "avril": 4,
        "mai": 5,
        "juin": 6,
        "juillet": 7,
        "aout": 8,
        "août": 8,
        "septembre": 9,
        "octobre": 10,
        "novembre": 11,
        "decembre": 12,
        "décembre": 12,
    }
    month = month_names.get(match.group(1).strip().lower())
    if month is None:
        return None
    return pd.Timestamp(year=int(match.group(2)), month=month, day=1)


def is_enovos_monthly_gas_invoice(text: str) -> bool:
    lowered = text.lower()
    return all(hint in lowered for hint in ENOVOS_MONTHLY_GAS_HINTS)


def extract_enovos_monthly_gas_invoice(text: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    refs = _extract_enovos_reference_numbers(text)
    month_start = _extract_enovos_gas_month(text)
    month_end = month_start + pd.offsets.MonthEnd(0) if month_start is not None else pd.NaT
    amount_match = re.search(
        r"Acompte\s+pour\s+la\s+fourniture\s+de\s+gaz\s+(-?\d+(?:[.,]\d+)?)\s+(\d+(?:[.,]\d+)?)\s+(-?\d+(?:[.,]\d+)?)\s+(-?\d+(?:[.,]\d+)?)",
        text,
        flags=re.IGNORECASE,
    )
    total_match = re.search(r"Total\s+à\s+payer\s+(-?\d+(?:[.,]\d+)?)", text, flags=re.IGNORECASE)
    estimated_match = re.search(r"consommation\s+estim[ée]e\s+de\s+(\d+(?:[.,]\d+)?)\s*M[3³].*?p[ée]riode\s+de\s+(\d+)\s+jours", text, flags=re.IGNORECASE | re.DOTALL)
    gaz_htva = _parse_french_number(amount_match.group(1)) if amount_match else None
    gaz_tva = _parse_french_number(amount_match.group(3)) if amount_match else None
    gaz_ttc = _parse_french_number(amount_match.group(4)) if amount_match else _parse_french_number(total_match.group(1)) if total_match else None
    estimated_consumption = _parse_french_number(estimated_match.group(1)) if estimated_match else None
    estimated_days = int(estimated_match.group(2)) if estimated_match else None
    invoice_date = _extract_date("Luxembourg, le", text) or _parse_french_text_date(re.search(r"Luxembourg,\s+le\s+(.+)", text, flags=re.IGNORECASE).group(1) if re.search(r"Luxembourg,\s+le\s+(.+)", text, flags=re.IGNORECASE) else None)
    due_date = _extract_date("Date d['’]échéance", text)
    row = {
        "timestamp": month_end.normalize() if isinstance(month_end, pd.Timestamp) and pd.notna(month_end) else pd.NaT,
        "month": month_start.strftime("%Y-%m") if isinstance(month_start, pd.Timestamp) else pd.NA,
        "invoice_kind": "monthly_advance",
        "invoice_no": refs["invoice_no"],
        "invoice_date": invoice_date,
        "due_date": due_date,
        "period_start": month_start,
        "period_end": month_end.normalize() if isinstance(month_end, pd.Timestamp) and pd.notna(month_end) else pd.NaT,
        "client_account": refs["client_account"],
        "customer_no": refs["customer_no"],
        "tariff_name": _extract_text_value(r"Tarif", text),
        "meter_no": _extract_text_value(r"N[°o]\s*compteur", text),
        "gaz_htva": gaz_htva,
        "gaz_tva": gaz_tva,
        "gaz_ttc": gaz_ttc,
        "balance_type": "Total à payer",
        "balance_ttc": gaz_ttc,
        "monthly_advance_htva": gaz_htva,
        "monthly_advance_tva": gaz_tva,
        "monthly_advance_ttc": gaz_ttc,
        "cout_energie_consommation_htva": gaz_htva,
        "source": "enovos_gas_monthly_advance_pdf",
    }
    if estimated_consumption is not None:
        row["next_advance_period_label"] = f"estimated {estimated_consumption:g} m3 / {estimated_days} days" if estimated_days else f"estimated {estimated_consumption:g} m3"
    for column in GAS_BILL_COLUMNS:
        row.setdefault(column, pd.NA)
    bills = pd.DataFrame([row], columns=GAS_BILL_COLUMNS)
    advances = pd.DataFrame(
        [
            {
                "month": row["month"],
                "invoice_no": refs["invoice_no"],
                "advance_period_label": row["month"],
                "advance_kind": "monthly_invoice",
                "num_instalments": 1,
                "amount_per_instalment_ttc": gaz_ttc,
                "subtotal_ttc": gaz_ttc,
                "source": "enovos_gas_monthly_advance_pdf",
            }
        ],
        columns=GAS_ADVANCE_COLUMNS,
    )
    validate_gas_bills_dataframe(bills, advances)
    return bills, advances


def _extract_pdf_text_pages(file_bytes: bytes) -> list[str]:
    with pdfplumber.open(BytesIO(file_bytes)) as pdf:
        return [_normalize_text(page.extract_text() or "") for page in pdf.pages]


def classify_invoice_pages(page_texts: list[str]) -> list[ClassifiedGasPage]:
    classified: list[ClassifiedGasPage] = []
    for page_number, text in enumerate(page_texts, start=1):
        lowered = text.lower()
        if any(hint in lowered for hint in SUMMARY_PAGE_HINTS):
            role = "summary"
        elif any(hint in lowered for hint in DETAIL_PAGE_HINTS):
            role = "detail"
        else:
            role = "informational"
        classified.append(ClassifiedGasPage(page_number=page_number, role=role, text=text))
    return classified


def _reject_identifier_like_number(candidate: str | None, context: str = "") -> bool:
    if candidate is None:
        return True
    compact = re.sub(r"[^0-9]", "", candidate)
    lowered = context.lower()
    return len(compact) >= 8 and any(token in lowered for token in IDENTIFIER_CONTEXT)


def extract_invoice_header(text: str) -> dict[str, object]:
    invoice_match = re.search(r"(?:Num[ée]ro|N[°o])\s*facture\s*:?\s*([0-9][0-9 ]{5,})", text, flags=re.IGNORECASE)
    period_start, period_end = _extract_period(text)
    gaz_htva, gaz_tva, gaz_ttc = _extract_triplet("Gaz", text)
    avances_htva, avances_tva, avances_ttc = _extract_triplet("Avances factur[ée]es", text)
    balance_match = re.search(r"(Somme à payer|Somme à recevoir)\s*:?\s*(-?\(?[\d ]+(?:[.,]\d+)?\)?)\s*€?", text, flags=re.IGNORECASE)
    next_advance_match = re.search(
        r"Prochaine avance\s*:?\s*([0-9.\-]+)\s+([0-9]+(?:[.,][0-9]+)?)\s+EUR/m[3³]\s+HTVA\s+([0-9]+(?:[.,][0-9]+)?)\s+([0-9]+(?:[.,][0-9]+)?)\s+([0-9]+(?:[.,][0-9]+)?)",
        text,
        flags=re.IGNORECASE,
    )
    return {
        "invoice_no": re.sub(r"\D", "", invoice_match.group(1)) if invoice_match else None,
        "invoice_date": _extract_date("Date facture", text),
        "due_date": _extract_date("Date d['’]échéance", text) or _extract_date("Date échéance", text),
        "period_start": period_start,
        "period_end": period_end,
        "gaz_htva": gaz_htva,
        "gaz_tva": gaz_tva,
        "gaz_ttc": gaz_ttc,
        "avances_facturees_htva": avances_htva,
        "avances_facturees_tva": avances_tva,
        "avances_facturees_ttc": avances_ttc,
        "balance_type": balance_match.group(1) if balance_match else pd.NA,
        "balance_ttc": _parse_french_number(balance_match.group(2)) if balance_match else pd.NA,
        "next_advance_period_label": next_advance_match.group(1) if next_advance_match else pd.NA,
        "advance_tariff_eur_per_m3_htva": _parse_french_number(next_advance_match.group(2)) if next_advance_match else pd.NA,
        "monthly_advance_htva": _parse_french_number(next_advance_match.group(3)) if next_advance_match else pd.NA,
        "monthly_advance_tva": _parse_french_number(next_advance_match.group(4)) if next_advance_match else pd.NA,
        "monthly_advance_ttc": _parse_french_number(next_advance_match.group(5)) if next_advance_match else pd.NA,
        "contract_no": _extract_spaced_identifier(r"N[°o]\s*contrat", text),
        "client_account": _extract_spaced_identifier(r"Compte\s+Client", text),
        "customer_no": _extract_spaced_identifier(r"N[°o]\s*Client", text),
        "tariff_name": _extract_text_value(r"Tarif", text),
        "contract_start": _extract_date("Début du contrat", text),
        "pod": _extract_text_value(r"POD", text),
        "meter_no": _extract_text_value(r"N[°o]\s*compteur", text),
        "installation_power_kw": _extract_labeled_amount(r"Puissance installation", text),
        "metering_category": _extract_text_value(r"Catégorie comptage", text),
        "correction_factor": _extract_labeled_amount(r"Facteur de correction", text),
    }


def extract_consumption_block(text: str) -> dict[str, object]:
    number = r"\d(?:[\d ]*\d)?(?:[.,]\d+)?"
    dated_segment_pattern = re.compile(
        rf"^\s*\d{{2}}[./]\d{{2}}[./]\d{{2,4}}\s+\d{{2}}[./]\d{{2}}[./]\d{{2,4}}\s+({number})\s+({number})\s+({number})\s*m[3³]\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    legacy_segment_pattern = re.compile(
        rf"^\s*({number})\s+({number})\s+({number})\s*m[3³]\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    matches = list(dated_segment_pattern.finditer(text))
    if not matches:
        matches = list(legacy_segment_pattern.finditer(text))
    segments: list[dict[str, float]] = []
    for match in matches:
        context = text[max(0, match.start() - 30): match.end() + 30]
        if _reject_identifier_like_number(match.group(1), context) or _reject_identifier_like_number(match.group(2), context):
            continue
        start = _parse_french_number(match.group(1))
        end = _parse_french_number(match.group(2))
        consumption = _parse_french_number(match.group(3))
        if None in (start, end, consumption):
            continue
        segments.append({"index_start": start, "index_end": end, "consumption_m3": consumption})
    total_match = re.search(rf"Total de votre consommation\s*:?\s*({number})\s*m[3³]", text, flags=re.IGNORECASE)
    total_consumption = _parse_french_number(total_match.group(1)) if total_match else None
    if total_consumption is None and segments:
        total_consumption = round(sum(segment["consumption_m3"] for segment in segments), 3)
    first = segments[0] if segments else {"index_start": pd.NA, "index_end": pd.NA, "consumption_m3": pd.NA}
    second = segments[1] if len(segments) > 1 else {"index_start": pd.NA, "index_end": pd.NA, "consumption_m3": pd.NA}
    return {
        "index_start": first["index_start"],
        "index_end": second["index_end"] if len(segments) > 1 else first["index_end"],
        "total_consumption_m3": total_consumption if total_consumption is not None else pd.NA,
        "index_segment_1_start": first["index_start"],
        "index_segment_1_end": first["index_end"],
        "consumption_segment_1_m3": first["consumption_m3"],
        "index_segment_2_start": second["index_start"],
        "index_segment_2_end": second["index_end"],
        "consumption_segment_2_m3": second["consumption_m3"],
    }


def extract_billing_table(text: str) -> dict[str, object]:
    extracted: dict[str, object] = {f"{key}_htva": pd.NA for key in LINE_ITEM_ALIASES}
    line_mappings = [
        ("frais_cloture", ("frais clôture de compte", "frais cloture de compte")),
        ("taxe_gaz_naturel", ("taxe sur la consommation de gaz naturel", "taxe gaz naturel", "accises catégorie")),
        ("cout_energie_consommation", ("consommation ",)),
        ("prime_puissance", ("prime puissance", "prime de puissance")),
        ("reseau_redevance_fixe", ("redevance mensuelle fixe", "redevance fixe réseau")),
        ("reseau_composante_volume", ("composante volume",)),
        ("reduction_domiciliation", ("réduction domiciliation",)),
        ("reduction_courrier_electronique", ("réduction courrier électronique",)),
        ("reduction_mysudenergie", ("réduction mysudenergie",)),
        ("taxe_co2", ("taxe co2",)),
        ("gouv_reseau_capacite", ("prise en charge réseau capacité",)),
        ("gouv_reseau_volume", ("prise en charge réseau volume",)),
        ("gouv_reseau_redevance_fixe", ("prise en charge réseau redevance fixe",)),
        ("gouv_contribution_prix_gaz", ("contribution au prix du gaz par gouvernement",)),
    ]
    amount_pattern = re.compile(r"(?:^|\s)(-?\d(?:[\d ]*\d)?(?:[.,]\d+)?)\s*€?\s*$")
    totals: dict[str, float] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        lowered = line.lower()
        if "€" not in line and re.search(r"\b(?:m3|m³|nm3|nm³|kwh|mois)\b", lowered):
            continue
        amount_match = amount_pattern.search(line)
        if not amount_match:
            continue
        amount = _parse_french_number(amount_match.group(1))
        if amount is None:
            continue
        for key, aliases in line_mappings:
            if any(alias in lowered for alias in aliases):
                totals[key] = totals.get(key, 0.0) + amount
                break
    for key, value in totals.items():
        extracted[f"{key}_htva"] = round(value, 2)

    for key, aliases in LINE_ITEM_ALIASES.items():
        if pd.notna(extracted[f"{key}_htva"]):
            continue
        value = pd.NA
        for alias in aliases:
            match = re.search(rf"{re.escape(alias)}.*?(-?\(?\d+(?:[.,]\d+)?\)?)\s*$", text, flags=re.IGNORECASE | re.MULTILINE)
            if match:
                parsed = _parse_french_number(match.group(1))
                value = parsed if parsed is not None else pd.NA
                break
            block_match = re.search(rf"{re.escape(alias)}.*?(-?\(?\d+(?:[.,]\d+)?\)?)", text, flags=re.IGNORECASE | re.DOTALL)
            if block_match:
                parsed = _parse_french_number(block_match.group(1))
                if parsed is not None:
                    value = parsed
                    break
        extracted[f"{key}_htva"] = value
    return extracted


def extract_advance_lines(text: str, invoice_no: str | None, source: str) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    legacy_pattern = re.compile(
        r"(\d{2}\.\d{4}\s*-\s*\d{2}\.\d{4})\s*\|\s*(\d+)x\s*\|\s*(-?\d+(?:[.,]\d+)?)\s*TTC\s*\|\s*subtotal\s*(-?\d+(?:[.,]\d+)?)",
        re.IGNORECASE,
    )
    compact_pattern = re.compile(
        r"(?:Avances\s+)?(\d{2}\.\d{4})\s*-\s*(\d{2}\.\d{4})\s+(\d+)x\s*(-?\d+(?:[.,]\d+)?)\s+(-?\d+(?:[.,]\d+)?)\s*€?",
        re.IGNORECASE,
    )
    parsed_lines: list[tuple[str, int, float, float]] = []
    for match in legacy_pattern.finditer(text):
        amount = _parse_french_number(match.group(3))
        subtotal = _parse_french_number(match.group(4))
        if amount is not None and subtotal is not None:
            parsed_lines.append((match.group(1), int(match.group(2)), amount, subtotal))
    for match in compact_pattern.finditer(text):
        amount = _parse_french_number(match.group(4))
        subtotal = _parse_french_number(match.group(5))
        if amount is not None and subtotal is not None:
            parsed_lines.append((f"{match.group(1)} - {match.group(2)}", int(match.group(3)), amount, subtotal))

    for label, count, amount, subtotal in parsed_lines:
        start_text, end_text = [item.strip() for item in label.split("-")]
        start_month = _parse_month_label(start_text)
        end_month = _parse_month_label(end_text)
        if start_month is None or end_month is None:
            continue
        months = pd.period_range(
            start=pd.Period(start_month, freq="M"),
            end=pd.Period(end_month, freq="M"),
            freq="M",
        )
        for month in months:
            rows.append(
                {
                    "month": str(month),
                    "invoice_no": invoice_no,
                    "advance_period_label": label,
                    "advance_kind": "historical_billed",
                    "num_instalments": 1 if count else pd.NA,
                    "amount_per_instalment_ttc": amount,
                    "subtotal_ttc": amount,
                    "source": source,
                }
            )
    return pd.DataFrame(rows, columns=GAS_ADVANCE_COLUMNS)


def _parse_month_label(value: str) -> str | None:
    match = re.fullmatch(r"(\d{2})\.(\d{4})", value.strip())
    if not match:
        return None
    return f"{int(match.group(2)):04d}-{int(match.group(1)):02d}"


def consolidate_gas_settlement_to_row(classified_pages: list[ClassifiedGasPage], source_name: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    summary_pages = [page.text for page in classified_pages if page.role == "summary"]
    detail_pages = [page.text for page in classified_pages if page.role == "detail"]
    combined_summary = "\n".join(summary_pages)
    combined_detail = "\n".join(detail_pages)
    source = "gas_annual_settlement_pdf"
    header = extract_invoice_header(combined_summary)
    consumption = extract_consumption_block(combined_detail)
    components = extract_billing_table(combined_detail)
    invoice_no = str(header.get("invoice_no") or "").strip() or None
    row = {
        **header,
        **consumption,
        **components,
        "invoice_kind": "annual_settlement",
        "month": header["period_end"].strftime("%Y-%m") if isinstance(header.get("period_end"), pd.Timestamp) else pd.NA,
        "timestamp": header["period_end"].normalize() if isinstance(header.get("period_end"), pd.Timestamp) else pd.NaT,
        "source": source,
    }
    for column in GAS_BILL_COLUMNS:
        row.setdefault(column, pd.NA)
    frame = pd.DataFrame([row], columns=GAS_BILL_COLUMNS)
    advances = extract_advance_lines(combined_detail, invoice_no, source)
    validate_gas_bills_dataframe(frame, advances)
    return frame, advances


def process_gas_settlement_pdf_bytes(file_bytes: bytes, source_name: str, expected_invoice_kind: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    pages = _extract_pdf_text_pages(file_bytes)
    combined_text = "\n".join(pages)
    if is_enovos_monthly_gas_invoice(combined_text):
        bills, advances = extract_enovos_monthly_gas_invoice(combined_text)
    else:
        bills, advances = consolidate_gas_settlement_to_row(classify_invoice_pages(pages), source_name)
    if expected_invoice_kind and expected_invoice_kind != "auto":
        extracted_kinds = set(bills.get("invoice_kind", pd.Series(dtype="string")).astype("string").dropna().tolist())
        if extracted_kinds and extracted_kinds != {expected_invoice_kind}:
            expected_label = expected_invoice_kind.replace("_", " ")
            found_label = ", ".join(sorted(kind.replace("_", " ") for kind in extracted_kinds))
            raise ValueError(f"Selected gas upload type is {expected_label}, but the PDF was parsed as {found_label}.")
    return bills, advances


def validate_gas_bills_dataframe(bills: pd.DataFrame, advances: pd.DataFrame | None = None) -> None:
    if bills.empty:
        return
    logger = get_logger("gas_invoice_parsing", load_settings().paths.logs_dir)
    duplicate_frame = bills.copy()
    if "invoice_kind" not in duplicate_frame.columns:
        duplicate_frame["invoice_kind"] = [infer_gas_invoice_kind(row) for _, row in duplicate_frame.iterrows()]
    for column in ("invoice_no", "source", "invoice_kind"):
        duplicate_frame[column] = duplicate_frame[column].astype("string")
    duplicates = duplicate_frame.duplicated(subset=["invoice_no", "source", "invoice_kind"]).sum()
    if duplicates:
        raise ValueError("Gas invoices must contain one row per invoice number, source, and invoice kind.")
    for row in bills.itertuples(index=False):
        if pd.notna(row.gaz_htva) and pd.notna(row.gaz_tva) and pd.notna(row.gaz_ttc):
            if abs((row.gaz_htva + row.gaz_tva) - row.gaz_ttc) > 0.05:
                raise ValueError(f"Gas settlement VAT identity failed for invoice {row.invoice_no}.")
        if pd.notna(row.gaz_ttc) and pd.notna(row.avances_facturees_ttc) and pd.notna(row.balance_ttc):
            if abs((row.gaz_ttc + row.avances_facturees_ttc) - row.balance_ttc) > 0.1:
                raise ValueError(f"Gas settlement balance identity failed for invoice {row.invoice_no}.")
        component_columns = [
            "frais_cloture_htva",
            "cout_energie_consommation_htva",
            "prime_puissance_htva",
            "reseau_redevance_fixe_htva",
            "reseau_composante_volume_htva",
            "reduction_domiciliation_htva",
            "reduction_courrier_electronique_htva",
            "reduction_mysudenergie_htva",
            "taxe_gaz_naturel_htva",
            "taxe_co2_htva",
            "gouv_reseau_capacite_htva",
            "gouv_reseau_volume_htva",
            "gouv_reseau_redevance_fixe_htva",
            "gouv_contribution_prix_gaz_htva",
        ]
        component_sum = pd.to_numeric(pd.Series([getattr(row, column) for column in component_columns]), errors="coerce").sum(min_count=1)
        if pd.notna(component_sum) and pd.notna(row.gaz_htva) and abs(component_sum - row.gaz_htva) > 0.25:
            raise ValueError(f"Gas settlement component identity failed for invoice {row.invoice_no}.")
        if pd.notna(row.consumption_segment_1_m3) or pd.notna(row.consumption_segment_2_m3):
            segment_sum = pd.to_numeric(pd.Series([row.consumption_segment_1_m3, row.consumption_segment_2_m3]), errors="coerce").sum(min_count=1)
            if pd.notna(segment_sum) and pd.notna(row.total_consumption_m3) and abs(segment_sum - row.total_consumption_m3) > 0.01:
                raise ValueError(f"Gas settlement consumption identity failed for invoice {row.invoice_no}.")
        if pd.notna(row.advance_tariff_eur_per_m3_htva) and not isinstance(row.advance_tariff_eur_per_m3_htva, str):
            continue
        if pd.isna(row.advance_tariff_eur_per_m3_htva) and str(row.source) != "enovos_gas_monthly_advance_pdf":
            logger.warning("gas advance tariff missing | invoice=%s month=%s", row.invoice_no, row.month)
    if advances is not None and not advances.empty:
        advance_dupes = advances.duplicated(subset=["month", "invoice_no", "advance_kind", "source"]).sum()
        if advance_dupes:
            raise ValueError("Gas monthly advance history must contain one row per month, invoice, and source.")
        historical_advances = advances.loc[advances.get("advance_kind", pd.Series(dtype="string")).astype("string").eq("historical_billed")].copy()
        grouped = historical_advances.groupby("invoice_no", dropna=False)["subtotal_ttc"].sum() if not historical_advances.empty else pd.Series(dtype="float64")
        for row in bills.itertuples(index=False):
            subtotal = grouped.get(row.invoice_no)
            if subtotal is not None and pd.notna(row.avances_facturees_ttc) and abs(abs(subtotal) - abs(row.avances_facturees_ttc)) > 0.25:
                raise ValueError(f"Gas settlement advances subtotal mismatch for invoice {row.invoice_no}.")


def _normalize_gas_bills_dataframe(dataframe: pd.DataFrame) -> pd.DataFrame:
    bills = dataframe.copy()
    for column in ("timestamp", "invoice_date", "due_date", "period_start", "period_end", "contract_start"):
        if column in bills.columns:
            bills[column] = pd.to_datetime(bills[column], errors="coerce")
    for column in GAS_BILL_COLUMNS:
        if column not in bills.columns:
            bills[column] = pd.NA
    bills["invoice_kind"] = [infer_gas_invoice_kind(row) for _, row in bills.iterrows()]
    numeric_columns = [column for column in GAS_BILL_COLUMNS if column.endswith("_htva") or column.endswith("_ttc") or column.endswith("_tva") or column.endswith("_m3") or column.endswith("_kw")]
    numeric_columns += ["index_start", "index_end", "advance_tariff_eur_per_m3_htva"]
    for column in numeric_columns:
        if column in bills.columns:
            bills[column] = pd.to_numeric(bills[column], errors="coerce")
    if "month" in bills.columns:
        bills["month"] = bills["month"].astype("string")
    bills["source"] = bills["source"].astype("string").fillna("gas_annual_settlement_pdf")
    bills["invoice_no"] = bills["invoice_no"].astype("string")
    bills["invoice_kind"] = bills["invoice_kind"].astype("string").fillna("gas_invoice")
    bills = bills.dropna(subset=["invoice_no"]).drop_duplicates(subset=["invoice_no", "source", "invoice_kind"], keep="last")
    return bills.sort_values("period_end", na_position="last").reset_index(drop=True)[GAS_BILL_COLUMNS]


def _normalize_gas_advances_dataframe(dataframe: pd.DataFrame) -> pd.DataFrame:
    advances = dataframe.copy()
    for column in GAS_ADVANCE_COLUMNS:
        if column not in advances.columns:
            advances[column] = pd.NA
    advances["advance_kind"] = advances["advance_kind"].astype("string").fillna("scheduled_monthly_advance")
    for column in ("num_instalments", "amount_per_instalment_ttc", "subtotal_ttc"):
        advances[column] = pd.to_numeric(advances[column], errors="coerce")
    advances["month"] = advances["month"].astype("string")
    advances["invoice_no"] = advances["invoice_no"].astype("string")
    advances["source"] = advances["source"].astype("string").fillna("gas_annual_settlement_pdf")
    advances = advances.dropna(subset=["month", "invoice_no"]).drop_duplicates(subset=["month", "invoice_no", "advance_kind", "source"], keep="last")
    return advances.sort_values("month").reset_index(drop=True)[GAS_ADVANCE_COLUMNS]


def _write_gas_bills_master(dataframe: pd.DataFrame) -> pd.DataFrame:
    settings = load_settings()
    normalized = _normalize_gas_bills_dataframe(expand_gas_bills_storage(dataframe))
    validate_gas_bills_dataframe(normalized)
    write_master_csv(settings.paths.gas_bills_master, compact_gas_bills_storage(normalized))
    return normalized


def _write_gas_advances_master(dataframe: pd.DataFrame, bills: pd.DataFrame | None = None) -> pd.DataFrame:
    settings = load_settings()
    normalized = _normalize_gas_advances_dataframe(dataframe)
    validate_gas_bills_dataframe(bills if bills is not None else pd.DataFrame(), normalized)
    write_master_csv(settings.paths.gas_advances_master, normalized)
    return normalized


def append_uploaded_gas_settlement(file_name: str, file_bytes: bytes, expected_invoice_kind: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    settings = load_settings()
    logger = get_logger("gas_invoice_parsing", settings.paths.logs_dir)
    bills, advances = process_gas_settlement_pdf_bytes(file_bytes, file_name, expected_invoice_kind=expected_invoice_kind)
    if bills.empty:
        return bills, advances
    if settings.paths.gas_bills_master.exists():
        header = pd.read_csv(settings.paths.gas_bills_master, nrows=0)
        parse_dates = [column for column in ("timestamp", "invoice_date", "due_date", "period_start", "period_end", "contract_start") if column in header.columns]
        existing_bills = expand_gas_bills_storage(pd.read_csv(settings.paths.gas_bills_master, parse_dates=parse_dates))
    else:
        existing_bills = pd.DataFrame(columns=GAS_BILL_COLUMNS)
    repaired_bills = pd.concat([existing_bills, bills], ignore_index=True)
    if not advances.empty:
        append_and_deduplicate(settings.paths.gas_advances_master, advances, GAS_ADVANCE_DEDUP_COLUMNS)
    repaired_advances = pd.read_csv(settings.paths.gas_advances_master) if settings.paths.gas_advances_master.exists() else pd.DataFrame(columns=GAS_ADVANCE_COLUMNS)
    repaired_bills = _normalize_gas_bills_dataframe(repaired_bills)
    repaired_advances = _normalize_gas_advances_dataframe(repaired_advances)
    validate_gas_bills_dataframe(repaired_bills, repaired_advances)
    write_master_csv(settings.paths.gas_bills_master, compact_gas_bills_storage(repaired_bills))
    write_master_csv(settings.paths.gas_advances_master, repaired_advances)
    logger.info("Parsed uploaded gas settlement pdf=%s rows=%s advances=%s", file_name, len(bills), len(advances))
    return bills, advances


def process_gas() -> pd.DataFrame:
    settings = load_settings()
    logger = get_logger("data_ingestion", settings.paths.logs_dir)
    sync_start = _incremental_start(settings, settings.paths.gas_master)
    live = _sync_gas_with_obis_fallback(
        settings,
        start=sync_start,
        end=pd.Timestamp.now(tz="UTC").floor("15min").tz_convert(settings.timezone),
    )
    if live.empty:
        raw_path = settings.paths.root / "data" / "raw" / "leneda_raw.parquet"
        live = legacy_raw_to_master(raw_path, "gas")
        if live.empty:
            existing = _read_existing_master(settings.paths.gas_master)
            if not existing.empty:
                logger.info("Gas live sync returned no rows; keeping existing master rows=%s", len(existing))
                return existing
            missing = settings.missing_leneda_fields("gas")
            if missing:
                raise ValueError(
                    "Gas live sync is not configured. Missing "
                    + ", ".join(missing)
                    + f". No fallback raw file was found at {raw_path}."
                )
            raise ValueError(f"Gas live sync returned no rows and no fallback raw file was found at {raw_path}.")
    live = normalize_metering_timestamps(live, settings.timezone)
    required_columns = MASTER_COLUMNS["gas"]
    for column in required_columns:
        if column not in live.columns:
            live[column] = pd.NA
    live = live[required_columns].copy()
    validation = build_validation_report(live, "gas")
    if validation.missing_columns:
        raise ValueError(f"Gas schema validation failed: {validation.missing_columns}")
    combined = append_and_deduplicate(settings.paths.gas_master, live, DEDUP_COLUMNS, preserve_nonmissing=True)
    combined = combined[required_columns].copy()
    write_master_csv(settings.paths.gas_master, combined)
    logger.info("Processed gas master rows=%s duplicates=%s", len(combined), validation.duplicate_rows)
    return combined


if __name__ == "__main__":
    process_gas()
