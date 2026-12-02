"""Private dashboard views built from the existing canonical datasets."""
from __future__ import annotations

from app import car_module as car, consumption, milestones, plots
from config.settings import load_settings
from utils.car_data import load_car_data, load_current_tyres, load_recorded_parts
from utils.contract_details import latest_contract_details
from utils.data_loader import (
    load_electricity_bills_data,
    load_electricity_sharing_bills_data, load_energy_data, load_gas_advance_history,
    load_gas_bills_data,
)


def energy_kind(value):
    if value not in {"electricity", "gas"}:
        raise ValueError("Choose electricity or gas.")
    return value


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
    supplier = load_electricity_bills_data() if kind == "electricity" else load_gas_bills_data()
    changes = milestones.supplier_milestones(supplier, milestones.local_milestones(kind))
    return consumption_view(kind, changes)


def consumption_view(kind, changes):
    return {**consumption.summarize(load_energy_data(kind), kind, changes), "timezone": load_settings().timezone}


def bill_frames(kind):
    if kind == "electricity":
        return {"Supplier invoices": load_electricity_bills_data(),
                "Sharing invoices": load_electricity_sharing_bills_data()}
    return {"Gas invoices": load_gas_bills_data(), "Gas tariff history": load_gas_advance_history()}


def described(figure, glossary):
    figure.update_layout(meta={**(figure.layout.meta or {}), "glossary": glossary})
    return figure


def bill_charts(frames, *specs):
    return [described(builder(*frames), glossary) for builder, glossary in specs]


def contract_summary(frame, kind, label):
    details = latest_contract_details(frame, kind)
    fields = dict(details["fields"])
    identifiers = [(name, fields[name]) for name in (
        "Contract number", "Customer account", "Customer number", "POD",
        "Installation number", "Meter number",
    ) if name in fields][:2]
    if kind == "sharing" and not identifiers and details["invoice"]:
        identifiers = [("Latest invoice", details["invoice"])]
    if not identifiers and "Provider" not in fields:
        return None
    return {"label": label, "provider": fields.get("Provider"), "identifiers": identifiers}


def bills(query):
    kind = energy_kind(query.get("kind", "electricity"))
    frames = bill_frames(kind)
    if kind == "electricity":
        supplier, sharing = frames.values()
        contracts = [contract_summary(supplier, kind, "Electricity supplier"),
                     contract_summary(sharing, "sharing", "Energy sharing")]
        figures = bill_charts((supplier, sharing),
            (plots.build_combined_electricity_consumption_figure, "Supplier and shared kWh are the billed portions. Total adds both. Dashed lines show annual household benchmarks divided by 12."),
            (plots.build_combined_electricity_unit_price_figure, "Supplier and sharing show the energy charge per kWh before tax and fees. The weighted average gives each rate a share based on billed kWh."),
            (plots.build_combined_electricity_all_in_figure, "Invoice amount divided by billed kWh. Includes taxes, fees and adjustments. The combined line uses both invoices."),
        ) if not (supplier.empty and sharing.empty) else []
        if not supplier.empty:
            figures += bill_charts((supplier,),
                (plots.build_bills_decomposition_figure, "Breakdown of supplier charges, including energy, network, metering, taxes and credits."),
                (plots.build_exceedance_unit_price_plot, "Price charged per kWh of billed electricity above the 3 kW threshold. Observed prices come from invoices. Schedule prices fill gaps where an invoice has no observed rate."),
                (plots.build_bills_share_figure, "Each series shows a supplier charge as a percentage of the invoice amount."),
                (plots.build_bills_energy_network_tax_share_figure, "Share of the invoice attributable to energy, network charges and tax."),
            )
        if not sharing.empty:
            figures += bill_charts((sharing,),
                (plots.build_sharing_bill_decomposition, "Shared energy is the energy charge. Service fee is the fee for arranging the sharing."),
                (plots.build_sharing_unit_price_plot, "Energy and service rates are divided by shared kWh. All-in includes the entire sharing invoice."),
                (plots.build_sharing_savings_plot, "Estimated supplier energy charge for the same shared kWh, compared with the sharing invoice. Margin is the difference."),
            )
    else:
        invoices, _ = frames.values()
        contracts = [contract_summary(invoices, kind, "Gas supply")]
        figures = []
        if not invoices.empty:
            annual = invoices.loc[invoices.invoice_kind.eq("annual_settlement")]
            monthly = invoices.loc[invoices.invoice_kind.eq("monthly_advance")]
            for frame, field, title, unit, glossary in (
                (annual, "gaz_ttc", "Annual gas settlement", "EUR", "Gas charge including tax for the annual billing period."),
                (annual, "avances_facturees_ttc", "Annual advances credited", "EUR", "Advance payments credited on the annual settlement."),
                (annual, "total_consumption_m3", "Annual gas consumption", "m³", "Gas volume in cubic metres billed for the annual period."),
                (monthly, "monthly_advance_ttc", "Monthly gas advances", "EUR", "Estimated instalments billed before the annual reconciliation."),
            ):
                if field in frame and not frame.empty:
                    figures.append(described(plots.build_bills_total_figure(frame, field, title, unit, "#1f6e68"), glossary))
            if not annual.empty:
                figures += bill_charts((annual,),
                    (plots.build_gas_advance_tariff_plot, "Gas unit rates and recurring charges recorded on annual invoices."),
                    (plots.build_gas_bills_decomposition_figure, "Invoice components including gas, advances and the remaining settlement."),
                )
    changes = milestones.supplier_milestones(next(iter(frames.values())), milestones.local_milestones(kind))
    for figure in figures:
        milestones.annotate(figure, changes, active_at_start=True, date_axis=True)
    return {"figures": figures, "contracts": [contract for contract in contracts if contract],
            "supplierTimeline": changes,
            "message": "" if figures else f"No {kind} invoices yet."}


def utilities(query):
    billing = bills(query)
    kind = energy_kind(query.get("kind", "electricity"))
    return {"consumption": consumption_view(kind, billing.pop("supplierTimeline")), **billing}


def vehicle(query):
    data = load_car_data()
    mode = query.get("view", "overview")
    if mode not in {"overview", "fueling", "maintenance", "tasks"}:
        raise ValueError("Choose a supported vehicle view.")
    figures = bill_charts((data,),
            (car._odometer_figure, "Mileage recorded on the odometer. Each date shows the reading logged for that visit."),
            (car._fueling_figure, "Choose litres bought, the amount paid or the price per litre. Each bar represents one refueling."),
            (car._maintenance_figure, "Monthly sum of recorded service and repair costs since purchase."),
    )
    milestones.annotate(figures[0], milestones.local_milestones("vehicle"), include_earlier=True, date_axis=True)
    return {
        "metrics": car.vehicle_metrics(data),
        "figures": figures,
        "tasks": car.vehicle_tasks(data),
        "parts": car.vehicle_parts(load_current_tyres(), load_recorded_parts()),
    }
