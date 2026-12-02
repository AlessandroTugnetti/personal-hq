"""Send the data and axis labels needed to render the dashboard charts."""
from collections import Counter
from datetime import date
import math

import numpy as np
import pandas as pd


def chart_data(figure):
    layout = figure.layout
    metadata = layout.meta or {}
    measure_units = metadata.get("measure_units", {})
    series = []
    categories = {}
    for trace in figure.data:
        if trace.x is None or trace.y is None:
            continue
        values = {}
        occurrences = Counter()
        for x, y in zip(trace.x, trace.y):
            if pd.isna(x):
                continue
            label = pd.Timestamp(x).strftime("%Y-%m-%d") if isinstance(x, (date, np.datetime64)) else str(x)
            value = float(y) if pd.notna(y) else None
            key = (label, occurrences[label])
            occurrences[label] += 1
            values[key] = value if value is not None and math.isfinite(value) else None
        if not any(value is not None for value in values.values()):
            continue
        categories.update(dict.fromkeys(values))
        bar = trace.type == "bar"
        series.append({
            "name": trace.name or layout.title.text or "Value",
            "type": "bar" if bar else "line",
            "axis": int(trace.yaxis == "y2"),
            "reference": not bar and trace.line.dash == "dash" and trace.opacity is not None,
            "opacity": trace.opacity,
            "stack": (trace.offsetgroup or "total") if bar and layout.barmode in {"stack", "relative"} else None,
            "values": values,
        })
        if trace.name in measure_units:
            series[-1]["unit"] = measure_units[trace.name]
        if not bar and trace.line.shape == "hv":
            series[-1]["step"] = "end"
        if not bar and metadata.get("budget") and trace.line.color:
            series[-1].update(lineWidth=trace.line.width, color=trace.line.color, dashed=trace.line.dash == "dash")
    labels = list(categories)
    if labels and all(label[:4].isdigit() and label[4:5] == "-" for label, _ in labels):
        labels.sort()
    for item in series:
        values = item.pop("values")
        item["points"] = [values.get(label) for label in labels]
    axes = [layout.yaxis.title.text or ""]
    if any(item["axis"] == 1 for item in series):
        axes.append(layout.yaxis2.title.text or "")
    chart = {"title": layout.title.text or "", "glossary": metadata.get("glossary"),
            "timeline": metadata.get("timeline", False), "axes": axes,
            "categories": [label for label, _ in labels], "series": series}
    if metadata.get("milestones"):
        chart.update(milestones=metadata["milestones"], activeMilestone=metadata.get("active_milestone", False),
                     earlierMilestones=metadata.get("earlier_milestones", False))
        if metadata.get("date_axis"):
            chart["timeline"] = all(occurrence == 0 and len(label) == 10 and label[4:5] == "-"
                                    for label, occurrence in labels)
    for option in ("budget", "day_ticks", "month_ticks"):
        if metadata.get(option):
            chart[option] = True
    return chart
