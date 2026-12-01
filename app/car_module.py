from __future__ import annotations

import re

import pandas as pd
import plotly.graph_objects as go

from utils.car_data import CarDataBundle, normalize_task_category
from utils.plot_utils import PALETTE, apply_dashboard_layout



def _safe_lookup_merge(frame: pd.DataFrame, lookup: pd.DataFrame, *, on: str, columns: list[str]) -> pd.DataFrame:
    if frame.empty:
        return frame
    required = [on, *columns]
    if lookup.empty or any(column not in lookup.columns for column in required) or on not in frame.columns:
        merged = frame.copy()
        for column in columns:
            if column not in merged.columns:
                merged[column] = pd.NA
        return merged
    renamed = {column: f"{column}_lookup" for column in columns}
    merged = frame.merge(lookup[required].dropna(subset=[on]).rename(columns=renamed), on=on, how="left")
    for column, lookup_column in renamed.items():
        values = merged.pop(lookup_column)
        merged[column] = merged[column].fillna(values) if column in merged else values
    return merged


def _format_km(value: object) -> str:
    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric):
        return "N/A"
    return f"{int(round(float(numeric))):,} km"


def _clean_todo_note(note: object) -> str:
    if pd.isna(note):
        return ""
    text = str(note)
    text = pd.Series([text]).str.replace(r"ForecastOdoKM\s*=\s*\d+\s*;?\s*", "", regex=True).iloc[0]
    text = pd.Series([text]).str.replace(r"ForecastDueDate\s*=\s*\d{4}-\d{2}-\d{2}\s*;?\s*", "", regex=True).iloc[0]
    return " ".join(text.strip(" ;").split())


def _odometer_readings(data: CarDataBundle) -> pd.DataFrame:
    odometer = data.odometer.reindex(columns=["date", "OdometerKM", "Source"])
    source = odometer["Source"].astype("string")
    odometer = odometer.loc[~source.eq("DerivedForecast").fillna(False), ["date", "OdometerKM"]]
    readings = pd.concat([odometer, data.fueling.reindex(columns=odometer.columns)], ignore_index=True)
    readings["date"] = pd.to_datetime(readings["date"], errors="coerce")
    readings["OdometerKM"] = pd.to_numeric(readings["OdometerKM"], errors="coerce")
    readings = readings.loc[readings["date"].dt.normalize().le(pd.Timestamp.today().normalize())]
    readings = readings.dropna().sort_values(["date", "OdometerKM"])
    return readings.drop_duplicates(subset="date", keep="last")


def _latest_odometer_snapshot(data: CarDataBundle) -> tuple[pd.Timestamp | pd.NaT, float | None]:
    readings = _odometer_readings(data)
    if readings.empty:
        return pd.NaT, None
    latest = readings.iloc[-1]
    return pd.Timestamp(latest["date"]), float(latest["OdometerKM"])


def _vehicle_purchase_rows(frame: pd.DataFrame) -> pd.Series:
    notes = frame.get("Notes", pd.Series("", index=frame.index)).astype("string")
    subtype = frame.get("SubType", pd.Series("", index=frame.index)).astype("string")
    return (
        notes.str.contains(r"ownership start|vehicle purchase|purchase cost|purchase price", case=False, na=False)
        | subtype.str.fullmatch(r"(?:vehicle[ _]?)?purchase|acquisition", case=False, na=False)
    )


def _ownership_start_snapshot(data: CarDataBundle) -> tuple[pd.Timestamp | pd.NaT, float | None]:
    maintenance = data.maintenance.copy()
    if not maintenance.empty and "OdometerKM" in maintenance.columns:
        maintenance["date"] = pd.to_datetime(maintenance.get("date", maintenance.get("event_date")), errors="coerce")
        maintenance["OdometerKM"] = pd.to_numeric(maintenance["OdometerKM"], errors="coerce")
        purchase = maintenance.loc[
            maintenance["date"].notna()
            & maintenance["OdometerKM"].notna()
            & _vehicle_purchase_rows(maintenance)
        ].sort_values("date")
        if not purchase.empty:
            row = purchase.iloc[0]
            return pd.Timestamp(row["date"]), float(row["OdometerKM"])
    fueling = data.fueling.copy()
    if not fueling.empty and "OdometerKM" in fueling.columns:
        fueling["date"] = pd.to_datetime(fueling.get("date", fueling.get("event_date")), errors="coerce")
        fueling["OdometerKM"] = pd.to_numeric(fueling["OdometerKM"], errors="coerce")
        fueling = fueling.loc[fueling["date"].notna() & fueling["OdometerKM"].notna()].sort_values("date")
        if not fueling.empty:
            row = fueling.iloc[0]
            return pd.Timestamp(row["date"]), float(row["OdometerKM"])
    return pd.NaT, None


def _non_purchase_maintenance(maintenance: pd.DataFrame) -> pd.DataFrame:
    if maintenance.empty:
        return maintenance.copy()
    frame = maintenance.copy()
    purchase_mask = _vehicle_purchase_rows(frame)
    purchase_date = pd.to_datetime(frame.loc[purchase_mask, "date"], errors="coerce").min()
    if pd.notna(purchase_date):
        purchase_mask |= pd.to_datetime(frame["date"], errors="coerce").lt(purchase_date)
    return frame.loc[~purchase_mask].copy()


def vehicle_metrics(data: CarDataBundle) -> dict:
    latest_date, latest_km = _latest_odometer_snapshot(data)
    ownership_date, ownership_km = _ownership_start_snapshot(data)
    distance = max(latest_km - ownership_km, 0) if latest_km is not None and ownership_km is not None else None
    fueling = data.fueling
    if not fueling.empty and pd.notna(ownership_date):
        fueling_dates = pd.to_datetime(fueling.get("date", fueling.get("event_date")), errors="coerce")
        fueling = fueling.loc[fueling_dates.ge(ownership_date)]
    costs = pd.concat([fueling.get("TotalCost", pd.Series(dtype=float)),
                       _non_purchase_maintenance(data.maintenance).get("TotalCost", pd.Series(dtype=float))])
    spent = pd.to_numeric(costs, errors="coerce").sum(min_count=1)
    fuel = _fueling_insights(data.fueling)
    days = fuel["days_per_refuel"]
    monthly = fuel["refuels_per_month"]
    consumption = fuel["litres_per_100km"]
    metrics = {
        "Current odometer": {"value": _format_km(latest_km),
                             "detail": f"Read {latest_date.date().isoformat()}" if pd.notna(latest_date) else None},
        "Distance since ownership": {"value": _format_km(distance)},
        "Running cost per km": {"value": f"€{spent / distance:.4f}" if distance and pd.notna(spent) else "N/A"},
        "Average time between refuels": {"value": f"{days:.1f} days" if days is not None else "N/A"},
        "Average refuels per month": {"value": f"{monthly:.1f}" if monthly is not None else "N/A"},
        "Estimated fuel consumption": {
            "value": f"{consumption:.1f} L/100 km" if consumption is not None else "N/A",
            "detail": f"{fuel['km_per_litre']:.1f} km/L" if consumption is not None else None,
        },
    }
    if station := fuel["best_station"]:
        metrics["Lowest recorded fuel price"] = {
            "value": station["name"],
            "detail": f"€{station['eur_per_litre']:.3f}/L · {station['visits']} visits",
        }
    return metrics


def _odometer_figure(data: CarDataBundle) -> go.Figure:
    frame = _odometer_readings(data)
    fig = go.Figure()
    if len(frame) == 1:
        fig.add_trace(go.Bar(x=frame["date"], y=frame["OdometerKM"], name="Odometer", marker_color=PALETTE[0]))
    elif not frame.empty:
        fig.add_trace(
            go.Scatter(
                x=frame["date"],
                y=frame["OdometerKM"],
                mode="lines",
                name="Odometer",
                line={"color": PALETTE[0], "width": 3},
            )
        )
    fig.update_xaxes(title_text="Date")
    fig.update_yaxes(title_text="Odometer (km)")
    return apply_dashboard_layout(fig, "Odometer timeline")


def _fueling_figure(data: CarDataBundle) -> go.Figure:
    fig = go.Figure()
    if not data.fueling.empty:
        frame = data.fueling.reindex(columns=["date", "Liters", "TotalCost"]).sort_values("date", kind="stable")
        litres = pd.to_numeric(frame["Liters"], errors="coerce")
        paid = pd.to_numeric(frame["TotalCost"], errors="coerce")
        measures = {
            "Litres": ("L", litres),
            "Amount paid": ("€", paid),
            "Price per litre": ("€/L", paid.div(litres.where(litres.gt(0)))),
        }
        units = {}
        for name, (unit, values) in measures.items():
            if values.notna().any():
                units[name] = unit
                fig.add_trace(go.Bar(x=frame["date"], y=values, name=name))
        fig.update_layout(meta={"measure_units": units})
        fig.update_yaxes(title_text=next(iter(units.values()), None))
    fig.update_xaxes(title_text="Date")
    return apply_dashboard_layout(fig, "Fueling history")


def _maintenance_figure(data: CarDataBundle) -> go.Figure:
    frame = _non_purchase_maintenance(data.maintenance)
    fig = go.Figure()
    if not frame.empty and "TotalCost" in frame:
        dates = pd.to_datetime(frame["date"], errors="coerce").dt.to_period("M").dt.to_timestamp()
        costs = pd.to_numeric(frame["TotalCost"], errors="coerce").groupby(dates).sum(min_count=1)
        fig.add_trace(go.Bar(x=costs.index, y=costs, name="Maintenance cost", marker_color=PALETTE[5]))
    fig.update_xaxes(title_text="Date")
    fig.update_yaxes(title_text="EUR")
    return apply_dashboard_layout(fig, "Maintenance cost history")


def _fueling_insights(fueling: pd.DataFrame) -> dict[str, object]:
    frame = fueling.copy()
    frame["date"] = pd.to_datetime(frame.get("date", frame.get("event_date", pd.Series(index=frame.index, dtype="object"))), errors="coerce")
    for column in ("OdometerKM", "Liters", "TotalCost"):
        frame[column] = pd.to_numeric(frame.get(column, pd.Series(index=frame.index, dtype="float64")), errors="coerce")
    frame["StationBrand"] = frame.get("StationBrand", pd.Series(index=frame.index, dtype="string")).astype("string").str.strip()
    frame = frame.sort_values(["date", "OdometerKM"], kind="stable")

    dates = frame["date"].dropna()
    days = (dates.iloc[-1] - dates.iloc[0]).days if len(dates) >= 2 else 0
    days_per_refuel = days / (len(dates) - 1) if days > 0 else None
    refuels_per_month = (365.2425 / 12) / days_per_refuel if days_per_refuel else None

    frame["distance_km"] = frame["OdometerKM"].diff()
    intervals = frame.loc[
        frame["date"].gt(frame["date"].shift())
        & frame["distance_km"].gt(0)
        & frame["Liters"].gt(0)
    ].copy()
    intervals["km_per_litre"] = intervals["distance_km"] / intervals["Liters"]
    if len(intervals) >= 5:
        lower, upper = intervals["km_per_litre"].quantile([0.25, 0.75])
        maximum = max(upper + 1.5 * (upper - lower), 1.5 * intervals["km_per_litre"].median())
        valid_intervals = intervals.loc[intervals["km_per_litre"].le(maximum)]
    else:
        valid_intervals = intervals
    distance = valid_intervals["distance_km"].sum()
    litres = valid_intervals["Liters"].sum()
    km_per_litre = float(distance / litres) if distance > 0 and litres > 0 else None

    priced = frame.loc[frame["StationBrand"].notna() & frame["StationBrand"].ne("") & frame["Liters"].gt(0) & frame["TotalCost"].ge(0)].copy()
    priced["station_key"] = priced["StationBrand"].str.casefold()
    stations = priced.groupby("station_key").agg(visits=("Liters", "size"), litres=("Liters", "sum"), cost=("TotalCost", "sum"))
    stations = stations.loc[stations["visits"].ge(2)].copy()
    winner = None
    if len(stations) >= 2:
        stations["eur_per_litre"] = stations["cost"] / stations["litres"]
        station_key = stations.sort_values(["eur_per_litre", "visits"], ascending=[True, False]).index[0]
        winner = {
            "name": str(priced.loc[priced["station_key"].eq(station_key), "StationBrand"].iloc[-1]),
            "eur_per_litre": float(stations.loc[station_key, "eur_per_litre"]),
            "visits": int(stations.loc[station_key, "visits"]),
        }
    return {
        "refuels_per_month": refuels_per_month,
        "days_per_refuel": days_per_refuel,
        "km_per_litre": km_per_litre,
        "litres_per_100km": 100 / km_per_litre if km_per_litre else None,
        "intervals_used": len(valid_intervals),
        "intervals_excluded": len(intervals) - len(valid_intervals),
        "best_station": winner,
    }


def vehicle_parts(tyre_record: dict, records: list[dict]) -> list[dict]:
    tyres = []
    if isinstance(tyre_record, dict):
        for tyre in tyre_record.get("tyres") or []:
            if not isinstance(tyre, dict):
                continue
            position = re.match(r"^(front|rear)\b", str(tyre.get("Position") or "").strip(), re.I)
            tyres.append({
                "name": f"{position[1].title()} Wheel" if position else "Wheel",
                "icon": "tyre", "brand": tyre.get("Brand"), "model": tyre.get("Model"),
                "details": {key: value for key, value in tyre.items() if key not in {"Position", "Brand", "Model"}},
            })
    parts = []
    for record in [*tyres, *records]:
        if not isinstance(record, dict):
            continue
        name, brand, model = (str(record.get(key) or "").strip() for key in ("name", "brand", "model"))
        if not (name and brand and model):
            continue
        details = record.get("details")
        details = [(str(key), str(value).strip()) for key, value in details.items()
                   if isinstance(value, (str, int, float)) and str(value).strip()] if isinstance(details, dict) else []
        parts.append({"name": name, "brand": brand, "model": model, "icon": record.get("icon"), "details": details})
    return parts


def vehicle_tasks(data: CarDataBundle, *, today=None) -> list[dict]:
    today = pd.Timestamp(today if today is not None else pd.Timestamp.today()).normalize()
    _, latest_km = _latest_odometer_snapshot(data)
    plan = _safe_lookup_merge(data.plan, data.event_types, on="EventTypeKey", columns=["EventType", "SubType"])
    ct_expiries = {}
    for row in data.compliance.to_dict("records"):
        if normalize_task_category(compliance_type=row.get("ComplianceType")) == "ct_due":
            date = pd.to_datetime(row.get("date"), errors="coerce")
            if pd.notna(date):
                ct_expiries.setdefault(str(row.get("VehicleKey")), []).append(date.normalize())
    tasks = []
    for frame in (plan, data.compliance):
        for row in frame.to_dict("records"):
            if pd.notna(row.get("completed")) and bool(row["completed"]):
                continue
            is_plan = row["record_type"] == "plan"
            labels = (row.get("SubType"), row.get("EventType")) if is_plan else (row.get("ComplianceType"),)
            category = normalize_task_category(subtype=labels[0], event_type=labels[-1])
            if not category:
                category = normalize_task_category(notes=row.get("Notes"))
            scheduled = pd.to_datetime(row.get("date"), errors="coerce")
            date = pd.to_datetime(row.get("ForecastDueDate"), errors="coerce") if is_plan else scheduled
            if is_plan and category == "ct_due" and pd.notna(scheduled):
                # The Luxembourg certificate can be renewed in the 56 days before expiry.
                # A due reminder in that window belongs to the recorded inspection.
                expiries = ct_expiries.get(str(row.get("VehicleKey")), ())
                if any(0 <= (expiry - scheduled.normalize()).days <= 56 for expiry in expiries):
                    continue
                date = scheduled
            km = pd.to_numeric(row.get("ForecastOdometerKM"), errors="coerce") if is_plan else None
            target = pd.to_numeric(row.get("TriggerOdometerKM"), errors="coerce") if is_plan else None
            trigger = str(row.get("TriggerType", "")).lower()
            overdue = pd.notna(date) and date.normalize() < today
            overdue |= pd.notna(target) and latest_km is not None and latest_km >= target and (
                "odometer" in trigger or trigger in {"", "<na>", "nan", "none"})
            label = next((str(value) for value in labels if pd.notna(value) and str(value).strip()), "")
            label = {"CTExpiry": "Technical inspection", "InsuranceExpiry": "Renew insurance"}.get(label, label)
            label = re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", label)
            tasks.append({
                "record_type": row["record_type"], "record_id": str(row["record_id"]),
                "task_name": label or _clean_todo_note(row.get("Notes")) or "Vehicle service",
                "due_date": date.date().isoformat() if pd.notna(date) else None,
                "odometer_km": round(km) if pd.notna(km) else None,
                "overdue": bool(overdue),
                "show_exact_date": category == "ct_due" and bool(overdue),
                "ct_precheck": category == "ct_precheck",
            })
    return sorted(tasks, key=lambda task: (not task["overdue"], task["due_date"] or "9999", task["task_name"]))


def should_enable_custom_subtype(selection: str) -> bool:
    return selection == "Custom subtype"


def should_enable_custom_vendor(selection: str) -> bool:
    return selection == "Custom vendor"


def resolve_subtype_value(selection: str, custom_value: str) -> str:
    return custom_value.strip() if should_enable_custom_subtype(selection) else selection.strip()


def resolve_vendor_value(selection: str, custom_value: str) -> str:
    return custom_value.strip() if should_enable_custom_vendor(selection) else selection.strip()
