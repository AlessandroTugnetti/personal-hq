from __future__ import annotations

import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go


PALETTE = [
    "#1f3a93",
    "#ff7f11",
    "#b5179e",
    "#2b9348",
    "#d62828",
    "#6a4c93",
    "#00bcd4",
    "#8c564b",
    "#f4b400",
    "#118ab2",
]

PERIOD_PAIR_PALETTE = [
    ("#163c8a", "#ff6f00"),
    ("#137547", "#c2185b"),
    ("#6a1b9a", "#f4b400"),
    ("#8d5524", "#00acc1"),
    ("#b71c1c", "#2e7d32"),
    ("#0d47a1", "#d81b60"),
    ("#6d4c41", "#26c6da"),
    ("#283593", "#fb8c00"),
]


def build_high_contrast_palette(count: int) -> list[str]:
    repeats = (count // len(PALETTE)) + 1
    return (PALETTE * repeats)[:count]


def get_series_color_map(series_names: list[str]) -> dict[str, str]:
    palette = build_high_contrast_palette(len(series_names))
    return {name: palette[index] for index, name in enumerate(series_names)}


def get_period_pair_colors(index: int) -> tuple[str, str]:
    return PERIOD_PAIR_PALETTE[index % len(PERIOD_PAIR_PALETTE)]


def is_mobile_view() -> bool:
    try:
        context = getattr(st, "context", None)
        headers = getattr(context, "headers", None) if context is not None else None
        if headers is None:
            return False
        user_agent = headers.get("User-Agent", "") or headers.get("user-agent", "")
        agent = str(user_agent).lower()
        return any(token in agent for token in ("iphone", "android", "mobile", "ipad"))
    except Exception:
        return False


def _figure_density_score(fig: go.Figure) -> tuple[set[str], int]:
    trace_types: set[str] = set()
    max_points = 0
    for trace in fig.data:
        trace_type = str(getattr(trace, "type", "") or "")
        if trace_type:
            trace_types.add(trace_type)
        x_values = getattr(trace, "x", None)
        y_values = getattr(trace, "y", None)
        point_count = 0
        if x_values is not None:
            try:
                point_count = len(x_values)
            except TypeError:
                point_count = 0
        elif y_values is not None:
            try:
                point_count = len(y_values)
            except TypeError:
                point_count = 0
        max_points = max(max_points, point_count)
    return trace_types, max_points


def get_responsive_plot_height(fig: go.Figure) -> int:
    if not is_mobile_view():
        return 660
    trace_types, max_points = _figure_density_score(fig)
    if "heatmap" in trace_types:
        return 500
    if max_points >= 80 or len(fig.data) >= 8:
        return 520
    if max_points >= 40 or len(fig.data) >= 4:
        return 480
    return 420


def get_plotly_config() -> dict[str, object]:
    mobile_view = is_mobile_view()
    config: dict[str, object] = {
        "responsive": True,
        "displaylogo": False,
        "scrollZoom": False,
    }
    if mobile_view:
        config.update(
            {
                "displayModeBar": False,
            }
        )
    else:
        config.update(
            {
                "displayModeBar": "hover",
                "modeBarButtonsToRemove": [
                    "lasso2d",
                    "select2d",
                    "autoScale2d",
                    "toggleSpikelines",
                ],
            }
        )
    return config




def apply_dashboard_layout(fig: go.Figure, title_text: str) -> go.Figure:
    mobile_view = is_mobile_view()
    plot_height = get_responsive_plot_height(fig)
    title = {
        "text": title_text,
        "x": 0.01,
        "xanchor": "left",
        "y": 0.98,
        "yanchor": "top",
        "font": {"size": 18 if mobile_view else 22, "color": "#223226"},
    }
    legend = {
        "orientation": "h",
        "x": 0.01,
        "xanchor": "left",
        "y": -0.18 if mobile_view else 1.18,
        "yanchor": "top",
        "bgcolor": "rgba(0,0,0,0)",
        "font": {"size": 10 if mobile_view else 12, "color": "#415243"},
    }
    margin = {"l": 34, "r": 8, "t": 46, "b": 54} if mobile_view else {"l": 60, "r": 40, "t": 165, "b": 70}
    fig.update_layout(
        title=title,
        legend=legend,
        margin=margin,
        height=plot_height,
        paper_bgcolor="rgba(255,255,255,0)",
        plot_bgcolor="#fbf8f2",
        font={"family": "Avenir Next, Helvetica Neue, Arial, sans-serif", "color": "#304137"},
    )
    fig.update_yaxes(
        domain=[0.0, 1.0] if mobile_view else [0.0, 0.78],
        showgrid=True,
        gridcolor="rgba(77,100,72,0.10)",
        zeroline=False,
        minor={"showgrid": False},
        mirror=False,
        linecolor="rgba(72,87,72,0.24)",
        automargin=True,
        tickfont={"size": 10 if mobile_view else 12},
        title_font={"size": 11 if mobile_view else 13},
        nticks=6 if mobile_view else None,
    )
    fig.update_xaxes(
        showgrid=False,
        linecolor="rgba(72,87,72,0.24)",
        automargin=True,
        tickfont={"size": 10 if mobile_view else 12},
        title_font={"size": 11 if mobile_view else 13},
        nticks=6 if mobile_view else None,
        ticklabeloverflow="hide past div" if mobile_view else None,
    )
    if mobile_view:
        fig.update_annotations(font={"size": 10})
    return fig


def apply_dual_axis_alignment(fig: go.Figure, n_ticks: int = 7) -> go.Figure:
    left_trace = [trace for trace in fig.data if getattr(trace, "yaxis", None) in (None, "y")]
    right_trace = [trace for trace in fig.data if getattr(trace, "yaxis", None) == "y2"]
    if not left_trace or not right_trace:
        return fig

    def _collect(traces: list[go.BaseTraceType]) -> list[float]:
        values: list[float] = []
        for trace in traces:
            raw_values = getattr(trace, "y", None)
            numeric = pd.to_numeric(pd.Series(list(raw_values) if raw_values is not None else []), errors="coerce")
            finite = numeric[numeric.notna() & np.isfinite(numeric)]
            values.extend(finite.astype(float).tolist())
        return values

    left_values = _collect(left_trace)
    right_values = _collect(right_trace)
    if not left_values or not right_values:
        return fig

    def _range(values: list[float]) -> tuple[float, float]:
        minimum = min(values)
        maximum = max(values)
        if math.isclose(minimum, maximum):
            padding = abs(minimum) * 0.05 or 1.0
            return minimum - padding, maximum + padding
        return minimum, maximum

    y1_min, y1_max = _range(left_values)
    y2_min, y2_max = _range(right_values)
    y1_ticks = np.linspace(y1_min, y1_max, max(5, n_ticks))
    y2_ticks = np.linspace(y2_min, y2_max, max(5, n_ticks)) if math.isclose(y1_min, y1_max) else y2_min + (
        (y1_ticks - y1_min) * (y2_max - y2_min) / (y1_max - y1_min)
    )
    existing_yaxis2 = fig.layout.yaxis2.to_plotly_json() if fig.layout.yaxis2 else {}

    fig.update_layout(
        yaxis={
            "range": [float(y1_min), float(y1_max)],
            "tickmode": "array",
            "tickvals": [float(value) for value in y1_ticks],
            "showgrid": True,
            "zeroline": False,
            "minor": {"showgrid": False},
            "mirror": False,
        },
        yaxis2={
            **existing_yaxis2,
            "range": [float(y2_min), float(y2_max)],
            "tickmode": "array",
            "tickvals": [float(value) for value in y2_ticks],
            "showgrid": False,
            "zeroline": False,
            "minor": {"showgrid": False},
            "mirror": False,
        },
    )
    return fig
