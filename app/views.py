"""Private dashboard views built from the existing canonical datasets."""
from __future__ import annotations

from datetime import date
import json

import pandas as pd

from app import car_module as car, plots
from app.energy_periods import _build_period_frame, _period_bounds, _prepare_intraday_profiles
from config.settings import load_settings
from utils.car_data import load_car_data, load_current_tyres
from utils.contract_details import latest_contract_details
from utils.data_loader import (
    available_metric_specs, default_metric_column, load_electricity_bills_data,
    load_electricity_sharing_bills_data, load_energy_data, load_gas_advance_history,
    load_gas_bills_data, metric_unit,
)


def table(title, frame, limit=500):
    return {"title": title, "rows": json.loads(frame.head(limit).to_json(orient="records", date_format="iso")),
            "total": len(frame)}


def energy_kind(value):
    if value not in {"electricity", "gas"}:
        raise ValueError("Choose electricity or gas.")
    return value


def dates(query, key):
    return [date.fromisoformat(value) for value in query.getlist(key) if value][:6]


def date_window(query, values):
    start = pd.Timestamp(date.fromisoformat(query["start"])) if query.get("start") else None
    end = pd.Timestamp(date.fromisoformat(query["end"])) if query.get("end") else None
    if start is None:
        first = values.min().normalize()
        start = min(first, end) if end is not None else first
    if end is None:
        end = max(values.max().normalize(), start)
    if end < start:
        raise ValueError("The end date must follow the start date.")
    return start, end + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)


def status():
    settings = load_settings()
    meters = {}
    for kind in ("electricity", "gas"):
        frame = load_energy_data(kind)
        meters[kind] = {
            "records": len(frame),
            "from": frame.timestamp.min().strftime("%Y-%m-%d") if not frame.empty else None,
            "through": frame.timestamp.max().strftime("%Y-%m-%d") if not frame.empty else None,
            "configured": settings.has_leneda_live_sync(kind),
        }
    return {"meters": meters}


def energy(query):
    kind = energy_kind(query.get("kind", "electricity"))
    frame = load_energy_data(kind)
    metrics = {spec.column: spec.label for spec in available_metric_specs(frame, kind)}
    metric = query.get("metric") or default_metric_column(frame, kind)
    if metrics and metric not in metrics:
        raise ValueError("Choose a metric available for this meter.")
    result = {"figures": [], "metrics": metrics, "metric": metric}
    if frame.empty:
        return {**result, "message": "No meter readings. Configure Leneda or add existing meter data, then refresh."}

    mode = query.get("view", "overview")
    resolution = "hour" if query.get("resolution") == "hour" else "15min"
    plot = "Thin bar plot" if query.get("style") == "bar" else "Line plot"
    start, end = date_window(query, frame.timestamp)
    if mode == "overview":
        readings = plots._slice_window(plots._prepared(kind), start, end)
        values = pd.to_numeric(readings.get(metric, pd.Series(dtype=float)), errors="coerce")
        values = values.replace([float("inf"), float("-inf")], float("nan")).dropna()
        if not values.empty:
            result["reading_summary"] = {
                "count": len(values), "average": float(values.mean()),
                "peak": float(values.max()), "unit": metric_unit(metric),
            }
        window = (start, end) if query.get("start") or query.get("end") else None
        result["figures"] = [
            plots.build_time_series_figure(frame, kind, start, end, plot_type=plot, metric_column=metric),
            plots.build_overview_figure(frame, kind, metric_column=metric, window=window),
            plots.build_monthly_bill_vs_consumption(frame, kind, window=window),
        ]
        if not any(figure.data for figure in result["figures"]):
            result["message"] = "No readings or bills in this date range."
    elif mode == "comparison":
        period = query.get("period", "month")
        if period not in {"day", "week", "month", "year"}:
            raise ValueError("Choose day, week, month, or year.")
        anchors = dates(query, "anchor") or [frame.timestamp.max().date()]
        bounds = [(anchor, *_period_bounds(anchor, period)) for anchor in dict.fromkeys(anchors)]
        periods = [(f"{period.title()} of {anchor}", _build_period_frame(frame, first, last, period, kind, resolution, metric))
                   for anchor, first, last in bounds]
        result["figures"] = [plots.build_period_comparison_figure(periods, kind, plot_type=plot,
                                                                 intraday_resolution=resolution, metric_column=metric)]
    elif mode == "intraday":
        anchors = dates(query, "anchor") or [frame.timestamp.max().date()]
        summary = {"mean": "Average selected days", "median": "Median profile", "sum": "Cumulative profile"}.get(
            query.get("summary"), "Overlay selected days")
        profiles = _prepare_intraday_profiles(frame, energy_type=kind, selected_days=anchors,
                                              resolution=resolution, summary_mode=summary, metric_column=metric)
        result["figures"] = [plots.build_intraday_breakdown_figure(
            profiles, energy_type=kind, resolution=resolution, title=f"{kind.title()} day profile",
            plot_type=plot, metric_column=metric)]
    elif mode == "heatmaps":
        aggregation = query.get("aggregate", "mean")
        if aggregation not in {"mean", "median", "sum", "max", "min"}:
            raise ValueError("Choose a supported aggregation.")
        selected = frame.loc[frame.timestamp.between(start, end)]
        result["figures"] = [
            plots.build_intraday_weekday_heatmap(selected, energy_type=kind, resolution=resolution, aggregation=aggregation, measure=metric),
            plots.build_day_month_heatmap(selected, energy_type=kind, aggregation=aggregation, measure=metric),
            plots.build_month_year_heatmap(selected, energy_type=kind, aggregation=aggregation, measure=metric),
        ]
        if kind == "electricity":
            exceedance = query.get("exceedance", "count")
            if exceedance not in {"count", "average_magnitude", "share"}:
                raise ValueError("Choose a supported exceedance measure.")
            result["figures"].append(plots.build_electricity_exceedance_heatmap(selected, resolution=resolution, metric=exceedance))
    else:
        raise ValueError("Choose a supported energy view.")
    return result


def contract_table(frame, kind):
    details = latest_contract_details(frame, kind)
    return table(f"{kind.title()} contract", pd.DataFrame(details["fields"], columns=["Field", "Value"]))


def bill_frames(kind):
    if kind == "electricity":
        return {"Supplier invoices": load_electricity_bills_data(),
                "Sharing invoices": load_electricity_sharing_bills_data()}
    return {"Gas invoices": load_gas_bills_data(), "Gas tariff history": load_gas_advance_history()}


def bills(query):
    kind = energy_kind(query.get("kind", "electricity"))
    frames = bill_frames(kind)
    result = {"figures": [], "tables": []}
    if kind == "electricity":
        supplier, sharing = frames.values()
        if supplier.empty and sharing.empty:
            return {**result, "message": "No electricity invoices yet."}
        all_dates = pd.concat([frame.period_end for frame in (supplier, sharing) if not frame.empty])
        start, end = date_window(query, all_dates)
        if not supplier.empty:
            supplier = supplier.loc[supplier.period_end.between(start, end)]
        if not sharing.empty:
            sharing = sharing.loc[sharing.period_end.between(start, end)]
        result["tables"] = [
            table("Monthly costs", plots.build_combined_electricity_bill_table(supplier, sharing)),
            table("Monthly consumption", plots.build_combined_electricity_consumption_table(supplier, sharing)),
            table("Unit price", plots.build_combined_electricity_unit_price_table(supplier, sharing)),
            table("All-in unit price", plots.build_combined_electricity_all_in_table(supplier, sharing)),
            table("Supplier reconciliation", plots.build_supplier_invoice_reconciliation_table(supplier)),
            contract_table(supplier, kind), table("Supplier invoices", supplier), table("Sharing invoices", sharing),
        ]
        result["figures"] = [builder(supplier, sharing) for builder in (
            plots.build_combined_electricity_bill_figure, plots.build_combined_electricity_consumption_figure,
            plots.build_combined_electricity_bill_vs_consumption_figure, plots.build_combined_electricity_unit_price_figure,
            plots.build_combined_electricity_all_in_figure)]
        if not supplier.empty:
            result["figures"] += [builder(supplier) for builder in (
                plots.build_bills_decomposition_figure, plots.build_exceedance_unit_price_plot,
                plots.build_bills_share_figure, plots.build_bills_energy_network_tax_share_figure,
                plots.build_bills_missingness_figure, plots.build_bills_field_availability_figure)]
        if not sharing.empty:
            result["figures"] += [builder(sharing) for builder in (
                plots.build_sharing_bill_decomposition, plots.build_sharing_unit_price_plot, plots.build_sharing_savings_plot)]
    else:
        invoices, tariffs = frames.values()
        if not invoices.empty:
            start, end = date_window(query, invoices.period_end)
            invoices = invoices.loc[invoices.period_end.between(start, end)]
            annual = invoices.loc[invoices.invoice_kind.eq("annual_settlement")]
            monthly = invoices.loc[invoices.invoice_kind.eq("monthly_advance")]
            for frame, field, title, unit in (
                (annual, "gaz_ttc", "Annual gas settlement", "EUR"),
                (annual, "avances_facturees_ttc", "Annual advances credited", "EUR"),
                (annual, "total_consumption_m3", "Annual gas consumption", "m³"),
                (monthly, "monthly_advance_ttc", "Monthly gas advances", "EUR"),
            ):
                if field in frame and not frame.empty:
                    result["figures"].append(plots.build_bills_total_figure(frame, field, title, unit, "#1f6e68"))
            if not annual.empty:
                result["figures"] += [plots.build_gas_advance_tariff_plot(annual), plots.build_gas_bills_decomposition_figure(annual)]
            result["figures"] += [plots.build_gas_missingness_figure(invoices), plots.build_gas_field_availability_figure(invoices)]
        result["tables"] = [contract_table(invoices, kind), table("Gas invoices", invoices), table("Gas tariff history", tariffs)]
        if invoices.empty and tariffs.empty:
            result["message"] = "No gas invoices in this period."
    return result


def vehicle(query):
    data = load_car_data()
    mode = query.get("view", "overview")
    if mode == "overview":
        tyres = load_current_tyres()
        empty = all(frame.empty for frame in (data.vehicle, data.fueling, data.maintenance, data.odometer, data.plan))
        return {"message": "No vehicle records yet." if empty else "",
                "metrics": dict(car._car_kpis(data)), "figures": [car._odometer_figure(data), car._compliance_figure(data)],
                "tables": [table("Vehicle profile", car._vehicle_profile_frame(data)),
                           table("Tyre details", pd.DataFrame(list(tyres.items()), columns=["Field", "Value"])),
                           table("Upcoming actions", car._upcoming_actions_frame(data)),
                           table("Compliance", car._compliance_table(data)), table("Record quality", car._quality_frame(data))]}
    if mode == "fueling":
        return {"figures": [car._fueling_figure(data)], "tables": [table("Fueling entries", car._fueling_table(data))]}
    if mode == "maintenance":
        return {"figures": [car._maintenance_figure(data)],
                "tables": [table("Maintenance entries", car._maintenance_table(data)),
                           table("Maintenance items", car._maintenance_items_frame(data))]}
    if mode == "tasks":
        todo = car._todo_frame(data)
        return {"figures": [car._todo_summary_figure(todo), car._planning_figure(data)],
                "tasks": table("Vehicle tasks", todo)["rows"]}
    raise ValueError("Choose a supported vehicle view.")
