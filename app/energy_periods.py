from __future__ import annotations

import pandas as pd

from app.plots import WEEKDAY_ORDER
from utils.data_loader import default_metric_column


def _safe_to_datetime(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce")


def _period_bounds(anchor_date, period_name: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    anchor = pd.Timestamp(anchor_date)
    if period_name == "day":
        start = anchor.normalize()
        end = start + pd.Timedelta(days=1) - pd.Timedelta(minutes=1)
    elif period_name == "week":
        start = anchor.normalize() - pd.Timedelta(days=anchor.weekday())
        end = start + pd.Timedelta(days=7) - pd.Timedelta(minutes=1)
    elif period_name == "month":
        start = anchor.replace(day=1).normalize()
        end = start + pd.offsets.MonthBegin(1) - pd.Timedelta(minutes=1)
    else:
        start = anchor.replace(month=1, day=1).normalize()
        end = start + pd.offsets.YearBegin(1) - pd.Timedelta(minutes=1)
    return start, end


def _comparison_axis_labels(period_name: str, intraday_resolution: str) -> list[str]:
    if period_name == "day":
        if intraday_resolution == "15min":
            return [f"{hour:02d}:{minute:02d}" for hour in range(24) for minute in (0, 15, 30, 45)]
        return [f"{hour:02d}:00" for hour in range(24)]
    if period_name == "week":
        return WEEKDAY_ORDER
    if period_name == "month":
        return [str(day) for day in range(1, 32)]
    return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _build_period_frame(
    dataframe: pd.DataFrame,
    start: pd.Timestamp,
    end: pd.Timestamp,
    period_name: str,
    energy_type: str,
    intraday_resolution: str,
    metric_column: str | None = None,
) -> pd.DataFrame:
    frame = dataframe[(dataframe["timestamp"] >= start) & (dataframe["timestamp"] <= end)].copy()
    if frame.empty:
        return pd.DataFrame(columns=["x_numeric", "x_label", "value"])

    value_column = metric_column or default_metric_column(frame, energy_type)
    if value_column not in frame.columns:
        return pd.DataFrame(columns=["x_numeric", "x_label", "value"])
    frame["metric_value"] = pd.to_numeric(frame[value_column], errors="coerce")

    if period_name == "day":
        if intraday_resolution == "15min":
            frame["x_label"] = pd.to_datetime(frame["timestamp"]).dt.floor("15min").dt.strftime("%H:%M")
        else:
            frame["x_label"] = pd.to_datetime(frame["timestamp"]).dt.floor("h").dt.strftime("%H:00")
    elif period_name == "week":
        frame["x_label"] = pd.to_datetime(frame["timestamp"]).dt.day_name()
    elif period_name == "month":
        frame["x_label"] = pd.to_datetime(frame["timestamp"]).dt.day.astype(str)
    else:
        frame["x_label"] = pd.to_datetime(frame["timestamp"]).dt.month_name().str.slice(0, 3)

    grouped = frame.groupby("x_label", as_index=False)["metric_value"].mean().rename(columns={"metric_value": "value"})
    labels = _comparison_axis_labels(period_name, intraday_resolution)
    grouped["x_numeric"] = grouped["x_label"].map({label: idx for idx, label in enumerate(labels)})
    return grouped.sort_values("x_numeric")


def _prepare_intraday_profiles(
    frame: pd.DataFrame,
    *,
    energy_type: str,
    selected_days: list[pd.Timestamp],
    resolution: str,
    summary_mode: str,
    metric_column: str | None = None,
) -> list[tuple[str, pd.DataFrame]]:
    if frame.empty or not selected_days:
        return []
    day_lookup = {pd.Timestamp(day).normalize() for day in selected_days}
    working = frame.copy()
    working["day"] = _safe_to_datetime(working["timestamp"]).dt.normalize()
    working = working[working["day"].isin(day_lookup)].copy()
    if working.empty:
        return []

    value_column = metric_column or default_metric_column(working, energy_type)
    if value_column not in working.columns:
        return []
    working["value"] = pd.to_numeric(working[value_column], errors="coerce")
    timestamps = _safe_to_datetime(working["timestamp"])
    if resolution == "15min":
        labels = [f"{hour:02d}:{minute:02d}" for hour in range(24) for minute in (0, 15, 30, 45)]
        working["slot_label"] = timestamps.dt.floor("15min").dt.strftime("%H:%M")
    else:
        labels = [f"{hour:02d}:00" for hour in range(24)]
        working["slot_label"] = timestamps.dt.floor("h").dt.strftime("%H:00")
    label_map = {label: idx for idx, label in enumerate(labels)}
    working["slot_index"] = working["slot_label"].map(label_map)

    if summary_mode == "Overlay selected days":
        profiles = []
        for day in sorted(day_lookup):
            subset = working[working["day"] == day]
            grouped = subset.groupby(["slot_index", "slot_label"], as_index=False)["value"].mean()
            profiles.append((day.strftime("%Y-%m-%d"), grouped.sort_values("slot_index")))
        return profiles

    grouped = working.groupby(["slot_index", "slot_label"], as_index=False)["value"]
    if summary_mode == "Average selected days":
        aggregated = grouped.mean().rename(columns={"value": "value"})
    elif summary_mode == "Median profile":
        aggregated = grouped.median().rename(columns={"value": "value"})
    else:
        aggregated = grouped.sum().rename(columns={"value": "value"})
    return [(summary_mode, aggregated.sort_values("slot_index"))]
