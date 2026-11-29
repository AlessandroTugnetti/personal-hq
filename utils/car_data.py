from __future__ import annotations

from dataclasses import dataclass
import json
from math import ceil
import re
from pathlib import Path
from time import perf_counter

import pandas as pd

from config.settings import load_settings
from utils.file_utils import get_logger, write_master_csv



def load_current_tyres(path: Path | None = None) -> dict:
    """Read the optional local fitment record without changing the car ledger."""
    path = path if path is not None else load_settings().paths.c3_dir / "current_tyres.json"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def load_recorded_parts() -> list[dict]:
    """Read the optional inventory stored alongside the private vehicle ledger."""
    path = load_settings().paths.c3_dir / "current_parts.json"
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as source:
        records = json.load(source)
    return records if isinstance(records, list) else []


@dataclass(frozen=True)
class CarDataBundle:
    vehicle: pd.DataFrame
    event_types: pd.DataFrame
    service_items: pd.DataFrame
    vendors: pd.DataFrame
    compliance: pd.DataFrame
    fueling: pd.DataFrame
    maintenance: pd.DataFrame
    maintenance_items: pd.DataFrame
    odometer: pd.DataFrame
    plan: pd.DataFrame
    plan_items: pd.DataFrame


_CAR_MASTER_CACHE: tuple[tuple[int, int, str], pd.DataFrame] | None = None
_CAR_BUNDLE_CACHE: tuple[tuple[int, int, str], CarDataBundle] | None = None

C3_COMPACT_COLUMNS = [
    "record_type",
    "record_id",
    "parent_record_id",
    "event_date",
    "source",
    "source_table",
    "summary",
    "payload_json",
]


def invalidate_car_cache() -> None:
    global _CAR_MASTER_CACHE, _CAR_BUNDLE_CACHE
    _CAR_MASTER_CACHE = None
    _CAR_BUNDLE_CACHE = None


def _file_signature() -> tuple[int, int]:
    path = load_settings().paths.c3_master
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def _slice_record(master: pd.DataFrame, record_type: str) -> pd.DataFrame:
    if master.empty or "record_type" not in master.columns:
        return pd.DataFrame()
    return master.loc[master["record_type"].astype("string").eq(record_type)].copy()


def _is_blank_value(value: object) -> bool:
    if value is None or value is pd.NA:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(value, str) and value == ""


def _json_ready_value(value: object) -> object:
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        return value.isoformat()
    return value


def _record_summary(row: pd.Series) -> str:
    record_type = str(row.get("record_type", "") or "")
    if record_type == "fueling":
        station = row.get("StationBrand", "")
        liters = row.get("Liters", "")
        cost = row.get("TotalCost", "")
        return f"{station} | {liters} L | EUR {cost}".strip(" |")
    if record_type == "maintenance":
        subtype = row.get("SubType", "")
        vendor = row.get("VendorName", "")
        cost = row.get("TotalCost", "")
        return f"{subtype} | {vendor} | EUR {cost}".strip(" |")
    if record_type == "vehicle":
        return " ".join(str(row.get(column, "")) for column in ("Make", "Model", "Variant") if not _is_blank_value(row.get(column, ""))).strip()
    if record_type == "plan":
        return " | ".join(str(row.get(column, "")) for column in ("SubType", "Priority", "TriggerType") if not _is_blank_value(row.get(column, ""))).strip()
    if record_type == "compliance":
        return " | ".join(str(row.get(column, "")) for column in ("ComplianceType", "Status") if not _is_blank_value(row.get(column, ""))).strip()
    if record_type == "vendor":
        return str(row.get("VendorName", "") or "")
    if record_type == "event_type":
        return " | ".join(str(row.get(column, "")) for column in ("EventType", "SubType") if not _is_blank_value(row.get(column, ""))).strip()
    if record_type == "service_item":
        return str(row.get("ItemName", "") or "")
    if record_type == "currency":
        return str(row.get("CurrencyCode", "") or "")
    notes = row.get("Notes", "")
    return "" if _is_blank_value(notes) else str(notes)


def compact_c3_master(master: pd.DataFrame) -> pd.DataFrame:
    if master.empty:
        return pd.DataFrame(columns=C3_COMPACT_COLUMNS)
    compact_rows: list[dict[str, object]] = []
    core_set = set(C3_COMPACT_COLUMNS) - {"summary", "payload_json"}
    for _, row in master.iterrows():
        payload = {
            column: _json_ready_value(value)
            for column, value in row.items()
            if column not in core_set and column not in {"summary", "payload_json"} and not _is_blank_value(value)
        }
        compact_rows.append(
            {
                "record_type": row.get("record_type", pd.NA),
                "record_id": row.get("record_id", pd.NA),
                "parent_record_id": row.get("parent_record_id", pd.NA),
                "event_date": row.get("event_date", pd.NaT),
                "source": row.get("source", pd.NA),
                "source_table": row.get("source_table", pd.NA),
                "summary": _record_summary(row),
                "payload_json": json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            }
        )
    return pd.DataFrame(compact_rows, columns=C3_COMPACT_COLUMNS)


def expand_c3_master(stored: pd.DataFrame) -> pd.DataFrame:
    if stored.empty or "payload_json" not in stored.columns:
        return stored.copy()
    rows: list[dict[str, object]] = []
    for _, row in stored.iterrows():
        expanded = {
            column: row.get(column, pd.NA)
            for column in C3_COMPACT_COLUMNS
            if column not in {"summary", "payload_json"}
        }
        raw_payload = row.get("payload_json", "{}")
        if not _is_blank_value(raw_payload):
            try:
                payload = json.loads(str(raw_payload))
            except json.JSONDecodeError:
                payload = {}
            expanded.update(payload)
        rows.append(expanded)
    return pd.DataFrame(rows)


def _coerce_numeric(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    frame = frame.copy()
    for column in columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def _blank_row(master: pd.DataFrame) -> dict[str, object]:
    return {column: pd.NA for column in master.columns}


def _ensure_column(master: pd.DataFrame, column: str) -> pd.DataFrame:
    if column not in master.columns:
        master[column] = pd.NA
    return master


def _clean_label(value: str) -> str:
    return " ".join(value.strip().split())


def _bool_series(series: pd.Series) -> pd.Series:
    return series.astype("string").str.lower().map({"true": True, "false": False}).astype("boolean")


def _next_numeric_value(frame: pd.DataFrame, column: str, *, default: int = 1) -> int:
    if frame.empty or column not in frame.columns:
        return default
    values = pd.to_numeric(frame[column], errors="coerce").dropna()
    if values.empty:
        return default
    return int(values.max()) + 1


def normalize_task_category(*, subtype: object = pd.NA, compliance_type: object = pd.NA, event_type: object = pd.NA, notes: object = pd.NA) -> str:
    tokens = " ".join(str(value) for value in (subtype, compliance_type, event_type, notes) if not pd.isna(value)).lower()
    ct_tokens = re.sub(r"[-_]+", " ", tokens)
    if re.search(r"\bct\s+pre\s*check\b", ct_tokens):
        return "ct_precheck"
    if "ct reminder" in ct_tokens:
        return "ct_reminder"
    if any(marker in ct_tokens for marker in ("ct due", "ct overdue", "ctexpiry", "ct expiry", "technical inspection")):
        return "ct_due"
    if "annual service" in tokens or "annual maintenance" in tokens:
        return "annual_maintenance"
    if "brake fluid" in tokens:
        return "brake_fluid"
    if "timing belt" in tokens or "wet belt" in tokens:
        return "timing_belt"
    if "tire inspection" in tokens or "tyre inspection" in tokens:
        return "tire_inspection"
    if "battery" in tokens:
        return "battery"
    if "air filter" in tokens:
        return "air_filter"
    if "egr valve" in tokens:
        return "egr_valve"
    if "lambda sensor" in tokens:
        return "lambda_sensor"
    if "shock" in tokens:
        return "shocks"
    if "recall" in tokens:
        return "recall"
    return ""


def _ensure_vendor(master: pd.DataFrame, vendor_name: str) -> tuple[pd.DataFrame, int]:
    vendor_name = _clean_label(vendor_name)
    if not vendor_name:
        raise ValueError("Vendor name cannot be empty.")
    vendors = _slice_record(master, "vendor")
    vendor_series = vendors.get("VendorName", pd.Series(dtype="string")).astype("string")
    match = vendors.loc[vendor_series.str.strip().str.casefold().eq(vendor_name.casefold())]
    if not match.empty:
        return master, int(pd.to_numeric(match.iloc[0]["VendorKey"], errors="coerce"))
    vendor_key = _next_numeric_value(vendors, "VendorKey")
    row = _blank_row(master)
    row.update({"record_type": "vendor", "source_table": "IntegratedVendor", "source": "UserEntry", "record_id": str(vendor_key), "VendorKey": vendor_key, "VendorName": vendor_name})
    return pd.concat([master, pd.DataFrame([row])], ignore_index=True), vendor_key


def _ensure_event_type(master: pd.DataFrame, subtype: str, *, event_type: str = "Maintenance") -> tuple[pd.DataFrame, int]:
    subtype = _clean_label(subtype)
    if not subtype:
        raise ValueError("Subtype cannot be empty.")
    event_types = _slice_record(master, "event_type")
    match = event_types.loc[
        event_types.get("SubType", pd.Series(dtype="string")).astype("string").str.strip().str.casefold().eq(subtype.casefold())
        & event_types.get("EventType", pd.Series(dtype="string")).astype("string").str.strip().str.casefold().eq(event_type.casefold())
    ]
    if not match.empty:
        return master, int(pd.to_numeric(match.iloc[0]["EventTypeKey"], errors="coerce"))
    event_type_key = _next_numeric_value(event_types, "EventTypeKey", default=1000)
    row = _blank_row(master)
    row.update({"record_type": "event_type", "source_table": "IntegratedEventType", "source": "UserEntry", "record_id": str(event_type_key), "EventTypeKey": event_type_key, "EventType": event_type, "SubType": subtype})
    return pd.concat([master, pd.DataFrame([row])], ignore_index=True), event_type_key


def _observed_odometer_rows(master: pd.DataFrame) -> pd.DataFrame:
    odometer = _slice_record(master, "odometer")
    if odometer.empty:
        return odometer
    odometer["event_date"] = pd.to_datetime(odometer["event_date"], errors="coerce")
    odometer["OdometerKM"] = pd.to_numeric(odometer.reindex(columns=["OdometerKM"])["OdometerKM"], errors="coerce")
    source_series = odometer.get("Source", pd.Series(pd.NA, index=odometer.index, dtype="string")).astype("string")
    return odometer.loc[odometer["event_date"].notna() & odometer["OdometerKM"].notna() & ~source_series.eq("DerivedForecast").fillna(False)].sort_values("event_date")


def _odometer_rate_km_per_day(master: pd.DataFrame, today: pd.Timestamp) -> tuple[float, pd.Timestamp | pd.NaT, float]:
    observed = _observed_odometer_rows(master)
    fuel = _slice_record(master, "fueling").reindex(columns=["event_date", "OdometerKM"])
    fuel["event_date"] = pd.to_datetime(fuel["event_date"], errors="coerce").dt.normalize()
    fuel["OdometerKM"] = pd.to_numeric(fuel["OdometerKM"], errors="coerce")
    fuel = fuel.loc[fuel["event_date"].le(today) & fuel["OdometerKM"].gt(0)]
    fuel = fuel.groupby("event_date", as_index=False)["OdometerKM"].max().tail(6)
    readings = pd.concat([observed.reindex(columns=fuel.columns), fuel], ignore_index=True).dropna()
    readings = readings.loc[pd.to_datetime(readings["event_date"]).dt.normalize().le(today)]
    if readings.empty:
        return 0.0, pd.NaT, 0.0
    latest = readings.sort_values(["event_date", "OdometerKM"]).iloc[-1]
    rate = 0.0
    if len(fuel) >= 2:
        elapsed_days = (fuel.iloc[-1]["event_date"] - fuel.iloc[0]["event_date"]).days
        rate = max(float(fuel.iloc[-1]["OdometerKM"] - fuel.iloc[0]["OdometerKM"]) / elapsed_days, 0.0)
    return rate, pd.Timestamp(latest["event_date"]).normalize(), float(latest["OdometerKM"])


def _clean_forecast_note(note: object) -> str:
    note_text = "" if pd.isna(note) else str(note)
    if not note_text:
        return ""
    cleaned = re.sub(r"ForecastOdoKM\s*=\s*\d+\s*;?\s*", "", note_text)
    cleaned = re.sub(r"ForecastDueDate\s*=\s*\d{4}-\d{2}-\d{2}\s*;?\s*", "", cleaned)
    cleaned = re.sub(r"\s*;\s*", "; ", cleaned)
    return cleaned.strip(" ;")


def _rewrite_forecast_note(note: object, forecast_km: int) -> str:
    note_text = _clean_forecast_note(note)
    return f"ForecastOdoKM={forecast_km}; {note_text}".strip("; ")


def _rewrite_forecast_date_note(note: object, forecast_date: object) -> str:
    note_text = _clean_forecast_note(note)
    if pd.isna(forecast_date):
        return note_text
    due_text = pd.Timestamp(forecast_date).strftime("%Y-%m-%d")
    return f"ForecastDueDate={due_text}; {note_text}".strip("; ")


def recompute_odometer_forecast(master: pd.DataFrame, *, today=None) -> pd.DataFrame:
    master = master.copy()
    master = _ensure_column(master, "ForecastOdometerKM")
    master["ForecastOdometerKM"] = pd.to_numeric(master["ForecastOdometerKM"], errors="coerce").astype(float)
    master = _ensure_column(master, "ForecastDueDate")
    master["ForecastDueDate"] = pd.to_datetime(master["ForecastDueDate"], errors="coerce")
    today = pd.Timestamp(today if today is not None else pd.Timestamp.today()).normalize()
    rate, latest_date, latest_odo = _odometer_rate_km_per_day(master, today)
    plan = master.loc[master["record_type"].astype("string").eq("plan")]
    for index, row in plan.iterrows():
        due_date = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.notna(due_date):
            due_date = due_date.normalize()
        target = pd.to_numeric(row.get("TriggerOdometerKM"), errors="coerce")
        trigger = str(row.get("TriggerType", "")).lower()
        mileage = pd.notna(target) and target > 0 and ("odometer" in trigger or trigger in {"", "<na>", "nan", "none"})
        if mileage and not any(term in trigger for term in ("time", "date", "calendar")):
            due_date = pd.NaT

        mileage_due = pd.NaT
        if mileage and pd.notna(latest_date):
            if latest_odo >= target:
                mileage_due = latest_date
            elif rate > 0:
                days = ceil((target - latest_odo) / rate)
                if days <= min((pd.Timestamp.max.date() - latest_date.date()).days, pd.Timedelta.max.days):
                    mileage_due = max(latest_date + pd.Timedelta(days=days), today)

        if mileage and (pd.isna(due_date) or (pd.notna(mileage_due) and mileage_due <= due_date)):
            date, km = mileage_due, target
        else:
            date, km = due_date, float("nan")
            if pd.notna(due_date) and pd.notna(latest_date) and due_date >= latest_date and rate > 0:
                km = round(latest_odo + rate * (due_date - latest_date).days)
        master.at[index, "ForecastDueDate"] = date
        master.at[index, "ForecastOdometerKM"] = km
    return master


def _apply_todo_metadata(master: pd.DataFrame) -> pd.DataFrame:
    master = master.copy()
    for column in ("completed", "completed_date", "completed_source", "completed_reference", "task_category"):
        master = _ensure_column(master, column)
    master["completed_date"] = pd.to_datetime(master["completed_date"], errors="coerce")
    todo_mask = master["record_type"].astype("string").isin(["plan", "compliance"])
    if bool(todo_mask.any()):
        categories = [
            normalize_task_category(
                subtype=subtype,
                compliance_type=compliance_type,
                event_type=event_type,
                notes=note,
            )
            for subtype, compliance_type, event_type, note in zip(
                master.get("SubType", pd.Series(pd.NA, index=master.index)),
                master.get("ComplianceType", pd.Series(pd.NA, index=master.index)),
                master.get("EventType", pd.Series(pd.NA, index=master.index)),
                master.get("Notes", pd.Series(pd.NA, index=master.index)),
            )
        ]
        master["task_category"] = categories
        master.loc[todo_mask, "completed"] = _bool_series(master.loc[todo_mask, "completed"])
        master.loc[todo_mask & master["completed"].isna(), "completed"] = False
    return master


def _normalize_car_master(master: pd.DataFrame) -> pd.DataFrame:
    master = master.copy()
    for column in ("event_date", "FirstRegistrationDate", "ForecastDueDate", "completed_date"):
        if column in master.columns:
            master[column] = pd.to_datetime(master[column], errors="coerce")
    for column in ("record_type", "source_table", "source", "record_id", "parent_record_id", "ForecastOdometerKM", "ForecastDueDate"):
        master = _ensure_column(master, column)
    master = recompute_odometer_forecast(master)
    master = _apply_todo_metadata(master)
    return master.sort_values(["record_type", "event_date", "record_id"], na_position="last").reset_index(drop=True)


def save_c3_master(master: pd.DataFrame) -> pd.DataFrame:
    settings = load_settings()
    normalized = _normalize_car_master(master)
    write_master_csv(settings.paths.c3_master, compact_c3_master(normalized))
    invalidate_car_cache()
    return normalized


def set_todo_completion(
    *,
    record_type: str,
    record_id: str,
    completed: bool,
    completed_source: str,
    completed_reference: str | None = None,
    completed_date: pd.Timestamp | None = None,
) -> pd.DataFrame:
    master = load_c3_master_data().copy()
    mask = master["record_type"].astype("string").eq(record_type) & master["record_id"].astype("string").eq(str(record_id))
    if not bool(mask.any()):
        raise ValueError(f"Unknown ToDo task {record_type}:{record_id}")
    master.loc[mask, "completed"] = bool(completed)
    master.loc[mask, "completed_source"] = completed_source if completed else pd.NA
    master.loc[mask, "completed_reference"] = completed_reference if completed else pd.NA
    master.loc[mask, "completed_date"] = pd.Timestamp(completed_date or pd.Timestamp.now().normalize()) if completed else pd.NaT
    return save_c3_master(master)


def _auto_complete_matching_task(master: pd.DataFrame, *, maintenance_row: pd.Series) -> pd.DataFrame:
    subtype = maintenance_row.get("SubType", pd.NA)
    notes = maintenance_row.get("Notes", pd.NA)
    event_date = pd.to_datetime(maintenance_row.get("event_date"), errors="coerce")
    if pd.isna(event_date):
        return master
    tokens = f"{'' if pd.isna(subtype) else str(subtype)} {'' if pd.isna(notes) else str(notes)}".lower()
    categories: set[str] = set()
    base_category = normalize_task_category(subtype=subtype, event_type="Maintenance", notes=notes)
    if base_category:
        categories.add(base_category)
    keyword_categories = {
        "annual service": "annual_maintenance",
        "annual maintenance": "annual_maintenance",
        "air filter": "air_filter",
        "timing belt": "timing_belt",
        "wet belt": "timing_belt",
        "brake fluid": "brake_fluid",
        "battery": "battery",
        "tire inspection": "tire_inspection",
        "tyre inspection": "tire_inspection",
    }
    for keyword, category in keyword_categories.items():
        if keyword in tokens:
            categories.add(category)
    if not categories:
        return master
    todo_mask = master["record_type"].astype("string").isin(["plan", "compliance"])
    todo_rows = master.loc[todo_mask].copy()
    if todo_rows.empty:
        return master
    todo_rows["event_date"] = pd.to_datetime(todo_rows["event_date"], errors="coerce")
    todo_rows["completed"] = _bool_series(todo_rows["completed"])
    for category in sorted(categories):
        candidates = todo_rows.loc[
            todo_rows["task_category"].astype("string").eq(category)
            & ~todo_rows["completed"].fillna(False)
            & todo_rows["event_date"].notna()
        ].copy()
        if candidates.empty:
            continue
        candidates["date_distance"] = (candidates["event_date"] - event_date).abs().dt.days
        candidates = candidates.loc[candidates["event_date"] <= event_date + pd.Timedelta(days=800)]
        if candidates.empty:
            continue
        chosen = candidates.sort_values(["date_distance", "event_date", "record_id"]).iloc[0]
        mask = master["record_type"].astype("string").eq(str(chosen["record_type"])) & master["record_id"].astype("string").eq(str(chosen["record_id"]))
        master.loc[mask, "completed"] = True
        master.loc[mask, "completed_source"] = "auto_from_maintenance"
        master.loc[mask, "completed_reference"] = f"maintenance:{maintenance_row.get('record_id')}"
        master.loc[mask, "completed_date"] = event_date.normalize()
        todo_rows.loc[mask.reindex(todo_rows.index, fill_value=False), "completed"] = True
    return master


def load_c3_master_data() -> pd.DataFrame:
    global _CAR_MASTER_CACHE
    settings = load_settings()
    logger = get_logger("performance", settings.paths.logs_dir)
    path = settings.paths.c3_master
    if not path.exists():
        return pd.DataFrame()
    signature = (*_file_signature(), pd.Timestamp.today().date().isoformat())
    if _CAR_MASTER_CACHE and _CAR_MASTER_CACHE[0] == signature:
        return _CAR_MASTER_CACHE[1]
    started = perf_counter()
    header = pd.read_csv(path, nrows=0)
    parse_dates = [column for column in ("event_date", "FirstRegistrationDate", "ForecastDueDate") if column in header.columns]
    frame = pd.read_csv(path, low_memory=False, parse_dates=parse_dates)
    frame = expand_c3_master(frame)
    frame = _normalize_car_master(frame)
    frame.attrs["data_signature"] = signature
    logger.info("raw data load | domain=c3 rows=%s elapsed=%.3fs", len(frame), perf_counter() - started)
    _CAR_MASTER_CACHE = (signature, frame)
    return frame


def load_car_data() -> CarDataBundle:
    global _CAR_BUNDLE_CACHE
    master = load_c3_master_data()
    signature = master.attrs.get("data_signature", (0, 0, ""))
    if _CAR_BUNDLE_CACHE and _CAR_BUNDLE_CACHE[0] == signature:
        return _CAR_BUNDLE_CACHE[1]
    vehicle = _slice_record(master, "vehicle")
    event_types = _slice_record(master, "event_type")
    service_items = _slice_record(master, "service_item")
    vendors = _slice_record(master, "vendor")
    compliance = _slice_record(master, "compliance")
    fueling = _slice_record(master, "fueling")
    maintenance = _slice_record(master, "maintenance")
    maintenance_items = _slice_record(master, "maintenance_item")
    odometer = _slice_record(master, "odometer")
    plan = _slice_record(master, "plan")
    plan_items = _slice_record(master, "plan_item")
    for frame in (compliance, fueling, maintenance, odometer, plan, plan_items):
        if "event_date" in frame.columns:
            frame["date"] = pd.to_datetime(frame["event_date"], errors="coerce")
    fueling = _coerce_numeric(fueling, ["OdometerKM", "Liters", "TotalCost", "PricePerLiter"])
    maintenance = _coerce_numeric(maintenance, ["OdometerKM", "LaborCost", "PartsCost", "TotalCost"])
    maintenance_items = _coerce_numeric(maintenance_items, ["Qty", "UnitCost", "TotalLineCost"])
    odometer = _coerce_numeric(odometer, ["OdometerKM"])
    plan = _coerce_numeric(plan, ["Priority", "TriggerOdometerKM", "EstimatedCostLow", "EstimatedCostHigh", "ForecastOdometerKM"])
    if "ForecastDueDate" in plan.columns:
        plan["ForecastDueDate"] = pd.to_datetime(plan["ForecastDueDate"], errors="coerce")
    plan_items = _coerce_numeric(plan_items, ["Qty", "PurchaseLeadDays"])
    bundle = CarDataBundle(vehicle, event_types, service_items, vendors, compliance, fueling, maintenance, maintenance_items, odometer, plan, plan_items)
    _CAR_BUNDLE_CACHE = (signature, bundle)
    return bundle


def _vehicle_key_for_entry(master: pd.DataFrame) -> object:
    vehicles = _slice_record(master, "vehicle")
    keys = vehicles.get("VehicleKey", pd.Series(dtype="object")).dropna()
    if keys.nunique() > 1:
        raise ValueError("The dashboard can edit one vehicle ledger at a time.")
    return keys.iloc[0] if not keys.empty else 1


def append_fueling_entry(*, event_date: pd.Timestamp, odometer_km: float, liters: float, total_cost: float, station_brand: str | None = None, notes: str | None = None) -> pd.DataFrame:
    master = load_c3_master_data().copy()
    if odometer_km <= 0 or liters <= 0 or total_cost < 0:
        raise ValueError("Fueling entry requires positive odometer and liters, and non-negative total cost.")
    vehicle_key = _vehicle_key_for_entry(master)
    fuel_key = _next_numeric_value(_slice_record(master, "fueling"), "FuelKey")
    odo_key = _next_numeric_value(_slice_record(master, "odometer"), "OdoKey")
    fueling_row = _blank_row(master)
    fueling_row.update({"record_type": "fueling", "source_table": "IntegratedFueling", "source": "UserEntry", "record_id": str(fuel_key), "event_date": pd.Timestamp(event_date), "FuelKey": fuel_key, "DateKey": int(pd.Timestamp(event_date).strftime("%Y%m%d")), "VehicleKey": vehicle_key, "CurrencyKey": 1, "OdometerKM": float(odometer_km), "Liters": float(liters), "TotalCost": float(total_cost), "PricePerLiter": float(total_cost) / float(liters), "StationBrand": station_brand or pd.NA, "Notes": notes or "User entry: refuel"})
    odometer_row = _blank_row(master)
    odometer_row.update({"record_type": "odometer", "source_table": "IntegratedOdometer", "source": "UserEntry", "record_id": str(odo_key), "event_date": pd.Timestamp(event_date), "OdoKey": odo_key, "DateKey": int(pd.Timestamp(event_date).strftime("%Y%m%d")), "VehicleKey": vehicle_key, "OdometerKM": float(odometer_km), "Source": "UserEntry", "Notes": "Refuel event odometer record"})
    return save_c3_master(pd.concat([master, pd.DataFrame([fueling_row, odometer_row])], ignore_index=True))


def append_maintenance_entry(*, event_date: pd.Timestamp, subtype: str, vendor_name: str, odometer_km: float, labor_cost: float | None, parts_cost: float | None, total_cost: float | None, notes: str | None = None, document_ref: str | None = None) -> pd.DataFrame:
    master = load_c3_master_data().copy()
    subtype = _clean_label(subtype)
    vendor_name = _clean_label(vendor_name)
    if not subtype:
        raise ValueError("Maintenance subtype is required.")
    if odometer_km <= 0:
        raise ValueError("Maintenance entry requires a positive odometer value.")
    master, event_type_key = _ensure_event_type(master, subtype, event_type="Maintenance")
    master, vendor_key = _ensure_vendor(master, vendor_name or "Unknown")
    vehicle_key = _vehicle_key_for_entry(master)
    maint_key = _next_numeric_value(_slice_record(master, "maintenance"), "MaintKey")
    odo_key = _next_numeric_value(_slice_record(master, "odometer"), "OdoKey")
    labor = 0.0 if labor_cost is None else float(labor_cost)
    parts = 0.0 if parts_cost is None else float(parts_cost)
    total = float(total_cost) if total_cost is not None else labor + parts
    maintenance_row = _blank_row(master)
    maintenance_row.update({"record_type": "maintenance", "source_table": "IntegratedMaintenance", "source": "UserEntry", "record_id": str(maint_key), "event_date": pd.Timestamp(event_date), "MaintKey": maint_key, "DateKey": int(pd.Timestamp(event_date).strftime("%Y%m%d")), "VehicleKey": vehicle_key, "EventTypeKey": event_type_key, "VendorKey": vendor_key, "CurrencyKey": 1, "OdometerKM": float(odometer_km), "LaborCost": labor if labor or labor_cost is not None else pd.NA, "PartsCost": parts if parts or parts_cost is not None else pd.NA, "TotalCost": total if total or total_cost is not None else pd.NA, "Notes": notes or pd.NA, "DocumentRef": document_ref or "UserEntry"})
    maintenance_row["SubType"] = subtype
    odometer_row = _blank_row(master)
    odometer_row.update({"record_type": "odometer", "source_table": "IntegratedOdometer", "source": "UserEntry", "record_id": str(odo_key), "event_date": pd.Timestamp(event_date), "OdoKey": odo_key, "DateKey": int(pd.Timestamp(event_date).strftime("%Y%m%d")), "VehicleKey": vehicle_key, "OdometerKM": float(odometer_km), "Source": "UserEntry", "Notes": notes or f"Maintenance event odometer record: {subtype}"})
    updated = pd.concat([master, pd.DataFrame([maintenance_row, odometer_row])], ignore_index=True)
    updated = _auto_complete_matching_task(updated, maintenance_row=pd.Series(maintenance_row))
    return save_c3_master(updated)
