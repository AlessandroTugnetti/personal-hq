from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

from utils.car_data import (
    CarDataBundle,
    load_current_tyres,
    normalize_task_category,
)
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
    merged = frame.drop(columns=[column for column in columns if column in frame.columns], errors="ignore")
    return merged.merge(lookup[required], on=on, how="left")


def _format_km(value: object) -> str:
    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric):
        return "N/A"
    return f"{int(round(float(numeric))):,} km"


def _format_date(value: object) -> str:
    date = pd.to_datetime(value, errors="coerce")
    if pd.isna(date):
        return "N/A"
    return pd.Timestamp(date).strftime("%Y-%m-%d")


def _clean_todo_note(note: object) -> str:
    if pd.isna(note):
        return ""
    text = str(note)
    text = pd.Series([text]).str.replace(r"ForecastOdoKM\s*=\s*\d+\s*;?\s*", "", regex=True).iloc[0]
    text = pd.Series([text]).str.replace(r"ForecastDueDate\s*=\s*\d{4}-\d{2}-\d{2}\s*;?\s*", "", regex=True).iloc[0]
    return " ".join(text.strip(" ;").split())


def _latest_odometer_snapshot(data: CarDataBundle) -> tuple[pd.Timestamp | pd.NaT, float | None]:
    odometer = data.odometer.copy()
    if odometer.empty or "OdometerKM" not in odometer.columns:
        return pd.NaT, None
    odometer["date"] = pd.to_datetime(odometer.get("date", odometer.get("event_date")), errors="coerce")
    odometer["OdometerKM"] = pd.to_numeric(odometer["OdometerKM"], errors="coerce")
    source = odometer.get("Source", pd.Series(pd.NA, index=odometer.index)).astype("string")
    odometer = odometer.loc[odometer["date"].notna() & odometer["OdometerKM"].notna() & ~source.eq("DerivedForecast")].sort_values("date")
    if odometer.empty:
        return pd.NaT, None
    latest = odometer.iloc[-1]
    return pd.Timestamp(latest["date"]), float(latest["OdometerKM"])


def _ownership_start_snapshot(data: CarDataBundle) -> tuple[pd.Timestamp | pd.NaT, float | None]:
    maintenance = data.maintenance.copy()
    if not maintenance.empty and "OdometerKM" in maintenance.columns:
        maintenance["date"] = pd.to_datetime(maintenance.get("date", maintenance.get("event_date")), errors="coerce")
        maintenance["OdometerKM"] = pd.to_numeric(maintenance["OdometerKM"], errors="coerce")
        notes = maintenance.get("Notes", pd.Series("", index=maintenance.index)).astype("string")
        purchase = maintenance.loc[
            maintenance["date"].notna()
            & maintenance["OdometerKM"].notna()
            & notes.str.contains("ownership start|vehicle purchase|purchase cost", case=False, na=False)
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
    notes = frame.get("Notes", pd.Series("", index=frame.index)).astype("string")
    subtype = frame.get("SubType", pd.Series("", index=frame.index)).astype("string")
    purchase_mask = (
        notes.str.contains("ownership start|vehicle purchase|purchase cost", case=False, na=False)
        | subtype.str.contains("vehicle purchase", case=False, na=False)
    )
    return frame.loc[~purchase_mask].copy()


def _car_kpis(data: CarDataBundle) -> list[tuple[str, str]]:
    odometer = data.odometer.copy()
    fueling = data.fueling.copy()
    maintenance = data.maintenance.copy()
    compliance = data.compliance.copy()
    plan = data.plan.copy()
    event_types = data.event_types.copy()

    latest_odo_date, latest_odo = _latest_odometer_snapshot(data)
    ownership_date, ownership_odo = _ownership_start_snapshot(data)
    distance = 0
    if latest_odo is not None and ownership_odo is not None:
        distance = max(int(round(latest_odo - ownership_odo)), 0)
    fuel_cost = float(pd.to_numeric(fueling.get("TotalCost", pd.Series(dtype="float64")), errors="coerce").sum())
    running_maintenance = _non_purchase_maintenance(maintenance)
    maint_cost = float(pd.to_numeric(running_maintenance.get("TotalCost", pd.Series(dtype="float64")), errors="coerce").sum())
    purchase_cost = float(pd.to_numeric(maintenance.loc[~maintenance.index.isin(running_maintenance.index)].get("TotalCost", pd.Series(dtype="float64")), errors="coerce").sum())
    total_cost = fuel_cost + maint_cost
    cost_per_km = total_cost / distance if distance else 0.0

    ct_due = "N/A"
    days_to_ct = "N/A"
    if not compliance.empty:
        ct = compliance.loc[compliance["ComplianceType"].astype("string").eq("CTExpiry")]
        if not ct.empty:
            ct_date = pd.to_datetime(ct.iloc[0]["date"], errors="coerce")
            if pd.notna(ct_date):
                ct_due = ct_date.strftime("%Y-%m-%d")
                days_to_ct = str((ct_date.normalize() - pd.Timestamp.now().normalize()).days)

    next_due = "No planned action"
    if not plan.empty and not event_types.empty:
        merged = _safe_lookup_merge(plan, event_types, on="EventTypeKey", columns=["EventType", "SubType"])
        merged["date"] = pd.to_datetime(merged["date"], errors="coerce")
        completed = merged.get("completed", pd.Series(False, index=merged.index))
        if "ForecastDueDate" in merged.columns:
            merged["sort_due_date"] = pd.to_datetime(merged["ForecastDueDate"], errors="coerce").combine_first(merged["date"])
        else:
            merged["sort_due_date"] = merged["date"]
        upcoming = merged.loc[merged["sort_due_date"].notna() & (merged["sort_due_date"] >= pd.Timestamp.now().normalize()) & ~completed.fillna(False)].sort_values("sort_due_date")
        if not upcoming.empty:
            first = upcoming.iloc[0]
            next_due = f"{first['sort_due_date'].strftime('%Y-%m-%d')} - {first.get('EventType', 'Action')} / {first.get('SubType', '')}".rstrip(" / ")

    return [
        ("Current odometer", _format_km(latest_odo)),
        ("Latest odometer date", _format_date(latest_odo_date)),
        ("Distance since ownership", f"{distance:,} km"),
        ("Known fuel cost", f"EUR {fuel_cost:,.2f}"),
        ("Known maintenance cost", f"EUR {maint_cost:,.2f}"),
        ("Purchase cost", f"EUR {purchase_cost:,.2f}"),
        ("Running cost per km", f"EUR {cost_per_km:.4f}"),
        ("CT due date", ct_due),
        ("Days to CT", days_to_ct),
        ("Next due action", next_due),
    ]


def _maintenance_enriched_frame(data: CarDataBundle) -> pd.DataFrame:
    frame = data.maintenance.copy()
    if frame.empty:
        return frame
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame = _safe_lookup_merge(frame, data.event_types, on="EventTypeKey", columns=["EventType", "SubType"])
    frame = _safe_lookup_merge(frame, data.vendors, on="VendorKey", columns=["VendorName"])
    return frame.sort_values("date", ascending=False)


def _maintenance_items_frame(data: CarDataBundle) -> pd.DataFrame:
    frame = data.maintenance_items.copy()
    if frame.empty:
        return frame
    for column in ("Qty", "UnitCost", "TotalLineCost"):
        if column not in frame.columns:
            frame[column] = pd.NA
    total_line_cost = pd.to_numeric(frame["TotalLineCost"], errors="coerce")
    derived_line_cost = pd.to_numeric(frame["Qty"], errors="coerce") * pd.to_numeric(frame["UnitCost"], errors="coerce")
    frame["TotalLineCost"] = total_line_cost.fillna(derived_line_cost)
    frame = _safe_lookup_merge(frame, data.service_items, on="ItemKey", columns=["ItemName", "ItemCategory"])
    parent = _maintenance_enriched_frame(data)
    parent_columns = ["MaintKey", "date", "SubType", "VendorName", "Notes"]
    for column in parent_columns:
        if column not in parent.columns:
            parent[column] = pd.NA
    parent_frame = parent[parent_columns].rename(
        columns={"date": "ParentDate", "SubType": "ParentSubType", "VendorName": "ParentVendorName", "Notes": "ParentNotes"}
    )
    frame = frame.merge(parent_frame, on="MaintKey", how="left")
    for column in ("ParentDate", "ParentSubType", "ParentVendorName"):
        if column not in frame.columns:
            frame[column] = pd.NA
    return frame.sort_values("ParentDate", ascending=False)


def _vehicle_profile_frame(data: CarDataBundle) -> pd.DataFrame:
    if data.vehicle.empty:
        return pd.DataFrame(columns=["field", "value"])
    row = data.vehicle.iloc[0]
    fields = [
        ("VIN", row.get("VIN", "")),
        ("Make", row.get("Make", "")),
        ("Model", row.get("Model", "")),
        ("Variant", row.get("Variant", "")),
        ("Engine code", row.get("EngineCode", "")),
        ("Displacement", f"{row.get('DisplacementCC', '')} cc"),
        ("Power", f"{row.get('PowerKW', '')} kW"),
        ("Fuel type", row.get("FuelType", "")),
        ("Transmission", row.get("Transmission", "")),
        ("Euro standard", row.get("EuroStandard", "")),
        ("Tyres", row.get("TyreSpec", "")),
        ("First registration", row.get("FirstRegistrationDate", "")),
        ("Current country", row.get("CurrentCountry", "")),
    ]
    return pd.DataFrame(fields, columns=["field", "value"])


def _quality_frame(data: CarDataBundle) -> pd.DataFrame:
    fueling = data.fueling.copy()
    maintenance = data.maintenance.copy()
    plan = data.plan.copy()
    return pd.DataFrame(
        [
            {"metric": "Fuel events missing odometer", "value": int(fueling.get("OdometerKM", pd.Series(dtype="float64")).isna().sum())},
            {"metric": "Fuel events missing price/liter", "value": int(fueling.get("PricePerLiter", pd.Series(dtype="float64")).isna().sum())},
            {"metric": "Maintenance events missing total cost", "value": int(maintenance.get("TotalCost", pd.Series(dtype="float64")).isna().sum())},
            {"metric": "Plan rows missing estimated cost", "value": int(plan.get("EstimatedCostLow", pd.Series(dtype="float64")).isna().sum() + plan.get("EstimatedCostHigh", pd.Series(dtype="float64")).isna().sum())},
        ]
    )


def _odometer_figure(data: CarDataBundle) -> go.Figure:
    frame = data.odometer.copy()
    fig = go.Figure()
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame = frame.sort_values("date")
        fig.add_trace(
            go.Scatter(
                x=frame["date"],
                y=frame["OdometerKM"],
                mode="lines+markers",
                name="Odometer",
                line={"color": PALETTE[0], "width": 3},
                marker={"size": 7, "color": PALETTE[3]},
            )
        )
    fig.update_xaxes(title_text="Date")
    fig.update_yaxes(title_text="Odometer (km)")
    return apply_dashboard_layout(fig, "Odometer timeline")


def _fueling_figure(data: CarDataBundle) -> go.Figure:
    frame = data.fueling.copy()
    fig = go.Figure()
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame = frame.sort_values("date")
        hover_data = pd.DataFrame(
            {
                "OdometerKM": pd.to_numeric(frame.get("OdometerKM", pd.Series(pd.NA, index=frame.index)), errors="coerce"),
                "PricePerLiter": pd.to_numeric(frame.get("PricePerLiter", pd.Series(pd.NA, index=frame.index)), errors="coerce"),
                "TotalCost": pd.to_numeric(frame.get("TotalCost", pd.Series(pd.NA, index=frame.index)), errors="coerce"),
            }
        )
        fig.add_trace(
            go.Bar(
                x=frame["date"],
                y=frame["Liters"],
                name="Liters",
                marker_color=PALETTE[1],
                opacity=0.62,
                width=3 * 24 * 60 * 60 * 1000,
                customdata=hover_data[["OdometerKM", "TotalCost", "PricePerLiter"]],
                hovertemplate="%{x|%Y-%m-%d}<br>%{y:.2f} L<br>%{customdata[1]:.2f} EUR<br>%{customdata[2]:.3f} EUR/L<br>%{customdata[0]:,.0f} km<extra></extra>",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=frame["date"],
                y=frame["TotalCost"],
                mode="lines+markers",
                name="Fuel cost (EUR)",
                line={"color": PALETTE[4], "width": 5},
                marker={"size": 10, "line": {"width": 1, "color": "white"}},
                yaxis="y2",
                hovertemplate="%{x|%Y-%m-%d}<br>%{y:.2f} EUR<extra></extra>",
            )
        )
        fig.update_layout(yaxis={"title": "Liters"}, yaxis2={"title": "EUR", "overlaying": "y", "side": "right"})
        fig.update_layout(bargap=0.72)
    fig.update_xaxes(title_text="Date")
    return apply_dashboard_layout(fig, "Fueling history")


def _maintenance_figure(data: CarDataBundle) -> go.Figure:
    frame = _maintenance_enriched_frame(data)
    fig = go.Figure()
    if not frame.empty:
        fig.add_trace(go.Bar(x=frame["date"], y=frame["TotalCost"], name="Maintenance cost", marker_color=PALETTE[5]))
    fig.update_xaxes(title_text="Date")
    fig.update_yaxes(title_text="EUR")
    return apply_dashboard_layout(fig, "Maintenance cost history")


def _compliance_figure(data: CarDataBundle) -> go.Figure:
    frame = data.compliance.copy()
    fig = go.Figure()
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame["days_to_due"] = (frame["date"].dt.normalize() - pd.Timestamp.now().normalize()).dt.days
        fig.add_trace(go.Bar(x=frame["ComplianceType"], y=frame["days_to_due"], marker_color=PALETTE[4], name="Days to due"))
    fig.update_xaxes(title_text="Compliance item")
    fig.update_yaxes(title_text="Days")
    return apply_dashboard_layout(fig, "Compliance horizon")


def _planning_figure(data: CarDataBundle) -> go.Figure:
    frame = data.plan.copy()
    fig = go.Figure()
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame = _safe_lookup_merge(frame, data.event_types, on="EventTypeKey", columns=["SubType"])
        counts = frame.groupby("Priority", as_index=False).size().rename(columns={"size": "count"})
        fig.add_trace(go.Bar(x=counts["Priority"], y=counts["count"], marker_color=PALETTE[2], name="Planned actions"))
    fig.update_xaxes(title_text="Priority")
    fig.update_yaxes(title_text="Count")
    return apply_dashboard_layout(fig, "Planning priority mix")


def _upcoming_actions_frame(data: CarDataBundle) -> pd.DataFrame:
    frame = data.plan.copy()
    if frame.empty:
        return pd.DataFrame()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame = _safe_lookup_merge(frame, data.event_types, on="EventTypeKey", columns=["EventType", "SubType"])
    frame = frame.sort_values("date")
    if "ForecastDueDate" in frame.columns:
        frame["ForecastDueDate"] = pd.to_datetime(frame["ForecastDueDate"], errors="coerce")
    return frame.loc[:, ["date", "ForecastDueDate", "EventType", "SubType", "Priority", "TriggerType", "TriggerOdometerKM", "ForecastOdometerKM", "Notes"]].head(24)


def _fueling_table(data: CarDataBundle) -> pd.DataFrame:
    frame = data.fueling.copy()
    if frame.empty:
        return frame
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    columns = ["date", "OdometerKM", "Liters", "TotalCost", "PricePerLiter", "StationBrand", "Notes"]
    return frame.reindex(columns=columns).sort_values("date", ascending=False)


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


def _maintenance_table(data: CarDataBundle) -> pd.DataFrame:
    frame = _maintenance_enriched_frame(data)
    if frame.empty:
        return frame
    return frame.loc[:, ["date", "SubType", "VendorName", "OdometerKM", "LaborCost", "PartsCost", "TotalCost", "Notes", "DocumentRef"]]


def _compliance_table(data: CarDataBundle) -> pd.DataFrame:
    frame = data.compliance.copy()
    if frame.empty:
        return frame
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame["days_to_due"] = (frame["date"].dt.normalize() - pd.Timestamp.now().normalize()).dt.days
    return frame.loc[:, ["date", "ComplianceType", "Status", "days_to_due", "Notes"]].sort_values("date")


def _todo_frame(data: CarDataBundle) -> pd.DataFrame:
    compliance = data.compliance.copy()
    plan = data.plan.copy()
    frames: list[pd.DataFrame] = []
    today = pd.Timestamp.now().normalize()

    if not compliance.empty:
        compliance["date"] = pd.to_datetime(compliance["date"], errors="coerce")
        compliance["task_name"] = compliance.get("ComplianceType", pd.Series(pd.NA, index=compliance.index)).astype("string")
        compliance["task_type"] = "Compliance"
        compliance["task_category"] = [
            normalize_task_category(compliance_type=value, notes=note)
            for value, note in zip(compliance.get("ComplianceType", pd.Series(pd.NA, index=compliance.index)), compliance.get("Notes", pd.Series(pd.NA, index=compliance.index)))
        ]
        compliance["due_date"] = compliance["date"]
        compliance["due_odometer"] = pd.NA
        compliance["forecast_due_date"] = pd.NaT
        compliance["forecast_odometer_km"] = pd.NA
        compliance["completed"] = compliance["completed"].astype("boolean") if "completed" in compliance.columns else False
        compliance["completed_date"] = pd.to_datetime(compliance.get("completed_date"), errors="coerce")
        compliance["completed_source"] = compliance.get("completed_source", pd.Series(pd.NA, index=compliance.index)).astype("string")
        compliance["completed_reference"] = compliance.get("completed_reference", pd.Series(pd.NA, index=compliance.index)).astype("string")
        compliance["clean_notes"] = [_clean_todo_note(note) for note in compliance.get("Notes", pd.Series(pd.NA, index=compliance.index))]
        for column in ("Priority", "Notes"):
            if column not in compliance.columns:
                compliance[column] = pd.NA
        frames.append(
            compliance.loc[
                :,
                [
                    "record_type",
                    "record_id",
                    "task_name",
                    "task_type",
                    "task_category",
                    "due_date",
                    "due_odometer",
                    "forecast_due_date",
                    "forecast_odometer_km",
                    "Priority",
                    "completed",
                    "completed_date",
                    "completed_source",
                    "completed_reference",
                    "clean_notes",
                ],
            ]
        )

    if not plan.empty:
        plan["date"] = pd.to_datetime(plan["date"], errors="coerce")
        plan["ForecastDueDate"] = pd.to_datetime(plan.get("ForecastDueDate"), errors="coerce")
        plan["ForecastOdometerKM"] = pd.to_numeric(plan.get("ForecastOdometerKM"), errors="coerce")
        plan["TriggerOdometerKM"] = pd.to_numeric(plan.get("TriggerOdometerKM"), errors="coerce")
        plan = _safe_lookup_merge(plan, data.event_types, on="EventTypeKey", columns=["EventType", "SubType"])
        plan["task_name"] = plan.get("SubType", pd.Series(pd.NA, index=plan.index)).fillna(plan.get("EventType", pd.Series(pd.NA, index=plan.index)))
        plan["task_type"] = "Planning"
        plan["task_category"] = [
            normalize_task_category(subtype=subtype, event_type=event_type, notes=note)
            for subtype, event_type, note in zip(plan.get("SubType", pd.Series(pd.NA, index=plan.index)), plan.get("EventType", pd.Series(pd.NA, index=plan.index)), plan.get("Notes", pd.Series(pd.NA, index=plan.index)))
        ]
        plan["forecast_due_date"] = plan.get("ForecastDueDate", pd.Series(pd.NaT, index=plan.index))
        plan["forecast_odometer_km"] = plan.get("ForecastOdometerKM", pd.Series(pd.NA, index=plan.index))
        plan["due_date"] = plan["forecast_due_date"].combine_first(plan["date"])
        plan["due_odometer"] = plan["forecast_odometer_km"].combine_first(plan.get("TriggerOdometerKM", pd.Series(pd.NA, index=plan.index)))
        plan["completed"] = plan["completed"].astype("boolean") if "completed" in plan.columns else False
        plan["completed_date"] = pd.to_datetime(plan.get("completed_date"), errors="coerce")
        plan["completed_source"] = plan.get("completed_source", pd.Series(pd.NA, index=plan.index)).astype("string")
        plan["completed_reference"] = plan.get("completed_reference", pd.Series(pd.NA, index=plan.index)).astype("string")
        plan["clean_notes"] = [_clean_todo_note(note) for note in plan.get("Notes", pd.Series(pd.NA, index=plan.index))]
        frames.append(
            plan.loc[
                :,
                [
                    "record_type",
                    "record_id",
                    "task_name",
                    "task_type",
                    "task_category",
                    "due_date",
                    "due_odometer",
                    "forecast_due_date",
                    "forecast_odometer_km",
                    "Priority",
                    "completed",
                    "completed_date",
                    "completed_source",
                    "completed_reference",
                    "clean_notes",
                ],
            ]
        )

    if not frames:
        return pd.DataFrame()
    todo = pd.concat(frames, ignore_index=True, sort=False)
    todo["due_date"] = pd.to_datetime(todo["due_date"], errors="coerce")
    todo["Priority"] = pd.to_numeric(todo.get("Priority"), errors="coerce")
    todo["completed"] = todo["completed"].fillna(False).astype(bool)
    todo["status"] = "Upcoming"
    todo.loc[todo["completed"], "status"] = "Completed"
    todo.loc[~todo["completed"] & todo["due_date"].notna() & (todo["due_date"].dt.normalize() < today), "status"] = "Overdue"
    todo.loc[~todo["completed"] & todo["due_date"].notna() & (todo["due_date"].dt.normalize() == today), "status"] = "Due today"
    todo.loc[~todo["completed"] & todo["due_date"].notna() & (todo["due_date"].dt.normalize() > today), "status"] = "Upcoming"
    return todo.sort_values(["completed", "due_date", "Priority", "task_name"], ascending=[True, True, True, True], na_position="last").reset_index(drop=True)


def _todo_summary_figure(todo: pd.DataFrame) -> go.Figure:
    fig = go.Figure()
    if not todo.empty:
        counts = todo.groupby("status", as_index=False).size().rename(columns={"size": "count"})
        fig.add_trace(go.Bar(x=counts["status"], y=counts["count"], marker_color=[PALETTE[4], PALETTE[1], PALETTE[2], PALETTE[0]][: len(counts)], name="Tasks"))
    fig.update_xaxes(title_text="Status")
    fig.update_yaxes(title_text="Tasks")
    return apply_dashboard_layout(fig, "ToDo status mix")


def should_enable_custom_subtype(selection: str) -> bool:
    return selection == "Custom subtype"


def should_enable_custom_vendor(selection: str) -> bool:
    return selection == "Custom vendor"


def resolve_subtype_value(selection: str, custom_value: str) -> str:
    return custom_value.strip() if should_enable_custom_subtype(selection) else selection.strip()


def resolve_vendor_value(selection: str, custom_value: str) -> str:
    return custom_value.strip() if should_enable_custom_vendor(selection) else selection.strip()
