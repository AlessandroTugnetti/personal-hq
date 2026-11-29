from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from config.settings import load_settings
from utils.data_loader import load_electricity_bills_data
from utils.file_utils import get_logger
from utils.plot_utils import PALETTE, apply_dashboard_layout, apply_dual_axis_alignment


HOUSEHOLD_BENCHMARKS_ANNUAL = {
    "1 person benchmark": 1927.0,
    "2 persons benchmark": 3095.0,
    "3 persons benchmark": 4255.0,
    "4 persons benchmark": 4725.0,
    "4+ persons benchmark": 5194.0,
}
_FIGURE_CACHE: dict[tuple, go.Figure] = {}


def clear_figure_cache() -> None:
    _FIGURE_CACHE.clear()


def _perf_logger():
    settings = load_settings()
    return get_logger("performance", settings.paths.logs_dir)


def _figure_from_cache(cache_key: tuple, builder):
    cached = _FIGURE_CACHE.get(cache_key)
    if cached is not None:
        _perf_logger().info("figure cache hit | %s", cache_key[0] if cache_key else "figure")
        return go.Figure(cached)
    figure = builder()
    _FIGURE_CACHE[cache_key] = go.Figure(figure)
    return figure


def get_intraday_axis_config(resolution: str, figure_width: int = 1200) -> dict[str, list[object]]:
    if resolution == "15min":
        tick_step = 4 if figure_width >= 1000 else 8
        labels = [f"{hour:02d}:{minute:02d}" for hour in range(24) for minute in (0, 15, 30, 45)]
    else:
        tick_step = 1 if figure_width >= 1000 else 2
        labels = [f"{hour:02d}:00" for hour in range(24)]
    tickvals = list(range(0, len(labels), tick_step))
    ticktext = [labels[index] for index in tickvals]
    return {"all_labels": labels, "tickvals": tickvals, "ticktext": ticktext}


def build_intraday_slot_labels(resolution: str) -> list[str]:
    return list(get_intraday_axis_config(resolution)["all_labels"])


def map_slot_index_to_time_label(slot_index: object, resolution: str) -> str:
    labels = build_intraday_slot_labels(resolution)
    numeric = pd.to_numeric(pd.Series([slot_index]), errors="coerce").iloc[0]
    if pd.isna(numeric):
        return ""
    bounded_index = int(np.clip(round(float(numeric)), 0, len(labels) - 1))
    return labels[bounded_index]


def _bills_signature(dataframe: pd.DataFrame) -> tuple:
    # Include values and selection, even when filtered frames share file metadata.
    return (tuple(dataframe.columns), tuple(pd.util.hash_pandas_object(dataframe, index=True)))


def _prepare_bills_frame(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return pd.DataFrame()
    frame = dataframe.copy()
    for column in (
        "timestamp",
        "invoice_date",
        "period_start",
        "period_end",
    ):
        if column in frame.columns:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    numeric_columns = [
        "total_bill_eur",
        "consumption_kwh",
        "all_in_eur_per_kwh",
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
        "benchmark_1_person",
        "benchmark_2_persons",
        "benchmark_3_persons",
        "benchmark_4_persons",
        "benchmark_4plus_persons",
        "gaz_htva",
        "gaz_tva",
        "gaz_ttc",
        "avances_facturees_htva",
        "avances_facturees_tva",
        "avances_facturees_ttc",
        "balance_ttc",
        "advance_tariff_eur_per_m3_htva",
        "monthly_advance_htva",
        "monthly_advance_tva",
        "monthly_advance_ttc",
        "total_consumption_m3",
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
    for column in numeric_columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if {"energy_amount_eur", "network_volumetric_eur", "fixed_3kw_eur", "meter_rent_eur", "exceedance_eur", "compensation_fund_eur", "electricity_tax_eur", "total_bill_eur"}.issubset(frame.columns):
        frame["energy_share_of_bill"] = frame["energy_amount_eur"] / frame["total_bill_eur"]
        frame["network_share_of_bill"] = (frame["network_volumetric_eur"] + frame["fixed_3kw_eur"] + frame["meter_rent_eur"]) / frame["total_bill_eur"]
        frame["exceedance_share_of_bill"] = frame["exceedance_eur"] / frame["total_bill_eur"]
        frame["fixed_charge_share_of_bill"] = frame["fixed_3kw_eur"] / frame["total_bill_eur"]
        frame["taxes_net_share_of_bill"] = (frame["compensation_fund_eur"] + frame["electricity_tax_eur"]) / frame["total_bill_eur"]
    if "total_bill_eur" in frame.columns:
        frame["month_over_month_bill_change"] = frame["total_bill_eur"].pct_change(fill_method=None) * 100.0
        frame["year_over_year_bill_change"] = frame["total_bill_eur"].pct_change(12, fill_method=None) * 100.0
    if "consumption_kwh" in frame.columns:
        frame["month_over_month_consumption_change"] = frame["consumption_kwh"].pct_change(fill_method=None) * 100.0
    for column in ("exceedance_unit_price_source", "exceedance_eur_source"):
        if column in frame.columns:
            frame[column] = frame[column].astype("string")
    if "month" not in frame.columns:
        frame["month"] = frame["period_end"].dt.strftime("%Y-%m")
    return frame.sort_values("period_end").reset_index(drop=True)


def build_bills_total_figure(dataframe: pd.DataFrame, y_column: str, title: str, y_title: str, color: str) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("bills_total", _bills_signature(prepared), y_column, title)

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, title)
        values = prepared[y_column]
        if values.count() == 1:
            fig.add_trace(go.Bar(x=prepared["period_end"], y=values, name=title, marker_color=color))
        else:
            fig.add_trace(go.Scatter(x=prepared["period_end"], y=values, mode="lines", name=title, line={"color": color, "width": 3}))
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text=y_title)
        return apply_dashboard_layout(fig, title)

    return _figure_from_cache(cache_key, _builder)


def build_bills_decomposition_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    columns = [
        ("energy_amount_eur", "Energy amount", "#1f3a93"),
        ("network_volumetric_eur", "Network volumetric", "#2b9348"),
        ("exceedance_eur", "Exceedance surcharge", "#d62828"),
        ("fixed_3kw_eur", "Fixed network charge", "#6a4c93"),
        ("meter_rent_eur", "Meter rental", "#8c564b"),
        ("compensation_fund_eur", "Compensation fund", "#118ab2"),
        ("electricity_tax_eur", "Electricity tax", "#f4b400"),
        ("prime_energy_eur", "Prime energy", "#ff7f11"),
        ("bonification_eur", "Bonification", "#b5179e"),
    ]
    cache_key = ("bills_decomposition", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Bill decomposition")
        for column, label, color in columns:
            if column in prepared.columns:
                fig.add_trace(go.Bar(x=prepared["period_end"], y=prepared[column], name=label, marker_color=color))
        fig.update_layout(barmode="stack")
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="EUR")
        return apply_dashboard_layout(fig, "Bill decomposition")

    return _figure_from_cache(cache_key, _builder)


def _monthly_series(dataframe: pd.DataFrame, value_column: str, output_column: str) -> pd.DataFrame:
    prepared = _prepare_bills_frame(dataframe)
    if prepared.empty or value_column not in prepared.columns:
        return pd.DataFrame(columns=["period_end", output_column])
    frame = prepared.loc[prepared["period_end"].notna()].copy()
    if frame.empty:
        return pd.DataFrame(columns=["period_end", output_column])
    frame["period_end"] = frame["period_end"].dt.to_period("M").dt.to_timestamp("M")
    frame[output_column] = pd.to_numeric(frame[value_column], errors="coerce")
    return frame.groupby("period_end", as_index=False)[output_column].sum(min_count=1)


def _monthly_supplier_billable_kwh(dataframe: pd.DataFrame) -> pd.DataFrame:
    prepared = _prepare_bills_frame(dataframe)
    if prepared.empty or "period_end" not in prepared.columns:
        return pd.DataFrame(columns=["period_end", "supplier_billable_kwh"])
    frame = prepared.loc[prepared["period_end"].notna()].copy()
    frame["period_end"] = frame["period_end"].dt.to_period("M").dt.to_timestamp("M")
    consumption = pd.to_numeric(frame.get("consumption_kwh"), errors="coerce")
    frame["supplier_billable_kwh"] = consumption
    return frame.groupby("period_end", as_index=False)["supplier_billable_kwh"].sum(min_count=1)


def _monthly_weighted_unit_price(
    dataframe: pd.DataFrame,
    *,
    unit_price_column: str,
    quantity_column: str,
    output_column: str,
    prices_may_be_cents: bool = False,
) -> pd.DataFrame:
    prepared = _prepare_bills_frame(dataframe)
    if prepared.empty or unit_price_column not in prepared.columns or quantity_column not in prepared.columns:
        return pd.DataFrame(columns=["period_end", output_column])
    frame = prepared.loc[prepared["period_end"].notna()].copy()
    if frame.empty:
        return pd.DataFrame(columns=["period_end", output_column])
    frame["period_end"] = frame["period_end"].dt.to_period("M").dt.to_timestamp("M")
    frame["_unit_price"] = pd.to_numeric(frame[unit_price_column], errors="coerce")
    if prices_may_be_cents:
        frame["_unit_price"] = frame["_unit_price"].where(
            frame["_unit_price"].abs() <= 1,
            frame["_unit_price"] * 0.01,
        )
    frame["_quantity"] = pd.to_numeric(frame[quantity_column], errors="coerce")
    frame = frame.loc[frame["_unit_price"].notna() & frame["_quantity"].notna() & frame["_quantity"].gt(0)].copy()
    if frame.empty:
        return pd.DataFrame(columns=["period_end", output_column])
    frame["_weighted_value"] = frame["_unit_price"] * frame["_quantity"]
    grouped = frame.groupby("period_end", as_index=False)[["_weighted_value", "_quantity"]].sum(min_count=1)
    grouped = grouped.rename(columns={"_weighted_value": "weighted_value", "_quantity": "quantity"})
    grouped[output_column] = grouped["weighted_value"] / grouped["quantity"].replace(0, np.nan)
    return grouped.loc[:, ["period_end", output_column]]


def _monthly_supplier_energy_tariff(dataframe: pd.DataFrame) -> pd.DataFrame:
    prepared = _prepare_bills_frame(dataframe)
    if prepared.empty or "period_end" not in prepared.columns or "consumption_kwh" not in prepared.columns:
        return pd.DataFrame(columns=["period_end", "supplier_energy_tariff_eur_per_kwh"])
    frame = prepared.loc[prepared["period_end"].notna()].copy()
    if frame.empty:
        return pd.DataFrame(columns=["period_end", "supplier_energy_tariff_eur_per_kwh"])
    frame["period_end"] = frame["period_end"].dt.to_period("M").dt.to_timestamp("M")
    columns = frame.reindex(columns=["consumption_kwh", "energie_consommation_jour_quantity",
                                     "energie_consommation_jour_unit_price", "energy_amount_eur"]).apply(
        pd.to_numeric, errors="coerce")
    line_quantity = columns["energie_consommation_jour_quantity"].where(lambda values: values.gt(0))
    printed_tariff = columns["energie_consommation_jour_unit_price"]
    printed_tariff = printed_tariff.where(printed_tariff.abs().le(1), printed_tariff * 0.01)
    derived_tariff = columns["energy_amount_eur"] / line_quantity
    frame["_unit_price"] = derived_tariff.fillna(printed_tariff)
    frame["_quantity"] = columns["consumption_kwh"]
    frame = frame.loc[frame["_unit_price"].notna() & frame["_quantity"].notna() & frame["_quantity"].gt(0)].copy()
    if frame.empty:
        return pd.DataFrame(columns=["period_end", "supplier_energy_tariff_eur_per_kwh"])
    frame["_weighted_value"] = frame["_unit_price"] * frame["_quantity"]
    grouped = frame.groupby("period_end", as_index=False)[["_weighted_value", "_quantity"]].sum(min_count=1)
    grouped["supplier_energy_tariff_eur_per_kwh"] = grouped["_weighted_value"] / grouped["_quantity"].replace(0, np.nan)
    return grouped.loc[:, ["period_end", "supplier_energy_tariff_eur_per_kwh"]]


def _monthly_supplier_energy_tariff_incl_vat(dataframe: pd.DataFrame) -> pd.DataFrame:
    tariff = _monthly_supplier_energy_tariff(dataframe)
    prepared = _prepare_bills_frame(dataframe)
    required = {"period_end", "total_htva_eur", "tva_eur"}
    if tariff.empty or prepared.empty or not required.issubset(prepared.columns):
        return pd.DataFrame(columns=["period_end", "supplier_energy_tariff_ttc_eur_per_kwh"])

    vat = prepared.loc[prepared["period_end"].notna()].copy()
    vat["period_end"] = vat["period_end"].dt.to_period("M").dt.to_timestamp("M")
    vat["total_htva_eur"] = pd.to_numeric(vat["total_htva_eur"], errors="coerce")
    vat["tva_eur"] = pd.to_numeric(vat["tva_eur"], errors="coerce")
    vat = vat.groupby("period_end", as_index=False)[["total_htva_eur", "tva_eur"]].sum(min_count=1)
    vat["vat_multiplier"] = 1 + vat["tva_eur"] / vat["total_htva_eur"].replace(0, np.nan)

    result = tariff.merge(vat.loc[:, ["period_end", "vat_multiplier"]], on="period_end", how="left")
    result["supplier_energy_tariff_ttc_eur_per_kwh"] = (
        result["supplier_energy_tariff_eur_per_kwh"] * result["vat_multiplier"]
    )
    return result.loc[:, ["period_end", "supplier_energy_tariff_ttc_eur_per_kwh"]]


def _combined_electricity_monthly_frame(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> pd.DataFrame:
    supplier_bill = _monthly_series(electricity_bills, "total_bill_eur", "supplier_bill_eur")
    supplier_consumption = _monthly_series(electricity_bills, "consumption_kwh", "supplier_consumption_kwh")
    supplier_billable = _monthly_supplier_billable_kwh(electricity_bills)
    supplier_energy_tariff = _monthly_supplier_energy_tariff(electricity_bills)
    supplier_network_tariff = _monthly_weighted_unit_price(
        electricity_bills,
        unit_price_column="network_volumetric_unit_price",
        quantity_column="network_volumetric_quantity",
        output_column="supplier_network_tariff_eur_per_kwh",
        prices_may_be_cents=True,
    )
    sharing_bill = _monthly_series(sharing_bills, "total_bill_eur", "sharing_bill_eur")
    sharing_consumption = _monthly_series(sharing_bills, "shared_consumption_kwh", "sharing_consumption_kwh")
    sharing_tariff = _monthly_weighted_unit_price(
        sharing_bills,
        unit_price_column="energy_unit_price_eur_per_kwh",
        quantity_column="shared_consumption_kwh",
        output_column="sharing_tariff_eur_per_kwh",
    )
    frames = [
        supplier_bill,
        supplier_consumption,
        supplier_billable,
        supplier_energy_tariff,
        supplier_network_tariff,
        sharing_bill,
        sharing_consumption,
        sharing_tariff,
    ]
    combined = pd.DataFrame(columns=["period_end"])
    for frame in frames:
        combined = pd.merge(combined, frame, on="period_end", how="outer")
    if combined.empty:
        return pd.DataFrame(
            columns=[
                "month",
                "period_end",
                "supplier_bill_eur",
                "sharing_bill_eur",
                "total_electricity_bill_eur",
                "supplier_consumption_kwh",
                "supplier_billable_kwh",
                "sharing_consumption_kwh",
                "total_consumption_kwh",
                "total_billable_kwh",
                "supplier_usage_share",
                "sharing_usage_share",
                "supplier_energy_tariff_eur_per_kwh",
                "supplier_network_tariff_eur_per_kwh",
                "sharing_tariff_eur_per_kwh",
                "weighted_energy_tariff_eur_per_kwh",
                "supplier_all_in_eur_per_kwh",
                "sharing_all_in_eur_per_kwh",
                "total_all_in_eur_per_kwh",
            ]
        )
    combined = combined.sort_values("period_end").reset_index(drop=True)
    combined["total_electricity_bill_eur"] = combined[["supplier_bill_eur", "sharing_bill_eur"]].sum(axis=1, min_count=1)
    combined["total_consumption_kwh"] = combined[["supplier_consumption_kwh", "sharing_consumption_kwh"]].sum(axis=1, min_count=1)
    combined["total_billable_kwh"] = combined[["supplier_billable_kwh", "sharing_consumption_kwh"]].sum(axis=1, min_count=1)
    for output_column, bill_column, consumption_column in [
        ("supplier_all_in_eur_per_kwh", "supplier_bill_eur", "supplier_billable_kwh"),
        ("sharing_all_in_eur_per_kwh", "sharing_bill_eur", "sharing_consumption_kwh"),
    ]:
        denominator = pd.to_numeric(combined[consumption_column], errors="coerce").replace(0, np.nan)
        combined[output_column] = pd.to_numeric(combined[bill_column], errors="coerce") / denominator
    usage_denominator = pd.to_numeric(combined["total_consumption_kwh"], errors="coerce").replace(0, np.nan)
    combined["supplier_usage_share"] = pd.to_numeric(combined["supplier_consumption_kwh"], errors="coerce") / usage_denominator
    combined["sharing_usage_share"] = pd.to_numeric(combined["sharing_consumption_kwh"], errors="coerce") / usage_denominator
    combined["total_all_in_eur_per_kwh"] = combined["total_electricity_bill_eur"] / usage_denominator
    used_without_rate = (
        (combined["supplier_consumption_kwh"].gt(0) & combined["supplier_energy_tariff_eur_per_kwh"].isna())
        | (combined["sharing_consumption_kwh"].gt(0) & combined["sharing_tariff_eur_per_kwh"].isna())
    )
    supplier_charge = combined["supplier_usage_share"] * combined["supplier_energy_tariff_eur_per_kwh"]
    sharing_charge = combined["sharing_usage_share"] * combined["sharing_tariff_eur_per_kwh"]
    combined["weighted_energy_tariff_eur_per_kwh"] = (
        pd.concat([supplier_charge, sharing_charge], axis=1).sum(axis=1, min_count=1).mask(used_without_rate)
    )
    combined["month"] = combined["period_end"].dt.strftime("%Y-%m")
    return combined


def build_combined_electricity_bill_figure(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> go.Figure:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    signature = (_bills_signature(electricity_bills), _bills_signature(sharing_bills))
    cache_key = ("combined_electricity_bills", signature)

    def _builder():
        fig = go.Figure()
        if combined.empty:
            return apply_dashboard_layout(fig, "Electricity Bills: Supplier, Sharing, Total")
        fig.add_trace(
            go.Scatter(
                x=combined["period_end"],
                y=combined["supplier_bill_eur"],
                mode="lines+markers",
                name="Electricity supplier",
                line={"color": "#1f3a93", "width": 3},
                marker={"size": 7},
            )
        )
        fig.add_trace(
            go.Scatter(
                x=combined["period_end"],
                y=combined["sharing_bill_eur"],
                mode="lines+markers",
                name="Sharing",
                line={"color": "#2b9348", "width": 3},
                marker={"size": 7},
            )
        )
        fig.add_trace(
            go.Scatter(
                x=combined["period_end"],
                y=combined["total_electricity_bill_eur"],
                mode="lines+markers",
                name="Total electricity + sharing",
                line={"color": "#d62828", "width": 4},
                marker={"size": 8},
            )
        )
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="EUR")
        return apply_dashboard_layout(fig, "Electricity Bills: Supplier, Sharing, Total")

    return _figure_from_cache(cache_key, _builder)


def build_combined_electricity_bill_table(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> pd.DataFrame:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    if combined.empty:
        return combined
    return combined.loc[:, ["month", "period_end", "supplier_bill_eur", "sharing_bill_eur", "total_electricity_bill_eur"]]


def build_combined_electricity_consumption_figure(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> go.Figure:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    signature = (_bills_signature(electricity_bills), _bills_signature(sharing_bills))
    cache_key = ("combined_electricity_consumption", signature)

    def _builder():
        fig = go.Figure()
        if combined.empty:
            return apply_dashboard_layout(fig, "Billed electricity and household benchmarks")
        fig.add_trace(
            go.Scatter(
                x=combined["period_end"],
                y=combined["supplier_consumption_kwh"],
                mode="lines+markers",
                name="Electricity supplier",
                line={"color": "#1f3a93", "width": 3},
                marker={"size": 7},
            )
        )
        fig.add_trace(
            go.Scatter(
                x=combined["period_end"],
                y=combined["sharing_consumption_kwh"],
                mode="lines+markers",
                name="Sharing",
                line={"color": "#2b9348", "width": 3},
                marker={"size": 7},
            )
        )
        fig.add_trace(
            go.Scatter(
                x=combined["period_end"],
                y=combined["total_consumption_kwh"],
                mode="lines+markers",
                name="Total electricity + sharing",
                line={"color": "#d62828", "width": 4},
                marker={"size": 8},
            )
        )
        for (label, annual_value), color in zip(
            HOUSEHOLD_BENCHMARKS_ANNUAL.items(),
            ["#ff7f11", "#b5179e", "#6a4c93", "#118ab2", "#8c564b"],
        ):
            fig.add_trace(
                go.Scatter(
                    x=combined["period_end"],
                    y=[annual_value / 12.0] * len(combined),
                    mode="lines",
                    name=label,
                    line={"color": color, "dash": "dash", "width": 1},
                    opacity=0.25,
                )
            )
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="kWh")
        return apply_dashboard_layout(fig, "Billed electricity and household benchmarks")

    return _figure_from_cache(cache_key, _builder)


def build_combined_electricity_consumption_table(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> pd.DataFrame:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    if combined.empty:
        return combined
    return combined.loc[:, ["month", "period_end", "supplier_consumption_kwh", "supplier_billable_kwh", "sharing_consumption_kwh", "total_consumption_kwh"]]


def build_combined_electricity_unit_price_figure(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> go.Figure:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    signature = (_bills_signature(electricity_bills), _bills_signature(sharing_bills))
    cache_key = ("combined_electricity_tariff", signature)

    def _builder():
        fig = go.Figure()
        if combined.empty:
            return apply_dashboard_layout(fig, "Electricity energy rates before fees and tax")
        for column, label, color, width in [
            ("supplier_energy_tariff_eur_per_kwh", "Supplier energy", "#1f3a93", 3),
            ("sharing_tariff_eur_per_kwh", "Shared energy", "#2b9348", 3),
            ("weighted_energy_tariff_eur_per_kwh", "Weighted average", "#d62828", 4),
        ]:
            fig.add_trace(
                go.Scatter(
                    x=combined["period_end"],
                    y=combined[column],
                    mode="lines+markers",
                    name=label,
                    line={"color": color, "width": width},
                    marker={"size": 8 if width == 4 else 7},
                )
            )
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="EUR/kWh")
        return apply_dashboard_layout(fig, "Electricity energy rates before fees and tax")

    return _figure_from_cache(cache_key, _builder)


def build_combined_electricity_all_in_figure(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> go.Figure:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    signature = (_bills_signature(electricity_bills), _bills_signature(sharing_bills))
    cache_key = ("combined_electricity_all_in", signature)

    def _builder():
        fig = go.Figure()
        if combined.empty:
            return apply_dashboard_layout(fig, "Electricity all-in invoice cost")
        for column, label, color, width in [
            ("supplier_all_in_eur_per_kwh", "Supplier invoice", "#1f3a93", 3),
            ("sharing_all_in_eur_per_kwh", "Sharing invoice", "#2b9348", 3),
            ("total_all_in_eur_per_kwh", "Combined invoices", "#d62828", 4),
        ]:
            fig.add_trace(
                go.Scatter(
                    x=combined["period_end"],
                    y=combined[column],
                    mode="lines+markers",
                    name=label,
                    line={"color": color, "width": width},
                    marker={"size": 8 if width == 4 else 7},
                )
            )
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="EUR/kWh")
        return apply_dashboard_layout(fig, "Electricity all-in invoice cost")

    return _figure_from_cache(cache_key, _builder)


def build_combined_electricity_all_in_table(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> pd.DataFrame:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    if combined.empty:
        return combined
    return combined.loc[
        :,
        [
            "month",
            "supplier_all_in_eur_per_kwh",
            "sharing_all_in_eur_per_kwh",
            "total_all_in_eur_per_kwh",
        ],
    ]


def build_supplier_invoice_reconciliation_table(dataframe: pd.DataFrame) -> pd.DataFrame:
    prepared = _prepare_bills_frame(dataframe)
    if prepared.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    component_columns = [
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
    for _, source_row in prepared.sort_values("period_end", ascending=False).iterrows():
        source = str(source_row.get("source", ""))
        htva = pd.to_numeric(pd.Series([source_row.get("total_htva_eur")]), errors="coerce").iloc[0]
        vat = pd.to_numeric(pd.Series([source_row.get("tva_eur")]), errors="coerce").iloc[0]
        total = pd.to_numeric(pd.Series([source_row.get("total_bill_eur")]), errors="coerce").iloc[0]
        components = pd.to_numeric(
            pd.Series([source_row.get(column) for column in component_columns]), errors="coerce"
        )
        totals_match = pd.notna(htva) and pd.notna(vat) and pd.notna(total) and abs(htva + vat - total) <= 0.05
        components_match = pd.notna(htva) and components.notna().any() and abs(components.sum() - htva) <= 0.15
        if source == "invoice_pdf" and totals_match and components_match:
            status = "Reconciled"
        elif source == "invoice_pdf":
            status = "Review required"
        else:
            status = "Historical record"
        payment = pd.to_numeric(pd.Series([source_row.get("payment_total_eur")]), errors="coerce").iloc[0]
        payment_status = pd.NA
        if pd.notna(payment) and pd.notna(total):
            payment_status = "Matches invoice" if abs(payment - total) <= 0.01 else "Includes account balance"
        energy_tariff = pd.to_numeric(
            pd.Series([source_row.get("energie_consommation_jour_unit_price")]), errors="coerce"
        ).iloc[0]
        if pd.notna(energy_tariff) and abs(energy_tariff) > 1:
            energy_tariff *= 0.01
        network_tariff = pd.to_numeric(
            pd.Series([source_row.get("network_volumetric_unit_price")]), errors="coerce"
        ).iloc[0]
        if pd.notna(network_tariff) and abs(network_tariff) > 1:
            network_tariff *= 0.01
        rows.append(
            {
                "Status": status,
                "Month": source_row.get("month"),
                "Invoice": source_row.get("invoice_no"),
                "Tariff": source_row.get("tariff_name"),
                "Due date": source_row.get("due_date"),
                "Contract end": source_row.get("contract_end_date"),
                "Supplier kWh": source_row.get("consumption_kwh"),
                "Network kWh": source_row.get("network_volumetric_quantity"),
                "Energy EUR/kWh": energy_tariff,
                "Network EUR/kWh": network_tariff,
                "Reference kW": source_row.get("reference_power_kw"),
                "Meter A": source_row.get("meter_intensity_a"),
                "HTVA EUR": htva,
                "VAT EUR": vat,
                "Invoice TTC EUR": total,
                "Payment EUR": payment,
                "Payment check": payment_status,
                "Exceedance kWh": source_row.get("exceedance_quantity_kwh"),
                "Exceedance Ct/kWh": source_row.get("exceedance_unit_price_ct_per_kwh"),
                "Exceedance EUR": source_row.get("exceedance_eur"),
                "Source pages": source_row.get("source_pages"),
            }
        )
    return pd.DataFrame(rows)


def build_combined_electricity_unit_price_table(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> pd.DataFrame:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    if combined.empty:
        return combined
    return combined.loc[
        :,
        [
            "month",
            "period_end",
            "supplier_energy_tariff_eur_per_kwh",
            "sharing_tariff_eur_per_kwh",
            "weighted_energy_tariff_eur_per_kwh",
            "supplier_usage_share",
            "sharing_usage_share",
        ],
    ]


def build_combined_electricity_bill_vs_consumption_figure(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> go.Figure:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    signature = (_bills_signature(electricity_bills), _bills_signature(sharing_bills))
    cache_key = ("combined_electricity_bill_vs_consumption", signature)

    def _builder():
        fig = go.Figure()
        if combined.empty:
            return apply_dashboard_layout(fig, "Electricity Bills vs Consumption")
        fig.add_trace(go.Bar(x=combined["period_end"], y=combined["supplier_bill_eur"], name="Supplier bill (EUR)", marker_color="#1f3a93", opacity=0.82))
        fig.add_trace(go.Bar(x=combined["period_end"], y=combined["sharing_bill_eur"], name="Sharing bill (EUR)", marker_color="#2b9348", opacity=0.82))
        fig.add_trace(
            go.Scatter(
                x=combined["period_end"],
                y=combined["total_consumption_kwh"],
                mode="lines+markers",
                name="Total billed consumption (kWh)",
                line={"color": "#d62828", "width": 4},
                marker={"size": 8},
                yaxis="y2",
            )
        )
        fig.update_layout(barmode="stack", yaxis={"title": "EUR"}, yaxis2={"title": "kWh", "overlaying": "y", "side": "right"})
        fig = apply_dual_axis_alignment(fig)
        return apply_dashboard_layout(fig, "Electricity Bills vs Consumption")

    return _figure_from_cache(cache_key, _builder)


def _prepare_sharing_bills_frame(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return pd.DataFrame()
    frame = dataframe.copy()
    for column in ("timestamp", "invoice_date", "due_date", "period_start", "period_end"):
        if column in frame.columns:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    if "period_end" not in frame:
        frame["period_end"] = frame.get("timestamp", pd.NaT)
    numeric_columns = [
        "shared_consumption_kwh",
        "energy_amount_eur",
        "service_amount_eur",
        "total_bill_eur",
        "energy_unit_price_eur_per_kwh",
        "service_unit_price_eur_per_kwh",
        "all_in_eur_per_kwh",
    ]
    for column in numeric_columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        else:
            frame[column] = np.nan
    return frame.sort_values("period_end").reset_index(drop=True)


def _supplier_energy_unit_price() -> float | None:
    monthly = _monthly_supplier_energy_tariff_incl_vat(load_electricity_bills_data())
    if monthly.empty:
        return None
    unit = pd.to_numeric(monthly["supplier_energy_tariff_ttc_eur_per_kwh"], errors="coerce").dropna()
    return float(unit.iloc[-1]) if not unit.empty else None


def build_sharing_bill_decomposition(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_sharing_bills_frame(dataframe)
    cache_key = ("sharing_bill_decomposition", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Shared Electricity Invoice Components")
        fig.add_trace(go.Bar(x=prepared["period_end"], y=prepared["energy_amount_eur"], name="Shared energy", marker_color="#2b9348"))
        fig.add_trace(go.Bar(x=prepared["period_end"], y=prepared["service_amount_eur"], name="Service fee", marker_color="#1f3a93"))
        fig.update_layout(barmode="stack")
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="EUR")
        return apply_dashboard_layout(fig, "Shared Electricity Invoice Components")

    return _figure_from_cache(cache_key, _builder)


def build_sharing_unit_price_plot(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_sharing_bills_frame(dataframe)
    cache_key = ("sharing_unit_price", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Shared Electricity Unit Price")
        fig.add_trace(go.Scatter(x=prepared["period_end"], y=prepared["energy_unit_price_eur_per_kwh"], mode="lines+markers", name="Shared energy EUR/kWh", line={"color": "#2b9348", "width": 3}))
        fig.add_trace(go.Scatter(x=prepared["period_end"], y=prepared["service_unit_price_eur_per_kwh"], mode="lines+markers", name="Service EUR/kWh", line={"color": "#1f3a93", "width": 3}))
        fig.add_trace(go.Scatter(x=prepared["period_end"], y=prepared["all_in_eur_per_kwh"], mode="lines+markers", name="All-in shared EUR/kWh", line={"color": "#b5179e", "width": 3}))
        supplier_unit = _supplier_energy_unit_price()
        if supplier_unit is not None:
            fig.add_hline(y=supplier_unit, line_dash="dash", line_color="#d62828", annotation_text=f"Latest supplier energy incl. VAT {supplier_unit:.3f} EUR/kWh")
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="EUR/kWh")
        return apply_dashboard_layout(fig, "Shared Electricity Unit Price")

    return _figure_from_cache(cache_key, _builder)


def build_sharing_savings_plot(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_sharing_bills_frame(dataframe)
    # As-of joins require nonmissing period keys; retain all dated invoices.
    if not prepared.empty:
        prepared = prepared.dropna(subset=["period_end"])
    supplier_monthly = _monthly_supplier_energy_tariff_incl_vat(load_electricity_bills_data()).sort_values("period_end")
    supplier_signature = _bills_signature(supplier_monthly)
    cache_key = ("sharing_savings", _bills_signature(prepared), supplier_signature)

    def _builder():
        fig = go.Figure()
        if prepared.empty or supplier_monthly.empty:
            return apply_dashboard_layout(fig, "Estimated Shared Electricity Savings")
        comparison = pd.merge_asof(
            prepared.sort_values("period_end"),
            supplier_monthly.sort_values("period_end"),
            on="period_end",
            direction="backward",
        )
        estimated_supplier_energy_eur = (
            comparison["shared_consumption_kwh"]
            * comparison["supplier_energy_tariff_ttc_eur_per_kwh"]
        )
        net_margin = estimated_supplier_energy_eur - comparison["total_bill_eur"]
        fig.add_trace(go.Bar(x=comparison["period_end"], y=estimated_supplier_energy_eur, name="Supplier energy equivalent incl. VAT", marker_color="#118ab2"))
        fig.add_trace(go.Bar(x=comparison["period_end"], y=comparison["total_bill_eur"], name="Sharing invoice", marker_color="#ff7f11"))
        fig.add_trace(go.Scatter(x=comparison["period_end"], y=net_margin, mode="lines+markers", name="Estimated energy-only margin", line={"color": "#2b9348", "width": 3}, yaxis="y2"))
        fig.update_layout(yaxis={"title": "EUR"}, yaxis2={"title": "EUR margin", "overlaying": "y", "side": "right"})
        fig = apply_dual_axis_alignment(fig)
        return apply_dashboard_layout(fig, "Estimated Shared Electricity Savings")

    return _figure_from_cache(cache_key, _builder)


def build_exceedance_unit_price_plot(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("bills_exceedance_unit_price", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty or not {"exceedance_unit_price_source", "exceedance_unit_price_ct_per_kwh"}.issubset(prepared):
            return apply_dashboard_layout(fig, "Monthly exceedance unit price over time")
        observed = prepared[prepared["exceedance_unit_price_source"].eq("observed_invoice")]
        imputed = prepared[prepared["exceedance_unit_price_source"].eq("imputed_schedule")]
        if not observed.empty:
            fig.add_trace(
                go.Scatter(
                    x=observed["period_end"],
                    y=observed["exceedance_unit_price_ct_per_kwh"],
                    mode="lines+markers",
                    name="Observed invoice unit price",
                    line={"color": "#d62828", "width": 3},
                    marker={"size": 7},
                )
            )
        if not imputed.empty:
            fig.add_trace(
                go.Scatter(
                    x=imputed["period_end"],
                    y=imputed["exceedance_unit_price_ct_per_kwh"],
                    mode="lines+markers",
                    name="Imputed schedule unit price",
                    line={"color": "#f4b400", "width": 2.5, "dash": "dash"},
                    marker={"size": 7},
                )
            )
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="Ct/kWh")
        return apply_dashboard_layout(fig, "Monthly exceedance unit price over time")

    return _figure_from_cache(cache_key, _builder)


def build_gas_bills_decomposition_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    columns = [
        ("frais_cloture_htva", "Account closure fee", "#8c564b"),
        ("cout_energie_consommation_htva", "Energy cost", "#1f3a93"),
        ("prime_puissance_htva", "Prime de puissance", "#ff7f11"),
        ("reseau_redevance_fixe_htva", "Fixed network", "#6a4c93"),
        ("reseau_composante_volume_htva", "Volume network", "#2b9348"),
        ("reduction_domiciliation_htva", "Direct debit discount", "#b5179e"),
        ("reduction_courrier_electronique_htva", "Electronic invoice discount", "#9b2226"),
        ("reduction_mysudenergie_htva", "mySUDENERGIE discount", "#c77dff"),
        ("taxe_gaz_naturel_htva", "Natural gas tax", "#f4b400"),
        ("taxe_co2_htva", "CO2 tax", "#d62828"),
        ("gouv_reseau_volume_htva", "Gov. network volume support", "#118ab2"),
        ("gouv_reseau_redevance_fixe_htva", "Gov. network fixed support", "#219ebc"),
        ("gouv_contribution_prix_gaz_htva", "Gov. gas price support", "#8ecae6"),
    ]
    cache_key = ("gas_bills_decomposition", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Gas component breakdown")
        for column, label, color in columns:
            if column in prepared.columns:
                fig.add_trace(go.Bar(x=prepared["period_end"], y=prepared[column], name=label, marker_color=color))
        fig.update_layout(barmode="stack")
        fig.update_xaxes(title_text="Invoice period end")
        fig.update_yaxes(title_text="EUR HTVA")
        return apply_dashboard_layout(fig, "Gas component breakdown")

    return _figure_from_cache(cache_key, _builder)


def build_gas_advance_tariff_plot(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("gas_advance_tariff", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty or "advance_tariff_eur_per_m3_htva" not in prepared:
            return apply_dashboard_layout(fig, "Gas tariff EUR/m3 over time")
        fig.add_trace(
            go.Scatter(
                x=prepared["period_end"],
                y=prepared["advance_tariff_eur_per_m3_htva"],
                mode="lines+markers",
                name="Advance tariff",
                line={"color": "#2b9348", "width": 3},
                marker={"size": 7},
            )
        )
        fig.update_xaxes(title_text="Invoice period end")
        fig.update_yaxes(title_text="EUR/m3 HTVA")
        return apply_dashboard_layout(fig, "Gas tariff EUR/m3 over time")

    return _figure_from_cache(cache_key, _builder)


def build_gas_missingness_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("gas_bills_missingness", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Missing gas bill fields")
        fields = [
            "gaz_ttc",
            "avances_facturees_ttc",
            "balance_ttc",
            "advance_tariff_eur_per_m3_htva",
            "monthly_advance_ttc",
            "total_consumption_m3",
            "cout_energie_consommation_htva",
            "reseau_composante_volume_htva",
            "taxe_co2_htva",
        ]
        missing_share = prepared.reindex(columns=fields).isna().mean().mul(100.0).reset_index()
        missing_share.columns = ["field", "missing_share"]
        fig.add_trace(go.Bar(x=missing_share["field"], y=missing_share["missing_share"], marker_color="#c1121f", name="Missing share"))
        fig.update_xaxes(title_text="Gas invoice field")
        fig.update_yaxes(title_text="% missing")
        return apply_dashboard_layout(fig, "Missing gas bill fields")

    return _figure_from_cache(cache_key, _builder)


def build_bills_share_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("bills_shares", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Component shares of bill")
        for column, label, color in [
            ("energy_share_of_bill", "Energy share", "#1f3a93"),
            ("network_share_of_bill", "Network share", "#2b9348"),
            ("exceedance_share_of_bill", "Exceedance share", "#d62828"),
            ("fixed_charge_share_of_bill", "Fixed-charge share", "#6a4c93"),
            ("taxes_net_share_of_bill", "Taxes/net share", "#f4b400"),
        ]:
            if column in prepared.columns:
                fig.add_trace(go.Scatter(x=prepared["period_end"], y=prepared[column] * 100.0, mode="lines+markers", name=label, line={"color": color, "width": 2.5}))
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="% of bill")
        return apply_dashboard_layout(fig, "Component shares of bill")

    return _figure_from_cache(cache_key, _builder)


def build_bills_energy_network_tax_share_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("bills_energy_network_tax_shares", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        for column, label, color in [
            ("energy_share_of_bill", "Energy", "#1f3a93"),
            ("network_share_of_bill", "Network", "#2b9348"),
            ("taxes_net_share_of_bill", "Taxes/net", "#f4b400"),
        ]:
            if column in prepared.columns:
                fig.add_trace(go.Bar(x=prepared["period_end"], y=prepared[column] * 100.0, name=label, marker_color=color))
        fig.update_layout(barmode="stack")
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="% of bill")
        return apply_dashboard_layout(fig, "Energy vs network vs taxes shares")

    return _figure_from_cache(cache_key, _builder)


def build_bills_missingness_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("bills_missingness", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Missing bill fields")
        fields = [
            "total_bill_eur",
            "consumption_kwh",
            "energy_amount_eur",
            "network_volumetric_eur",
            "exceedance_eur",
            "fixed_3kw_eur",
            "meter_rent_eur",
            "compensation_fund_eur",
            "electricity_tax_eur",
        ]
        missing_share = prepared.reindex(columns=fields).isna().mean().mul(100.0).reset_index()
        missing_share.columns = ["field", "missing_share"]
        fig.add_trace(go.Bar(x=missing_share["field"], y=missing_share["missing_share"], marker_color="#c1121f", name="Missing share"))
        fig.update_xaxes(title_text="Bill field")
        fig.update_yaxes(title_text="% missing")
        return apply_dashboard_layout(fig, "Missing bill fields")

    return _figure_from_cache(cache_key, _builder)
