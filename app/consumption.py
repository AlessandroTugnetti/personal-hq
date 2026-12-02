"""Summarize recorded meter consumption against last year's calendar periods."""
from calendar import month_abbr
from math import isfinite

import pandas as pd

from utils.data_loader import THRESHOLD_KW


MEASURES = {
    "electricity": (("kWh", ("active_consumption_kwh", "consumption_kwh")),),
    "gas": (
        ("kWh", ("gas_energy_kwh", "consumption_kwh")),
        ("m³", ("gas_volume_m3",)),
        ("Nm³", ("gas_standard_volume_nm3",)),
    ),
}
PERIODS = {
    "day": ("D", "h", [f"{hour:02d}:00" for hour in range(24)]),
    "month": ("M", "D", [str(day) for day in range(1, 32)]),
    "year": ("Y", "M", list(month_abbr)[1:]),
}


def _readings(frame, kind):
    if frame.empty:
        return pd.Series(dtype=float), None
    timestamps = pd.DatetimeIndex(frame.timestamp)
    candidates = []
    for unit, aliases in MEASURES[kind]:
        readings = pd.Series(index=frame.index, dtype="float64")
        for column in aliases:
            if column in frame:
                values = pd.to_numeric(frame[column], errors="coerce").astype("float64")
                readings = readings.fillna(values.where(values.ge(0) & values.lt(float("inf"))))
        readings.index = timestamps
        readings = readings.loc[~timestamps.isna()].dropna().sort_index()
        if not readings.empty:
            candidates.append((readings, unit))
    if not candidates:
        return pd.Series(dtype=float), None
    # Prefer kWh when available for the most recent reading, then measured volume.
    return max(candidates, key=lambda candidate: candidate[0].index[-1])


def _window(readings, cutoff, period):
    frequency = PERIODS[period][0]
    return readings.loc[cutoff.to_period(frequency).start_time:cutoff]


def _points(window, period):
    _, grouping, labels = PERIODS[period]
    keys = window.index.hour if grouping == "h" else window.index.day - 1 if grouping == "D" else window.index.month - 1
    totals = window.groupby(keys).sum().reindex(range(len(labels)))
    return [float(value) if pd.notna(value) else None for value in totals]


def _matched_readings(current, prior):
    if current.empty or prior.empty:
        return current.iloc[:0], prior.iloc[:0]

    def calendar_keys(window):
        stamps = window.index
        dates = (stamps.month * 100 + stamps.day)
        times = stamps - stamps.normalize()
        keys = pd.DataFrame({"date": dates, "time": times, "timestamp": stamps, "value": window.array})
        # A repeated clock interval in autumn can only match an equally repeated interval.
        keys["occurrence"] = keys.groupby(["date", "time"]).cumcount()
        return keys

    pairs = calendar_keys(current).merge(calendar_keys(prior), on=["date", "time", "occurrence"],
                                          suffixes=("_current", "_prior"), validate="one_to_one")
    return tuple(pd.Series(pairs[f"value_{side}"].to_numpy(), index=pd.DatetimeIndex(pairs[f"timestamp_{side}"]))
                 for side in ("current", "prior"))


def _historical_peaks(readings, latest):
    history = readings.loc[readings.index.normalize() < latest.normalize()]
    if history.empty:
        return {"day": [], "month": [], "year": []}

    cadence = {}
    for year, samples in history.groupby(history.index.year):
        gaps = samples.index.to_series().diff().dropna()
        plausible = gaps.loc[gaps.gt(pd.Timedelta(0)) & gaps.le(pd.Timedelta(days=1))]
        if not plausible.empty:
            cadence[year] = plausible.value_counts().index[0].total_seconds()

    def complete_bins(frequency, seconds):
        totals = history.groupby(history.index.floor(frequency)).agg(["sum", "count"])
        interval = totals.index.year.map(cadence).to_numpy(dtype=float)
        # Leave room for a clock change, but keep partial readings from ranking as whole periods.
        complete = (interval <= seconds) & (totals["count"] * interval >= 0.95 * seconds)
        return totals.loc[complete, "sum"]

    def rank(totals, slot, labels):
        if totals.empty:
            return []
        samples = pd.DataFrame({"slot": slot, "total": totals.to_numpy(), "year": totals.index.year})
        by_year = samples.groupby(["slot", "year"], as_index=False)["total"].mean()
        by_year["weight"] = 0.5 ** ((latest.year - by_year.year) / 2)
        by_year["weighted"] = by_year.total * by_year.weight
        scores = by_year.groupby("slot")[["weighted", "weight"]].sum()
        scores["average"] = scores.weighted / scores.weight
        return [
            {"label": labels[int(index)], "average": float(value)}
            for index, value in scores.average.nlargest(3).items()
        ]

    hours = complete_bins("h", 3600)
    hours = hours.loc[(hours.index.month == latest.month) & (hours.index.dayofweek == latest.dayofweek)]
    days = complete_bins("D", 86400)
    month_days = days.loc[days.index.month == latest.month]
    months = days.groupby(days.index.to_period("M")).agg(["mean", "count"])
    months = months.loc[months["count"].ge(0.8 * months.index.days_in_month), "mean"]
    return {
        "day": rank(hours, hours.index.hour, PERIODS["day"][2]),
        "month": rank(month_days, month_days.index.day - 1, PERIODS["month"][2]),
        "year": rank(months, months.index.month - 1, PERIODS["year"][2]),
    }


def supplier_markers(changes, cutoff, period):
    stamp = cutoff.strftime("%Y-%m-%d")
    start = {"day": stamp, "month": stamp[:7] + "-01", "year": stamp[:4] + "-01-01"}[period]
    labels = PERIODS[period][2]
    markers = []
    for entry in changes:
        day = entry["date"]
        if day > stamp:
            break
        if day <= start:
            markers = [{**entry, "category": labels[0]}]
        elif period != "day" and (len(day) == 10 or period == "year"):
            category = month_abbr[int(day[5:7])] if period == "year" else str(int(day[8:10]))
            markers.append({**entry, "category": category})
    return markers


def summarize(frame, kind, supplier_changes=()):
    if "source" in frame:
        frame = frame.loc[~frame.source.astype("string").str.contains("invoice", case=False, na=False)]
    readings, unit = _readings(frame, kind)
    if readings.empty:
        return {"periods": [], "message": "No consumption readings yet. Add meter data or configure Leneda, then refresh."}

    latest = readings.index[-1]
    previous = latest - pd.DateOffset(years=1)
    peaks = _historical_peaks(readings, latest)
    periods = []
    for period, (_, _, labels) in PERIODS.items():
        current = _window(readings, latest, period)
        comparable = period != "day" or latest.day == previous.day
        prior_cutoff = previous
        if latest.day != previous.day:
            prior_cutoff = previous.normalize() + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
        prior = _window(readings, prior_cutoff, period) if comparable else readings.iloc[:0]
        matched_current, matched_prior = _matched_readings(current, prior)
        paired = not matched_prior.empty
        total = float(current.sum())
        baseline = float(matched_prior.sum()) if paired else None
        change = 100 * (float(matched_current.sum()) - baseline) / baseline if baseline else None
        matched_subset = paired and (len(matched_current) < len(current) or len(matched_prior) < len(prior))
        current_points = _points(matched_current if paired else current, period)
        series_type = "bar" if sum(point is not None for point in current_points) == 1 else "line"
        chart = {
            "title": f"{period.title()} consumption",
            "glossary": "The card total includes all readings. The consumption comparison uses calendar intervals measured in both years. Without a match, the chart shows the current series.",
            "axes": [unit], "categories": labels, "comparison": True,
            "milestones": supplier_markers(supplier_changes, latest, period),
            "series": [
                {"name": f"{latest.year} consumption", "type": series_type, "points": current_points},
            ],
        }
        if paired:
            chart["series"].append({
                "name": f"{previous.year} consumption", "type": series_type,
                "points": _points(matched_prior, period), "dashed": True,
            })
        if kind == "electricity":
            chart["glossary"] += (
                " Consumption uses the left kWh scale. The right kW scale shows the 3 kW power "
                "threshold as a reference. Identifying exceedances requires measured power."
            )
            chart["axes"].append("kW")
            chart["axisMaxima"] = [None, THRESHOLD_KW + 1]
            chart["series"].append({
                "name": "3 kW threshold", "type": "line", "axis": 1, "reference": True, "opacity": 0.72,
                "points": [THRESHOLD_KW] * len(labels),
            })
        periods.append({
            "period": period, "total": total, "previous": baseline,
            "change": change if change is not None and isfinite(change) else None,
            "matched_subset": matched_subset, "historical_peaks": peaks[period], "chart": chart,
        })
    return {"through": latest.isoformat(), "unit": unit, "periods": periods}
