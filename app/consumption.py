"""Summarize recorded meter consumption against last year's calendar periods."""
from calendar import month_abbr
from math import isfinite

import pandas as pd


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
    if "source" in frame:
        frame = frame.loc[~frame.source.astype("string").str.contains("invoice", case=False, na=False)]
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


def _buckets(readings, cutoff, period):
    frequency, grouping, labels = PERIODS[period]
    start = cutoff.to_period(frequency).start_time
    window = readings.loc[start:cutoff]
    keys = window.index.hour if grouping == "h" else window.index.day - 1 if grouping == "D" else window.index.month - 1
    totals = window.groupby(keys).sum().reindex(range(len(labels)))
    return window, [float(value) if pd.notna(value) else None for value in totals]


def summarize(frame, kind):
    readings, unit = _readings(frame, kind)
    if readings.empty:
        return {"periods": [], "message": "No consumption readings yet. Add meter data or configure Leneda, then refresh."}

    latest = readings.index[-1]
    previous = latest - pd.DateOffset(years=1)
    periods = []
    for period, (_, _, labels) in PERIODS.items():
        current, current_points = _buckets(readings, latest, period)
        if period == "day" and latest.day != previous.day:
            prior, prior_points = readings.iloc[:0], [None] * len(labels)
        else:
            prior, prior_points = _buckets(readings, previous, period)
        total = float(current.sum())
        baseline = float(prior.sum()) if not prior.empty else None
        change = 100 * (total - baseline) / baseline if baseline else None
        # Unequal coverage can happen after missed readings, a meter installation, or DST.
        coverage_differs = not prior.empty and (
            len(current) != len(prior)
            or [value is None for value in current_points] != [value is None for value in prior_points]
        )
        periods.append({
            "period": period, "total": total, "previous": baseline,
            "change": change if change is not None and isfinite(change) else None,
            "coverage_differs": coverage_differs,
            "chart": {
                "title": f"{period.title()} consumption",
                "axes": [unit],
                "categories": labels,
                "series": [
                    {"name": str(latest.year), "type": "line", "points": current_points},
                    {"name": str(previous.year), "type": "line", "points": prior_points},
                ],
                "comparison": True,
            },
        })
    return {"through": latest.isoformat(), "unit": unit, "periods": periods}
