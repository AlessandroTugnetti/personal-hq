from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter
from typing import Iterable, Sequence

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from config.settings import load_settings
from utils.data_loader import (
    THRESHOLD_KW,
    PreparedEnergyData,
    default_metric_column,
    metric_axis_title,
    metric_is_power_kw,
    metric_unit,
    get_cached_aggregation,
    load_electricity_bills_data,
    load_electricity_sharing_bills_data,
    load_gas_bills_data,
    preprocess_energy_data,
)
from utils.file_utils import get_logger
from utils.plot_utils import (
    PALETTE,
    apply_dashboard_layout,
    apply_dual_axis_alignment,
    build_high_contrast_palette,
    get_period_pair_colors,
)


THRESHOLD_LABEL = "3 kW exceedance threshold"
WEEKDAY_ORDER = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTH_ORDER = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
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


@dataclass(frozen=True)
class ThresholdSegment:
    segment_type: str
    x: list[object]
    y: list[float]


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


def ensure_unique_columns(dataframe: pd.DataFrame, context: str) -> pd.DataFrame:
    columns = list(dataframe.columns)
    duplicates = [column for column in pd.Index(columns)[pd.Index(columns).duplicated()].unique().tolist()]
    if not duplicates:
        return dataframe
    _perf_logger().warning("duplicate columns detected | context=%s | columns=%s", context, columns)
    deduplicated = dataframe.loc[:, ~pd.Index(columns).duplicated(keep="first")].copy()
    _perf_logger().warning("duplicate columns resolved | context=%s | kept_columns=%s", context, list(deduplicated.columns))
    return deduplicated


def _line_shape(scatter_cls) -> str:
    return "linear" if scatter_cls is go.Scattergl else "spline"


def _log_figure_timing(name: str, started: float) -> None:
    _perf_logger().info("figure build | %s | %.3fs", name, perf_counter() - started)


def _consumption_only(dataframe: pd.DataFrame, metric_column: str = "consumption_kwh") -> pd.DataFrame:
    if dataframe.empty:
        return dataframe.copy()
    if metric_column not in dataframe.columns:
        return dataframe.iloc[0:0].copy()
    return dataframe[pd.to_numeric(dataframe[metric_column], errors="coerce").notna()].copy()


def _prepared(energy_type: str) -> PreparedEnergyData:
    return preprocess_energy_data(energy_type)


def _metering_frame(prepared: PreparedEnergyData) -> pd.DataFrame:
    if prepared.frame.empty:
        return prepared.frame.copy()
    return prepared.frame.loc[prepared.metering_mask].copy()


def _electricity_power_view(prepared: PreparedEnergyData, energy_type: str, metric_column: str | None = None) -> bool:
    frame = _metering_frame(prepared)
    column = metric_column or "power_kw"
    return energy_type == "electricity" and metric_is_power_kw(column) and column in frame.columns and frame[column].notna().any()


def _series_config(prepared: PreparedEnergyData, energy_type: str, metric_column: str | None = None) -> tuple[str, str]:
    frame = _metering_frame(prepared)
    column = metric_column or default_metric_column(frame, energy_type)
    return column, metric_axis_title(column)


def _safe_numeric(series: Iterable[object]) -> pd.Series:
    return pd.to_numeric(pd.Series(list(series)), errors="coerce").astype("float64")


def _downsample_xy(x_values: Sequence[object], y_values: Sequence[float], max_points: int = 8000) -> tuple[list[object], list[float]]:
    if len(x_values) <= max_points:
        return list(x_values), list(y_values)
    step = max(1, len(x_values) // max_points)
    sampled_x = list(x_values[::step])
    sampled_y = list(y_values[::step])
    if sampled_x[-1] != x_values[-1]:
        sampled_x.append(x_values[-1])
        sampled_y.append(y_values[-1])
    return sampled_x, sampled_y


def _decompose_threshold(values: Sequence[float], threshold: float = THRESHOLD_KW) -> tuple[pd.Series, pd.Series]:
    numeric = _safe_numeric(values)
    base_component = numeric.clip(upper=threshold)
    exceedance_component = (numeric - threshold).clip(lower=0.0)
    valid = numeric.notna()
    if valid.any():
        reconstruction_error = ((base_component[valid] + exceedance_component[valid]) - numeric[valid]).abs()
        assert bool((reconstruction_error < 1e-6).all()), "Threshold decomposition failed to reconstruct original values"
    return base_component, exceedance_component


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


def apply_sparse_intraday_ticks(fig: go.Figure, resolution: str, figure_width: int = 1200) -> go.Figure:
    axis = get_intraday_axis_config(resolution, figure_width)
    fig.update_xaxes(tickmode="array", tickvals=axis["tickvals"], ticktext=axis["ticktext"], tickangle=0)
    return fig


def apply_aligned_intraday_axis(fig: go.Figure, resolution: str, figure_width: int = 1200) -> go.Figure:
    return apply_sparse_intraday_ticks(fig, resolution, figure_width)


def _weekday_labels(indices: pd.Series) -> pd.Series:
    return indices.map({idx: label for idx, label in enumerate(WEEKDAY_ORDER)}).astype("string")


def _month_labels(indices: pd.Series) -> pd.Series:
    return indices.map({idx + 1: label for idx, label in enumerate(MONTH_ORDER)}).astype("string")


def _slot_labels(indices: pd.Series, resolution: str) -> pd.Series:
    labels = get_intraday_axis_config(resolution)["all_labels"]
    return indices.map({idx: label for idx, label in enumerate(labels)}).astype("string")


def _resolve_hover_labels(
    x_values: Sequence[object],
    *,
    hover_labels: Sequence[object] | None = None,
    aligned_resolution: str | None = None,
) -> list[str]:
    if hover_labels is not None:
        hover_list = ["" if value is None or pd.isna(value) else str(value) for value in hover_labels]
        if len(hover_list) == len(x_values):
            return hover_list
    if aligned_resolution is not None:
        return [map_slot_index_to_time_label(value, aligned_resolution) for value in x_values]
    return ["" if value is None or pd.isna(value) else str(value) for value in x_values]


def _hover_label_lookup(x_values: Sequence[object], labels: Sequence[str]) -> dict[object, str]:
    return {x_values[index]: labels[index] for index in range(min(len(x_values), len(labels)))}


def _interpolate_crossing(x0: object, x1: object, y0: float, y1: float, threshold: float) -> object:
    if y0 == y1:
        return x0
    ratio = (threshold - y0) / (y1 - y0)
    if isinstance(x0, pd.Timestamp) or isinstance(x1, pd.Timestamp):
        start_value = pd.Timestamp(x0).value
        end_value = pd.Timestamp(x1).value
        interpolated = int(start_value + (end_value - start_value) * ratio)
        return pd.Timestamp(interpolated)
    return float(x0) + (float(x1) - float(x0)) * ratio


def _build_threshold_segments(x_values: Sequence[object], y_values: Sequence[float], threshold: float = THRESHOLD_KW) -> list[ThresholdSegment]:
    numeric = _safe_numeric(y_values)
    raw_pairs = [(x_values[idx], float(numeric.iloc[idx])) for idx in range(len(numeric)) if pd.notna(numeric.iloc[idx])]
    if not raw_pairs:
        return []
    if len(raw_pairs) == 1:
        kind = "exceedance" if raw_pairs[0][1] > threshold else "base"
        return [ThresholdSegment(kind, [raw_pairs[0][0]], [raw_pairs[0][1]])]
    segments: list[ThresholdSegment] = []
    current_kind = "exceedance" if raw_pairs[0][1] > threshold else "base"
    current_x = [raw_pairs[0][0]]
    current_y = [raw_pairs[0][1]]
    for index in range(len(raw_pairs) - 1):
        x0, y0 = raw_pairs[index]
        x1, y1 = raw_pairs[index + 1]
        kind0 = "exceedance" if y0 > threshold else "base"
        kind1 = "exceedance" if y1 > threshold else "base"
        if kind0 == kind1:
            current_x.append(x1)
            current_y.append(y1)
            continue
        crossing_x = _interpolate_crossing(x0, x1, y0, y1, threshold)
        current_x.append(crossing_x)
        current_y.append(threshold)
        segments.append(ThresholdSegment(current_kind, current_x, current_y))
        current_kind = kind1
        current_x = [crossing_x, x1]
        current_y = [threshold, y1]
    segments.append(ThresholdSegment(current_kind, current_x, current_y))
    return segments


def _add_threshold_line(fig: go.Figure, threshold: float = THRESHOLD_KW) -> None:
    fig.add_hline(
        y=threshold,
        line_dash="dash",
        line_color="#8b5e34",
        line_width=1.8,
        annotation_text=THRESHOLD_LABEL,
        annotation_position="top right",
    )


def _infer_thin_bar_width(x_values: Sequence[object], series_count: int = 1) -> float:
    valid_x = [value for value in x_values if value is not None]
    if len(valid_x) < 2:
        return 0.18
    sample = valid_x[: min(len(valid_x), 256)]
    if isinstance(sample[0], pd.Timestamp):
        numeric = np.array([pd.Timestamp(value).value for value in sample], dtype="int64")
        diffs = np.diff(np.unique(np.sort(numeric)))
        positive = diffs[diffs > 0]
        if positive.size == 0:
            return float(pd.Timedelta(minutes=6).total_seconds() * 1000)
        base_width = float(positive.min()) / 1_000_000.0
    else:
        numeric = np.array(pd.to_numeric(pd.Series(sample), errors="coerce").dropna().tolist(), dtype="float64")
        diffs = np.diff(np.unique(np.sort(numeric)))
        positive = diffs[diffs > 0]
        if positive.size == 0:
            return 0.18
        base_width = float(positive.min())
    return max(base_width * 0.22 / max(series_count, 1), 0.02)


def _shift_x_value(value: object, offset: float) -> object:
    if value is None or pd.isna(value):
        return value
    if isinstance(value, pd.Timestamp):
        return value + pd.to_timedelta(offset, unit="ms")
    return float(value) + offset


def compute_grouped_bar_offsets(series_count: int, width: float) -> list[float]:
    if series_count <= 1:
        return [0.0]
    center = (series_count - 1) / 2.0
    spacing = width * 1.35
    return [float((index - center) * spacing) for index in range(series_count)]


def build_grouped_thin_bar_positions(
    x_values: Sequence[object],
    *,
    series_index: int = 0,
    series_count: int = 1,
) -> tuple[list[object], float]:
    width = _infer_thin_bar_width(x_values, series_count=series_count)
    offsets = compute_grouped_bar_offsets(series_count, width)
    offset = offsets[min(series_index, len(offsets) - 1)]
    shifted = [_shift_x_value(value, offset) for value in x_values]
    return shifted, width * 0.92


def build_thin_bar_plot(
    x_values: Sequence[object],
    y_values: Sequence[float],
    *,
    series_index: int = 0,
    series_count: int = 1,
) -> dict[str, object]:
    shifted_x, width = build_grouped_thin_bar_positions(
        x_values,
        series_index=series_index,
        series_count=series_count,
    )
    return {
        "x": shifted_x,
        "y": pd.to_numeric(pd.Series(list(y_values)), errors="coerce").tolist(),
        "width": width,
    }


def build_threshold_aware_thin_bar_plot(
    x_values: Sequence[object],
    y_values: Sequence[float],
    *,
    threshold: float = THRESHOLD_KW,
    series_index: int = 0,
    series_count: int = 1,
) -> dict[str, object]:
    base_component, exceedance_component = _decompose_threshold(y_values, threshold)
    shifted_x, width = build_grouped_thin_bar_positions(
        x_values,
        series_index=series_index,
        series_count=series_count,
    )
    return {
        "x": shifted_x,
        "base_y": base_component.tolist(),
        "exceed_y": exceedance_component.tolist(),
        "width": width,
    }


def _render_plain_series_plot(
    fig: go.Figure,
    *,
    x_values: Sequence[object],
    y_values: Sequence[float],
    name: str,
    color: str,
    plot_type: str,
    series_index: int = 0,
    series_count: int = 1,
    hover_labels: Sequence[object] | None = None,
    aligned_resolution: str | None = None,
) -> None:
    scatter_cls = go.Scattergl if len(x_values) > 1500 else go.Scatter
    resolved_hover_labels = _resolve_hover_labels(
        x_values,
        hover_labels=hover_labels,
        aligned_resolution=aligned_resolution,
    )
    if plot_type == "Thin bar plot":
        thin_bar = build_thin_bar_plot(
            x_values,
            y_values,
            series_index=series_index,
            series_count=series_count,
        )
        fig.add_trace(
            go.Bar(
                x=thin_bar["x"],
                y=thin_bar["y"],
                name=name,
                marker={"color": color, "line": {"width": 0}},
                width=thin_bar["width"],
                opacity=0.55,
                customdata=resolved_hover_labels,
                hovertemplate="%{customdata}<br>%{fullData.name}: %{y:.3f}<extra></extra>",
            )
        )
        fig.update_layout(barmode="overlay", bargap=0.82, bargroupgap=0.16)
        return
    fig.add_trace(
        scatter_cls(
            x=x_values,
            y=y_values,
            mode="lines",
            name=name,
            line={"color": color, "width": 2.7, "shape": _line_shape(scatter_cls)},
            customdata=resolved_hover_labels,
            hovertemplate="%{customdata}<br>%{fullData.name}: %{y:.3f}<extra></extra>",
        )
    )


def render_threshold_aware_electricity_plot(
    fig: go.Figure,
    *,
    x_values: Sequence[object],
    y_values: Sequence[float],
    base_color: str,
    exceedance_color: str,
    base_name: str,
    exceedance_name: str,
    legend_group: str,
    plot_type: str,
    threshold: float = THRESHOLD_KW,
    series_index: int = 0,
    series_count: int = 1,
    hover_labels: Sequence[object] | None = None,
    aligned_resolution: str | None = None,
) -> go.Figure:
    scatter_cls = go.Scattergl if len(x_values) > 1500 else go.Scatter
    resolved_hover_labels = _resolve_hover_labels(
        x_values,
        hover_labels=hover_labels,
        aligned_resolution=aligned_resolution,
    )
    hover_lookup = _hover_label_lookup(list(x_values), resolved_hover_labels)
    if plot_type == "Thin bar plot":
        segments = build_threshold_aware_thin_bar_plot(
            x_values,
            y_values,
            threshold=threshold,
            series_index=series_index,
            series_count=series_count,
        )
        fig.add_trace(
            go.Bar(
                x=segments["x"],
                y=segments["base_y"],
                name=base_name,
                legendgroup=legend_group,
                marker={"color": base_color, "line": {"width": 0}},
                width=segments["width"],
                opacity=0.62,
                customdata=resolved_hover_labels,
                hovertemplate="%{customdata}<br>%{fullData.name}: %{y:.3f}<extra></extra>",
            )
        )
        fig.add_trace(
            go.Bar(
                x=segments["x"],
                y=segments["exceed_y"],
                name=exceedance_name,
                legendgroup=legend_group,
                marker={"color": exceedance_color, "line": {"width": 0}},
                width=segments["width"],
                opacity=0.88,
                customdata=resolved_hover_labels,
                hovertemplate="%{customdata}<br>%{fullData.name}: %{y:.3f}<extra></extra>",
            )
        )
        fig.update_layout(barmode="stack", bargap=0.82, bargroupgap=0.16)
        _add_threshold_line(fig, threshold)
        return fig

    segments = _build_threshold_segments(x_values, y_values, threshold=threshold)
    base_legend_used = False
    exceedance_legend_used = False
    for segment in segments:
        is_exceedance = segment.segment_type == "exceedance"
        segment_hover_labels = []
        for value in segment.x:
            if value in hover_lookup:
                segment_hover_labels.append(hover_lookup[value])
            elif aligned_resolution is not None:
                segment_hover_labels.append(map_slot_index_to_time_label(value, aligned_resolution))
            else:
                segment_hover_labels.append("" if value is None or pd.isna(value) else str(value))
        fig.add_trace(
            scatter_cls(
                x=segment.x,
                y=segment.y,
                mode="lines",
                name=exceedance_name if is_exceedance else base_name,
                legendgroup=legend_group,
                showlegend=(not exceedance_legend_used) if is_exceedance else (not base_legend_used),
                line={
                    "color": exceedance_color if is_exceedance else base_color,
                    "width": 3 if is_exceedance else 2.6,
                    "shape": _line_shape(scatter_cls),
                },
                customdata=segment_hover_labels,
                hovertemplate="%{customdata}<br>%{fullData.name}: %{y:.3f}<extra></extra>",
            )
        )
        if is_exceedance:
            exceedance_legend_used = True
        else:
            base_legend_used = True
    _add_threshold_line(fig, threshold)
    return fig


def _slice_window(prepared: PreparedEnergyData, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    frame = _metering_frame(prepared)
    timestamps = prepared.timestamps.loc[prepared.metering_mask]
    mask = (timestamps >= start) & (timestamps <= end)
    return frame.loc[mask].sort_values("timestamp")


def build_overview_figure(
    dataframe: pd.DataFrame, energy_type: str, *, metric_column: str | None = None,
    window: tuple[pd.Timestamp, pd.Timestamp] | None = None,
) -> go.Figure:
    prepared = _prepared(energy_type)
    value_column, axis_title = _series_config(prepared, energy_type, metric_column)
    cache_key = ("overview", energy_type, prepared.signature, value_column, window)

    def _builder():
        started = perf_counter()
        frame = _metering_frame(prepared)
        frame = _consumption_only(frame, value_column).sort_values("timestamp")
        fig = go.Figure()
        if frame.empty:
            return apply_dashboard_layout(fig, f"{energy_type.title()} Overview")
        readings = pd.Series(
            pd.to_numeric(frame[value_column], errors="coerce").to_numpy(),
            index=pd.to_datetime(frame["timestamp"]),
        )
        smoothed = readings.rolling(window="30D", min_periods=1).mean()
        if window:
            smoothed = smoothed.loc[(smoothed.index >= window[0]) & (smoothed.index <= window[1])]
        if smoothed.empty:
            return apply_dashboard_layout(fig, f"{energy_type.title()} Overview")
        timestamps, values = _downsample_xy(smoothed.index, smoothed.to_numpy())
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=values,
                mode="lines",
                line={"shape": "linear", "color": PALETTE[0], "width": 3},
                fill="tozeroy",
                fillcolor="rgba(53,91,79,0.08)",
                name=f"{energy_type.title()} 30-day moving average",
            )
        )
        fig.update_yaxes(title_text=axis_title)
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} Overview")
        _log_figure_timing(f"{energy_type}_overview", started)
        return fig

    return _figure_from_cache(cache_key, _builder)


def build_time_series_figure(
    dataframe: pd.DataFrame,
    energy_type: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
    *,
    plot_type: str = "Line plot",
    metric_column: str | None = None,
) -> go.Figure:
    prepared = _prepared(energy_type)
    value_column, axis_title = _series_config(prepared, energy_type, metric_column)
    cache_key = ("timeseries", energy_type, prepared.signature, int(pd.Timestamp(start).value), int(pd.Timestamp(end).value), plot_type, value_column)

    def _builder():
        started = perf_counter()
        frame = _slice_window(prepared, start, end)
        frame = _consumption_only(frame, value_column)
        fig = go.Figure()
        if frame.empty:
            return apply_dashboard_layout(fig, f"{energy_type.title()} Time Series")
        x_values = frame["timestamp"].tolist()
        values = pd.to_numeric(frame[value_column], errors="coerce").tolist()
        if plot_type == "Line plot":
            x_values, values = _downsample_xy(x_values, values, max_points=8000)
        if _electricity_power_view(prepared, energy_type, value_column):
            base_color, exceedance_color = get_period_pair_colors(0)
            render_threshold_aware_electricity_plot(
                fig,
                x_values=x_values,
                y_values=values,
                base_color=base_color,
                exceedance_color=exceedance_color,
                base_name="Measured active consumption up to 3 kW",
                exceedance_name="Exceedance above 3 kW",
                legend_group="timeseries",
                plot_type=plot_type,
                series_index=0,
                series_count=1,
            )
        else:
            _render_plain_series_plot(
                fig,
                x_values=x_values,
                y_values=values,
                name=f"{energy_type.title()} measured series",
                color=PALETTE[1],
                plot_type=plot_type,
                series_index=0,
                series_count=1,
            )
        fig.update_yaxes(title_text=axis_title)
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} Time Series")
        _log_figure_timing(f"{energy_type}_timeseries_{plot_type}", started)
        return fig

    return _figure_from_cache(cache_key, _builder)


def build_period_comparison_figure(
    periods: list[tuple[str, pd.DataFrame]],
    energy_type: str,
    *,
    plot_type: str = "Line plot",
    intraday_resolution: str = "15min",
    metric_column: str | None = None,
) -> go.Figure:
    signature = tuple(
        (
            label,
            tuple(pd.to_numeric(frame["x_numeric"], errors="coerce").fillna(-1).astype(float).tolist()),
            tuple(pd.to_numeric(frame["value"], errors="coerce").fillna(np.nan).tolist()),
        )
        for label, frame in periods
    )
    resolved_metric_column = metric_column or ("power_kw" if energy_type == "electricity" else "consumption_kwh")
    axis_title = metric_axis_title(resolved_metric_column)
    cache_key = ("period_comparison", energy_type, plot_type, intraday_resolution, resolved_metric_column, signature)

    def _builder():
        started = perf_counter()
        fig = go.Figure()
        saw_intraday_axis = False
        for index, (label, frame) in enumerate(periods):
            if frame.empty:
                continue
            x_values = frame["x_numeric"].tolist()
            y_values = pd.to_numeric(frame["value"], errors="coerce").tolist()
            frame_labels = frame["x_label"].astype(str)
            aligned_resolution = intraday_resolution if frame_labels.str.fullmatch(r"\d{2}:\d{2}").all() else None
            saw_intraday_axis = saw_intraday_axis or aligned_resolution is not None
            if energy_type == "electricity" and metric_is_power_kw(resolved_metric_column):
                base_color, exceedance_color = get_period_pair_colors(index)
                render_threshold_aware_electricity_plot(
                    fig,
                    x_values=x_values,
                    y_values=y_values,
                    base_color=base_color,
                    exceedance_color=exceedance_color,
                    base_name=f"{label} up to 3 kW",
                    exceedance_name=f"{label} exceedance above 3 kW",
                    legend_group=f"period-{index}",
                    plot_type=plot_type,
                    series_index=index,
                    series_count=len(periods),
                    hover_labels=frame_labels.tolist(),
                    aligned_resolution=aligned_resolution,
                )
            else:
                color_map = build_high_contrast_palette(max(len(periods), 1))
                _render_plain_series_plot(
                    fig,
                    x_values=x_values,
                    y_values=y_values,
                    name=label,
                    color=color_map[index],
                    plot_type=plot_type,
                    series_index=index,
                    series_count=len(periods),
                    hover_labels=frame_labels.tolist(),
                    aligned_resolution=aligned_resolution,
                )
            fig.update_xaxes(tickmode="array", tickvals=frame["x_numeric"].tolist(), ticktext=frame_labels.tolist())
        if saw_intraday_axis:
            apply_aligned_intraday_axis(fig, intraday_resolution)
        fig.update_yaxes(title_text=axis_title)
        fig = apply_dashboard_layout(fig, "Period Comparison")
        _log_figure_timing(f"{energy_type}_period_{plot_type}_{intraday_resolution}", started)
        return fig

    return _figure_from_cache(cache_key, _builder)


def build_daily_profile_figure(dataframe: pd.DataFrame, energy_type: str, *, resolution: str = "hour", plot_type: str = "Line plot") -> go.Figure:
    cache_key = ("daily_profile", resolution)

    def _builder(prepared: PreparedEnergyData) -> pd.DataFrame:
        frame = _metering_frame(prepared)
        frame = frame[frame["consumption_kwh"].notna()].copy()
        value_column, _ = _series_config(prepared, energy_type)
        frame["metric_value"] = pd.to_numeric(frame[value_column], errors="coerce")
        if resolution == "15min":
            frame["slot_label"] = _slot_labels(prepared.slot_15_index.loc[prepared.metering_mask], "15min")
            all_labels = get_intraday_axis_config("15min")["all_labels"]
        else:
            frame["slot_label"] = _slot_labels(prepared.hour_index.loc[prepared.metering_mask], "hour")
            all_labels = get_intraday_axis_config("hour")["all_labels"]
        grouped = frame.groupby("slot_label", observed=True, as_index=False)["metric_value"].mean()
        grouped["x_numeric"] = grouped["slot_label"].map({label: idx for idx, label in enumerate(all_labels)})
        return grouped.sort_values("x_numeric")

    grouped = get_cached_aggregation(energy_type, cache_key, _builder)
    prepared = _prepared(energy_type)
    fig_cache_key = ("daily_profile_fig", energy_type, prepared.signature, resolution, plot_type)

    def _fig_builder():
        started = perf_counter()
        fig = go.Figure()
        if grouped.empty:
            return apply_dashboard_layout(fig, f"{energy_type.title()} Daily Profile")
        _, axis_title = _series_config(prepared, energy_type)
        if energy_type == "electricity":
            base_color, exceedance_color = get_period_pair_colors(0)
            render_threshold_aware_electricity_plot(
                fig,
                x_values=grouped["x_numeric"].tolist(),
                y_values=grouped["metric_value"].tolist(),
                base_color=base_color,
                exceedance_color=exceedance_color,
                base_name="Measured active consumption up to 3 kW",
                exceedance_name="Exceedance above 3 kW",
                legend_group="daily-profile",
                plot_type=plot_type,
                series_index=0,
                series_count=1,
                hover_labels=grouped["slot_label"].tolist(),
                aligned_resolution=resolution,
            )
        else:
            _render_plain_series_plot(
                fig,
                x_values=grouped["x_numeric"].tolist(),
                y_values=grouped["metric_value"].tolist(),
                name=f"{energy_type.title()} daily profile",
                color=PALETTE[2],
                plot_type=plot_type,
                series_index=0,
                series_count=1,
                hover_labels=grouped["slot_label"].tolist(),
                aligned_resolution=resolution,
            )
        fig.update_xaxes(tickmode="array", tickvals=grouped["x_numeric"].tolist(), ticktext=grouped["slot_label"].tolist(), title_text="Time of day")
        apply_aligned_intraday_axis(fig, resolution)
        fig.update_yaxes(title_text=f"Average {axis_title}")
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} Daily Profile")
        _log_figure_timing(f"{energy_type}_daily_profile_{resolution}_{plot_type}", started)
        return fig

    return _figure_from_cache(fig_cache_key, _fig_builder)


def build_weekly_profile_figure(dataframe: pd.DataFrame, energy_type: str) -> go.Figure:
    def _builder(prepared: PreparedEnergyData) -> pd.DataFrame:
        frame = _metering_frame(prepared)
        frame = frame[frame["consumption_kwh"].notna()].copy()
        value_column, _ = _series_config(prepared, energy_type)
        frame["metric_value"] = pd.to_numeric(frame[value_column], errors="coerce")
        frame["weekday"] = _weekday_labels(prepared.weekday_index.loc[prepared.metering_mask])
        frame["weekday_index"] = prepared.weekday_index.loc[prepared.metering_mask]
        return frame.groupby(["weekday_index", "weekday"], observed=True, as_index=False)["metric_value"].mean().sort_values("weekday_index")

    grouped = get_cached_aggregation(energy_type, ("weekly_profile",), _builder)
    prepared = _prepared(energy_type)
    cache_key = ("weekly_profile_fig", energy_type, prepared.signature)

    def _fig_builder():
        started = perf_counter()
        fig = go.Figure()
        if grouped.empty:
            return apply_dashboard_layout(fig, f"{energy_type.title()} Weekly Profile")
        _, axis_title = _series_config(prepared, energy_type)
        fig.add_trace(go.Bar(x=grouped["weekday"], y=grouped["metric_value"], marker_color=PALETTE[3], name=f"{energy_type.title()} weekly profile"))
        if energy_type == "electricity":
            _add_threshold_line(fig)
        fig.update_xaxes(title_text="Day of week")
        fig.update_yaxes(title_text=f"Average {axis_title}")
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} Weekly Profile")
        _log_figure_timing(f"{energy_type}_weekly_profile", started)
        return fig

    return _figure_from_cache(cache_key, _fig_builder)


def build_intraday_breakdown_figure(
    profiles: list[tuple[str, pd.DataFrame]],
    *,
    energy_type: str,
    resolution: str,
    title: str,
    plot_type: str = "Line plot",
    metric_column: str | None = None,
) -> go.Figure:
    signature = tuple(
        (
            label,
            tuple(pd.to_numeric(frame["slot_index"], errors="coerce").fillna(-1).astype(float).tolist()),
            tuple(pd.to_numeric(frame["value"], errors="coerce").fillna(np.nan).tolist()),
        )
        for label, frame in profiles
    )
    resolved_metric_column = metric_column or ("power_kw" if energy_type == "electricity" else "consumption_kwh")
    cache_key = ("intraday_fig", energy_type, resolution, plot_type, title, resolved_metric_column, signature)

    def _builder():
        started = perf_counter()
        fig = go.Figure()
        axis = get_intraday_axis_config(resolution)
        slot_indices = list(range(len(axis["all_labels"])))
        slot_labels = axis["all_labels"]
        for index, (label, frame) in enumerate(profiles):
            if frame.empty:
                continue
            aligned = pd.DataFrame({"slot_index": slot_indices, "slot_label": slot_labels}).merge(frame, on=["slot_index", "slot_label"], how="left")
            y_values = pd.to_numeric(aligned["value"], errors="coerce").tolist()
            x_values = aligned["slot_index"].tolist()
            if energy_type == "electricity" and metric_is_power_kw(resolved_metric_column):
                base_color, exceedance_color = get_period_pair_colors(index)
                render_threshold_aware_electricity_plot(
                    fig,
                    x_values=x_values,
                    y_values=y_values,
                    base_color=base_color,
                    exceedance_color=exceedance_color,
                    base_name=f"{label} up to 3 kW",
                    exceedance_name=f"{label} exceedance above 3 kW",
                    legend_group=f"intraday-{resolution}-{index}",
                    plot_type=plot_type,
                    series_index=index,
                    series_count=len(profiles),
                    hover_labels=aligned["slot_label"].tolist(),
                    aligned_resolution=resolution,
                )
            else:
                palette = build_high_contrast_palette(max(len(profiles), 1))
                _render_plain_series_plot(
                    fig,
                    x_values=x_values,
                    y_values=y_values,
                    name=label,
                    color=palette[index],
                    plot_type=plot_type,
                    series_index=index,
                    series_count=len(profiles),
                    hover_labels=aligned["slot_label"].tolist(),
                    aligned_resolution=resolution,
                )
        fig.update_xaxes(title_text="Time of day")
        apply_aligned_intraday_axis(fig, resolution)
        fig.update_yaxes(title_text=metric_axis_title(resolved_metric_column))
        fig = apply_dashboard_layout(fig, title)
        _log_figure_timing(f"{energy_type}_intraday_{resolution}_{plot_type}", started)
        return fig

    return _figure_from_cache(cache_key, _builder)


def _aggregate_grid(dataframe: pd.DataFrame, index: str, columns: str, value_column: str, aggregation: str) -> pd.DataFrame:
    if dataframe.empty or value_column not in dataframe.columns:
        return pd.DataFrame()
    aggfunc = {"mean": "mean", "sum": "sum", "max": "max", "median": "median", "count": "count"}[aggregation]
    return dataframe.pivot_table(index=index, columns=columns, values=value_column, aggfunc=aggfunc)


def build_intraday_weekday_heatmap(dataframe: pd.DataFrame, *, energy_type: str, resolution: str, aggregation: str, measure: str) -> go.Figure:
    prepared = _prepared(energy_type)

    def _builder(prepared_data: PreparedEnergyData) -> pd.DataFrame:
        frame = _metering_frame(prepared_data)
        frame = _consumption_only(frame, measure)
        frame["weekday"] = _weekday_labels(prepared_data.weekday_index.loc[prepared_data.metering_mask])
        if resolution == "15min":
            frame["slot_label"] = _slot_labels(prepared_data.slot_15_index.loc[prepared_data.metering_mask], "15min")
            labels = get_intraday_axis_config("15min")["all_labels"]
        else:
            frame["slot_label"] = _slot_labels(prepared_data.hour_index.loc[prepared_data.metering_mask], "hour")
            labels = get_intraday_axis_config("hour")["all_labels"]
        pivot = _aggregate_grid(frame, "slot_label", "weekday", measure, aggregation).reindex(index=labels, columns=WEEKDAY_ORDER)
        return pivot

    pivot = get_cached_aggregation(energy_type, ("heatmap_intraday_weekday", resolution, aggregation, measure), _builder)
    cache_key = ("heatmap_intraday_weekday_fig", energy_type, prepared.signature, resolution, aggregation, measure)

    def _fig_builder():
        started = perf_counter()
        fig = go.Figure(data=[go.Heatmap(z=pivot.to_numpy(), x=WEEKDAY_ORDER, y=pivot.index.tolist(), colorscale="YlGnBu", colorbar={"title": metric_unit(measure)})])
        fig.update_xaxes(title_text="Day of week")
        fig.update_yaxes(title_text="15-minute slot" if resolution == "15min" else "Hour of day")
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} {resolution} x weekday heatmap ({aggregation} {measure})")
        _log_figure_timing(f"{energy_type}_heatmap_intraday_{resolution}_{aggregation}_{measure}", started)
        return fig

    return _figure_from_cache(cache_key, _fig_builder)


def build_day_month_heatmap(dataframe: pd.DataFrame, *, energy_type: str, aggregation: str, measure: str) -> go.Figure:
    def _builder(prepared: PreparedEnergyData) -> pd.DataFrame:
        frame = _metering_frame(prepared)
        frame = _consumption_only(frame, measure)
        frame["month"] = _month_labels(prepared.month_index.loc[prepared.metering_mask])
        frame["day"] = prepared.day_of_month.loc[prepared.metering_mask]
        return _aggregate_grid(frame, "month", "day", measure, aggregation).reindex(index=MONTH_ORDER, columns=list(range(1, 32)))

    pivot = get_cached_aggregation(energy_type, ("heatmap_day_month", aggregation, measure), _builder)
    prepared = _prepared(energy_type)
    cache_key = ("heatmap_day_month_fig", energy_type, prepared.signature, aggregation, measure)

    def _fig_builder():
        started = perf_counter()
        fig = go.Figure(data=[go.Heatmap(z=pivot.to_numpy(), x=list(range(1, 32)), y=MONTH_ORDER, colorscale="YlOrBr", colorbar={"title": metric_unit(measure)})])
        fig.update_xaxes(title_text="Day of month")
        fig.update_yaxes(title_text="Month")
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} day of month x month heatmap ({aggregation} {measure})")
        _log_figure_timing(f"{energy_type}_heatmap_day_month_{aggregation}_{measure}", started)
        return fig

    return _figure_from_cache(cache_key, _fig_builder)


def build_month_year_heatmap(dataframe: pd.DataFrame, *, energy_type: str, aggregation: str, measure: str) -> go.Figure:
    def _builder(prepared: PreparedEnergyData) -> pd.DataFrame:
        frame = _metering_frame(prepared)
        frame = _consumption_only(frame, measure)
        frame["month"] = _month_labels(prepared.month_index.loc[prepared.metering_mask])
        frame["year"] = prepared.year.loc[prepared.metering_mask]
        return _aggregate_grid(frame, "year", "month", measure, aggregation).reindex(columns=MONTH_ORDER)

    pivot = get_cached_aggregation(energy_type, ("heatmap_month_year", aggregation, measure), _builder)
    prepared = _prepared(energy_type)
    cache_key = ("heatmap_month_year_fig", energy_type, prepared.signature, aggregation, measure)

    def _fig_builder():
        started = perf_counter()
        fig = go.Figure(data=[go.Heatmap(z=pivot.to_numpy(), x=MONTH_ORDER, y=pivot.index.tolist(), colorscale="Agsunset", colorbar={"title": metric_unit(measure)})])
        fig.update_xaxes(title_text="Month")
        fig.update_yaxes(title_text="Year")
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} month x year heatmap ({aggregation} {measure})")
        _log_figure_timing(f"{energy_type}_heatmap_month_year_{aggregation}_{measure}", started)
        return fig

    return _figure_from_cache(cache_key, _fig_builder)


def build_electricity_exceedance_heatmap(dataframe: pd.DataFrame, *, resolution: str, metric: str) -> go.Figure:
    prepared = _prepared("electricity")
    fig = go.Figure()
    if prepared.base_threshold_kw is None or prepared.exceedance_threshold_kw is None:
        return apply_dashboard_layout(fig, "Electricity exceedance heatmap")

    def _builder(prepared_data: PreparedEnergyData) -> pd.DataFrame:
        frame = _metering_frame(prepared_data)
        frame = frame[frame["consumption_kwh"].notna()].copy()
        frame["weekday"] = _weekday_labels(prepared_data.weekday_index.loc[prepared_data.metering_mask])
        frame["exceedance_magnitude"] = prepared_data.exceedance_threshold_kw.loc[prepared_data.metering_mask]
        frame["is_exceedance"] = prepared_data.exceedance_threshold_kw.loc[prepared_data.metering_mask].gt(0)
        if resolution == "15min":
            frame["slot_label"] = _slot_labels(prepared_data.slot_15_index.loc[prepared_data.metering_mask], "15min")
            labels = get_intraday_axis_config("15min")["all_labels"]
        else:
            frame["slot_label"] = _slot_labels(prepared_data.hour_index.loc[prepared_data.metering_mask], "hour")
            labels = get_intraday_axis_config("hour")["all_labels"]
        if metric == "count":
            grouped = frame.groupby(["slot_label", "weekday"], observed=True, as_index=False)["is_exceedance"].sum()
            pivot = grouped.pivot(index="slot_label", columns="weekday", values="is_exceedance")
        elif metric == "average_magnitude":
            grouped = frame.groupby(["slot_label", "weekday"], observed=True, as_index=False)["exceedance_magnitude"].mean()
            pivot = grouped.pivot(index="slot_label", columns="weekday", values="exceedance_magnitude")
        else:
            grouped = frame.groupby(["slot_label", "weekday"], observed=True, as_index=False)["is_exceedance"].mean()
            pivot = grouped.pivot(index="slot_label", columns="weekday", values="is_exceedance") * 100.0
        return pivot.reindex(index=labels, columns=WEEKDAY_ORDER)

    pivot = get_cached_aggregation("electricity", ("heatmap_exceedance", resolution, metric), _builder)
    cache_key = ("electricity_exceedance_heatmap_fig", prepared.signature, resolution, metric)

    def _fig_builder():
        started = perf_counter()
        color_title = {"count": "Count", "average_magnitude": "kW above 3", "share": "% above 3"}[metric]
        title = {
            "count": "Electricity exceedance interval count",
            "average_magnitude": "Electricity average exceedance magnitude",
            "share": "Electricity exceedance share of intervals",
        }[metric]
        local_fig = go.Figure()
        local_fig.add_trace(go.Heatmap(z=pivot.to_numpy(), x=WEEKDAY_ORDER, y=pivot.index.tolist(), colorscale="OrRd", colorbar={"title": color_title}))
        local_fig.update_xaxes(title_text="Day of week")
        local_fig.update_yaxes(title_text="15-minute slot" if resolution == "15min" else "Hour of day")
        local_fig = apply_dashboard_layout(local_fig, f"{title} ({resolution})")
        _log_figure_timing(f"electricity_exceedance_heatmap_{resolution}_{metric}", started)
        return local_fig

    return _figure_from_cache(cache_key, _fig_builder)


def build_monthly_bill_vs_consumption(
    dataframe: pd.DataFrame, energy_type: str, *,
    window: tuple[pd.Timestamp, pd.Timestamp] | None = None,
) -> go.Figure:
    if energy_type == "electricity":
        grouped = _combined_electricity_monthly_frame(load_electricity_bills_data(), load_electricity_sharing_bills_data()).rename(
            columns={
                "period_end": "month",
                "total_electricity_bill_eur": "bill_amount_eur",
                "total_consumption_kwh": "consumption_kwh",
            }
        )
    elif energy_type == "gas":
        bills = _prepare_bills_frame(load_gas_bills_data())
        if not bills.empty:
            grouped = bills.loc[:, ["period_end", "total_consumption_m3", "gaz_ttc"]].rename(
                columns={"period_end": "month", "total_consumption_m3": "consumption_kwh", "gaz_ttc": "bill_amount_eur"}
            ).copy()
        else:
            grouped = pd.DataFrame(columns=["month", "consumption_kwh", "bill_amount_eur"])
    else:
        def _builder(prepared: PreparedEnergyData) -> pd.DataFrame:
            frame = prepared.frame.copy()
            frame["month"] = pd.to_datetime(frame["timestamp"]).dt.to_period("M").dt.to_timestamp()
            return frame.groupby("month", as_index=False).agg(consumption_kwh=("consumption_kwh", "sum"), bill_amount_eur=("bill_amount_eur", "sum"))

        grouped = get_cached_aggregation(energy_type, ("monthly_bill_vs_consumption",), _builder)
    _perf_logger().info("monthly bill plotting columns | energy=%s | columns=%s", energy_type, list(grouped.columns))
    grouped = ensure_unique_columns(grouped, f"{energy_type}_monthly_bill_vs_consumption")
    if window and not grouped.empty:
        months = pd.to_datetime(grouped["month"]).dt.to_period("M")
        grouped = grouped.loc[months.between(window[0].to_period("M"), window[1].to_period("M"))]
    prepared = _prepared(energy_type)
    bill_signature = (
        (_bills_signature(load_electricity_bills_data()), _bills_signature(load_electricity_sharing_bills_data()))
        if energy_type == "electricity"
        else _bills_signature(load_gas_bills_data()) if energy_type == "gas" else ("gas",)
    )
    cache_key = ("monthly_bill_vs_consumption_fig", energy_type, prepared.signature, bill_signature, window)

    def _fig_builder():
        started = perf_counter()
        fig = go.Figure()
        if grouped.empty:
            return apply_dashboard_layout(fig, f"{energy_type.title()} Monthly Bill vs Consumption")
        if energy_type == "electricity" and {"supplier_bill_eur", "sharing_bill_eur", "supplier_consumption_kwh", "sharing_consumption_kwh"}.issubset(grouped.columns):
            fig.add_trace(go.Bar(x=grouped["month"], y=grouped["supplier_bill_eur"], name="Supplier bill (EUR)", marker_color="#1f3a93", opacity=0.82))
            fig.add_trace(go.Bar(x=grouped["month"], y=grouped["sharing_bill_eur"], name="Sharing bill (EUR)", marker_color="#2b9348", opacity=0.82))
            for column, label, color, width in [
                ("supplier_consumption_kwh", "Supplier billed consumption (kWh)", "#5b6ee1", 2.5),
                ("sharing_consumption_kwh", "Sharing billed consumption (kWh)", "#6abf69", 2.5),
                ("consumption_kwh", "Total billed consumption (kWh)", "#d62828", 4),
            ]:
                fig.add_trace(
                    go.Scatter(
                        x=grouped["month"],
                        y=grouped[column],
                        mode="lines+markers",
                        name=label,
                        line={"color": color, "width": width},
                        marker={"size": 8 if width == 4 else 6},
                        yaxis="y2",
                    )
                )
            fig.update_layout(barmode="stack")
        else:
            fig.add_trace(go.Bar(x=grouped["month"], y=grouped["bill_amount_eur"], name="Monthly bill (EUR)", marker_color=PALETTE[4], opacity=0.88))
            quantity_label = "Monthly consumption (m3)" if energy_type == "gas" else "Monthly consumption (kWh)"
            fig.add_trace(
                go.Scatter(
                    x=grouped["month"],
                    y=grouped["consumption_kwh"],
                    mode="lines+markers",
                    name=quantity_label,
                    line={"color": PALETTE[5], "width": 3},
                    marker={"size": 7},
                    yaxis="y2",
                )
            )
        quantity_axis = "m3" if energy_type == "gas" else "kWh"
        dates = pd.DatetimeIndex(pd.to_datetime(grouped["month"])).sort_values()
        month_labels = dates[~dates.to_period("M").duplicated()]
        tick_indices = np.linspace(0, len(month_labels) - 1, min(5, len(month_labels)), dtype=int)
        fig.update_layout(
            xaxis={
                "type": "date", "tickmode": "array", "tickvals": month_labels[tick_indices].tolist(),
                "tickformat": "%b %Y", "hoverformat": "%B %Y",
            },
            yaxis={"title": "EUR", "rangemode": "tozero"},
            yaxis2={"title": quantity_axis, "rangemode": "tozero", "overlaying": "y", "side": "right", "tickmode": "sync"},
        )
        if len(dates.unique()) == 1:
            month = dates[0]
            padding = pd.Timedelta(days=18)
            fig.update_xaxes(range=[month - padding, month + padding])
            fig.update_traces(width=padding.total_seconds() * 1000, selector={"type": "bar"})
        fig = apply_dashboard_layout(fig, f"{energy_type.title()} Monthly Bill vs Consumption")
        _log_figure_timing(f"{energy_type}_monthly_bill_consumption", started)
        return fig

    return _figure_from_cache(cache_key, _fig_builder)


def build_quality_table(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return pd.DataFrame(columns=["metric", "value"])
    duplicate_subset = [column for column in ("timestamp", "invoice_id", "source") if column in dataframe.columns]
    duplicate_count = int(dataframe.duplicated(subset=duplicate_subset).sum()) if duplicate_subset else 0
    summary = pd.DataFrame([
        {"metric": "Rows", "value": len(dataframe)},
        {"metric": "Min timestamp", "value": str(pd.to_datetime(dataframe["timestamp"]).min())},
        {"metric": "Max timestamp", "value": str(pd.to_datetime(dataframe["timestamp"]).max())},
        {"metric": "Duplicate records", "value": duplicate_count},
        {"metric": "Invoice rows", "value": int(dataframe["bill_amount_eur"].notna().sum()) if "bill_amount_eur" in dataframe.columns else 0},
    ])
    summary["value"] = summary["value"].astype("string")
    return summary


def build_source_table(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty or "source" not in dataframe.columns:
        return pd.DataFrame(columns=["source", "rows"])
    frame = dataframe.copy()
    frame["source"] = frame["source"].astype("string").fillna("unknown")
    summary = frame.groupby("source", dropna=False).size().reset_index(name="rows").sort_values("rows", ascending=False)
    summary["rows"] = summary["rows"].astype("int64")
    return summary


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
        fig.add_trace(go.Scatter(x=prepared["period_end"], y=prepared[y_column], mode="lines+markers", name=title, line={"color": color, "width": 3}, marker={"size": 7}))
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


def build_bills_component_figure(dataframe: pd.DataFrame, component_column: str, title: str, color: str) -> go.Figure:
    return build_bills_total_figure(dataframe, component_column, title, "EUR", color)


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
    quantity = pd.to_numeric(frame["consumption_kwh"], errors="coerce")
    amounts = frame.reindex(columns=["energie_consommation_jour_unit_price", "energy_amount_eur"])
    printed_tariff = pd.to_numeric(amounts["energie_consommation_jour_unit_price"], errors="coerce")
    printed_tariff = printed_tariff.where(printed_tariff <= 1, printed_tariff * 0.01)
    derived_tariff = pd.to_numeric(amounts["energy_amount_eur"], errors="coerce") / quantity.replace(0, np.nan)
    frame["_unit_price"] = printed_tariff.fillna(derived_tariff)
    frame["_quantity"] = quantity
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
        unit_price_column="all_in_eur_per_kwh",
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
    supplier_tariff_weighted = combined["supplier_usage_share"] * pd.to_numeric(combined["supplier_energy_tariff_eur_per_kwh"], errors="coerce")
    sharing_tariff_weighted = combined["sharing_usage_share"] * pd.to_numeric(combined["sharing_tariff_eur_per_kwh"], errors="coerce")
    combined["weighted_energy_tariff_eur_per_kwh"] = pd.concat([supplier_tariff_weighted, sharing_tariff_weighted], axis=1).sum(axis=1, min_count=1)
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
            return apply_dashboard_layout(fig, "Electricity Consumption: Supplier, Sharing, Total")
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
                    line={"color": color, "dash": "dash", "width": 1.8},
                )
            )
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text="kWh")
        return apply_dashboard_layout(fig, "Electricity Consumption: Supplier, Sharing, Total")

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
            return apply_dashboard_layout(fig, "Electricity Tariff EUR/kWh: Supplier, Sharing, Weighted")
        for column, label, color, width in [
            ("supplier_energy_tariff_eur_per_kwh", "Supplier", "#1f3a93", 3),
            ("sharing_tariff_eur_per_kwh", "Shared", "#2b9348", 3),
            ("weighted_energy_tariff_eur_per_kwh", "Weighted energy tariff", "#d62828", 4),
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
        return apply_dashboard_layout(fig, "Electricity Tariff EUR/kWh: Supplier, Sharing, Weighted")

    return _figure_from_cache(cache_key, _builder)


def build_combined_electricity_all_in_figure(electricity_bills: pd.DataFrame, sharing_bills: pd.DataFrame) -> go.Figure:
    combined = _combined_electricity_monthly_frame(electricity_bills, sharing_bills)
    signature = (_bills_signature(electricity_bills), _bills_signature(sharing_bills))
    cache_key = ("combined_electricity_all_in", signature)

    def _builder():
        fig = go.Figure()
        if combined.empty:
            return apply_dashboard_layout(fig, "Electricity All-in Cost EUR/kWh")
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
        return apply_dashboard_layout(fig, "Electricity All-in Cost EUR/kWh")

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
    return frame.sort_values("period_end").reset_index(drop=True)


def _supplier_energy_unit_price() -> float | None:
    monthly = _monthly_supplier_energy_tariff_incl_vat(load_electricity_bills_data())
    if monthly.empty:
        return None
    unit = pd.to_numeric(monthly["supplier_energy_tariff_ttc_eur_per_kwh"], errors="coerce").dropna()
    return float(unit.iloc[-1]) if not unit.empty else None


def build_sharing_bill_vs_consumption(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_sharing_bills_frame(dataframe)
    cache_key = ("sharing_bill_vs_consumption", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Shared Electricity Bill vs Consumption")
        fig.add_trace(go.Bar(x=prepared["period_end"], y=prepared["total_bill_eur"], name="Sharing invoice (EUR)", marker_color=PALETTE[4], opacity=0.88))
        fig.add_trace(
            go.Scatter(
                x=prepared["period_end"],
                y=prepared["shared_consumption_kwh"],
                mode="lines+markers",
                name="Shared consumption (kWh)",
                line={"color": PALETTE[5], "width": 3},
                marker={"size": 7},
                yaxis="y2",
            )
        )
        fig.update_layout(yaxis={"title": "EUR"}, yaxis2={"title": "kWh", "overlaying": "y", "side": "right"})
        fig = apply_dual_axis_alignment(fig)
        return apply_dashboard_layout(fig, "Shared Electricity Bill vs Consumption")

    return _figure_from_cache(cache_key, _builder)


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


def build_gas_field_availability_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("gas_bills_field_availability", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Gas extraction completeness by invoice")
        fields = [
            "gaz_ttc",
            "avances_facturees_ttc",
            "balance_ttc",
            "advance_tariff_eur_per_m3_htva",
            "monthly_advance_ttc",
            "total_consumption_m3",
            "cout_energie_consommation_htva",
            "reseau_redevance_fixe_htva",
            "reseau_composante_volume_htva",
            "taxe_co2_htva",
        ]
        completeness = prepared.reindex(columns=fields).notna().astype(int)
        completeness.index = prepared["month"].astype(str)
        fig.add_trace(go.Heatmap(z=completeness.to_numpy(), x=fields, y=completeness.index.tolist(), colorscale="YlGn", colorbar={"title": "Present"}))
        fig.update_xaxes(title_text="Gas invoice field")
        fig.update_yaxes(title_text="Invoice month")
        return apply_dashboard_layout(fig, "Gas extraction completeness by invoice")

    return _figure_from_cache(cache_key, _builder)


def build_bills_benchmark_figure(dataframe: pd.DataFrame, comparison_mode: str = "Monthly-compatible comparison") -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("bills_benchmark", _bills_signature(prepared), comparison_mode)

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "Billed consumption vs household benchmarks")
        x_values = prepared["period_end"]
        billed_series = prepared["consumption_kwh"]
        y_title = "kWh/month"
        if comparison_mode == "Annualized comparison":
            billed_series = prepared["consumption_kwh"].rolling(window=12, min_periods=1).sum()
            y_title = "kWh/year"
        fig.add_trace(go.Scatter(x=x_values, y=billed_series, mode="lines+markers", name="Billed consumption", line={"color": "#1f3a93", "width": 3}, marker={"size": 7}))
        for (label, annual_value), color in zip(
            HOUSEHOLD_BENCHMARKS_ANNUAL.items(),
            ["#ff7f11", "#b5179e", "#2b9348", "#d62828", "#6a4c93"],
        ):
            level = annual_value if comparison_mode == "Annualized comparison" else annual_value / 12.0
            fig.add_trace(
                go.Scatter(
                    x=x_values,
                    y=[level] * len(x_values),
                    mode="lines",
                    name=label,
                    line={"color": color, "dash": "dash", "width": 2},
                )
            )
        fig.update_xaxes(title_text="Billing month")
        fig.update_yaxes(title_text=y_title)
        return apply_dashboard_layout(fig, "Billed consumption vs household benchmarks")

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


def build_bills_field_availability_figure(dataframe: pd.DataFrame) -> go.Figure:
    prepared = _prepare_bills_frame(dataframe)
    cache_key = ("bills_field_availability", _bills_signature(prepared))

    def _builder():
        fig = go.Figure()
        if prepared.empty:
            return apply_dashboard_layout(fig, "OCR extraction completeness by month")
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
        completeness = prepared.reindex(columns=fields).notna().astype(int)
        completeness.index = prepared["month"].astype(str)
        fig.add_trace(go.Heatmap(z=completeness.to_numpy(), x=fields, y=completeness.index.tolist(), colorscale="YlGn", colorbar={"title": "Present"}))
        fig.update_xaxes(title_text="Bill field")
        fig.update_yaxes(title_text="Month")
        return apply_dashboard_layout(fig, "OCR extraction completeness by month")

    return _figure_from_cache(cache_key, _builder)
