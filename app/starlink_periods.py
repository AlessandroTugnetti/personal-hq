"""Calendar boundaries and explicitly refreshed Starlink period comparisons."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

TZ = ZoneInfo("Europe/Luxembourg")
PERIODS = ["Hour", "Day", "Week", "Month", "Year"]
METRICS = {"Mean latency": ("latency_ms", "ms"), "Maximum latency": ("max_latency_ms", "ms"),
           "Ping loss": ("loss_pct", "%"), "Worst ping loss": ("worst_loss_pct", "%"),
           "Download traffic": ("download_mbps", "Mbps"), "Upload traffic": ("upload_mbps", "Mbps"),
           "Power": ("power_w", "W"), "Full-loss seconds": ("full_drop_seconds", "seconds")}



def period_bounds(kind: str, anchor: date, hour: int = 0, fold: int = 0) -> tuple[datetime, datetime]:
    """Half-open local calendar periods; hours distinguish DST's repeated hour."""
    start = datetime(anchor.year, anchor.month, anchor.day, tzinfo=TZ)
    if kind == "Hour":
        start = start.replace(hour=hour, fold=fold)
        if datetime.fromtimestamp(start.timestamp(), TZ).replace(tzinfo=None) != start.replace(tzinfo=None):
            raise ValueError("This hour does not exist because the clock moves forward. Choose another hour.")
        return start, datetime.fromtimestamp(start.timestamp() + 3600, TZ)
    if kind == "Day":
        return start, start + timedelta(days=1)
    if kind == "Week":
        start -= timedelta(days=start.weekday())
        return start, start + timedelta(days=7)
    if kind == "Month":
        start = start.replace(day=1)
        return start, start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
    if kind == "Year":
        start = start.replace(month=1, day=1)
        return start, start.replace(year=start.year+1)
    raise ValueError("Unknown calendar period")


def period_label(kind: str, start: datetime) -> str:
    if kind == "Hour":
        return start.strftime("%d %b %Y %H:00 %z")
    if kind == "Month":
        return start.strftime("%b %Y")
    if kind == "Year":
        return start.strftime("%Y")
    return start.strftime("%d %b %Y") + (" (week)" if kind == "Week" else "")


def profile(rows: list[dict], kind: str, metric: str, day_resolution: int = 3600,
            probes: bool = False) -> pd.DataFrame:
    """Align local calendar positions and weight means by original sample counts."""
    if not rows:
        return pd.DataFrame(columns=["slot", "value"])
    frame = pd.DataFrame(rows)
    local = pd.to_datetime(frame["time_ms" if probes else "time"], unit="ms" if probes else "s", utc=True).dt.tz_convert(TZ)
    if kind == "Hour":
        frame["slot"] = local.dt.minute
        slots = list(range(60))
    elif kind == "Day":
        frame["slot"] = (local.dt.hour*3600 + local.dt.minute*60 + local.dt.second) // day_resolution
        slots = list(range(86400 // day_resolution))
    elif kind == "Week":
        frame["slot"] = local.dt.weekday
        slots = list(range(7))
    elif kind == "Month":
        frame["slot"] = local.dt.day
        slots = list(range(1, 32))
    else:
        frame["slot"] = local.dt.month
        slots = list(range(1, 13))
    groups = frame.groupby("slot", sort=True)
    if metric.startswith("max_") or metric == "worst_loss_pct":
        values = groups[metric].max()
    elif metric == "full_drop_seconds":
        values = groups[metric].sum(min_count=1)
    else:
        weights = frame["latency_samples"] if metric == "latency_ms" else frame["samples"]
        frame["weighted"] = frame[metric] * weights
        frame["weight"] = weights.where(frame[metric].notna(), 0)
        groups = frame.groupby("slot", sort=True)
        values = groups["weighted"].sum(min_count=1) / groups["weight"].sum().replace(0, float("nan"))
    # Missing periods are empty slots, not zero loss or zero latency.
    return values.reindex(slots).rename("value").rename_axis("slot").reset_index()


def axis_labels(kind: str, day_resolution: int) -> list[str]:
    if kind == "Hour":
        return [f"{m:02d}" for m in range(60)]
    if kind == "Day":
        return [f"{s//3600:02d}:{s%3600//60:02d}" for s in range(0, 86400, day_resolution)]
    if kind == "Week":
        return ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    if kind == "Month":
        return [str(d) for d in range(1, 32)]
    return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
