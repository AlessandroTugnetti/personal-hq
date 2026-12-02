"""Dates that give context to charts without changing the underlying series."""
from datetime import date
import json

import pandas as pd

from config.paths import get_paths


def local_milestones(section):
    path = get_paths().data_dir / "timeline.json"
    try:
        records = json.loads(path.read_text(encoding="utf-8")).get(section, [])
        for record in records:
            day = record["date"]
            date.fromisoformat(day + "-01" if len(day) == 7 else day)
            if not isinstance(record["label"], str) or not record["label"].strip():
                raise ValueError("Missing timeline label")
            if "note" in record and not isinstance(record["note"], str):
                raise ValueError("Invalid timeline note")
        return sorted(records, key=lambda record: record["date"])
    except FileNotFoundError:
        return []
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        raise ValueError("Check timeline.json in the private data directory.") from exc


def supplier_milestones(frame, configured):
    """Use the first billed period for each explicit change of supplier."""
    events = {}
    for row in frame.to_dict("records"):
        start = pd.to_datetime(row.get("period_start"), errors="coerce")
        if pd.isna(start):
            continue
        account = row.get("account_json")
        try:
            account = json.loads(account) if isinstance(account, str) else account
        except ValueError:
            account = {}
        provider = account.get("provider") if isinstance(account, dict) else None
        if not isinstance(provider, str) or not provider.strip():
            provider = "Enovos" if str(row.get("source")) == "enovos_gas_monthly_advance_pdf" else row.get("provider")
        if isinstance(provider, str) and provider.strip():
            day = start.date().isoformat()
            events[day] = {"date": day, "label": provider.strip(), "note": "First billed period"}

    # A recorded contract date or month takes precedence over an invoice estimate.
    for record in configured:
        day = record["date"]
        events = {key: event for key, event in events.items()
                  if not (key.startswith(day[:7]) and
                          supplier_name(event["label"]) == supplier_name(record["label"]))}
        events[day] = record

    transitions = []
    for day in sorted(events):
        event = events[day]
        if not transitions or supplier_name(event["label"]) != supplier_name(transitions[-1]["label"]):
            transitions.append(event)
    return transitions


def supplier_name(label):
    # Some bills carry both the billing brand and the supplier in parentheses.
    return label.rsplit("(", 1)[-1].rstrip(")").strip().casefold()


def annotate(figure, entries, *, active_at_start=False, include_earlier=False, date_axis=False):
    if entries:
        figure.update_layout(meta={
            **(figure.layout.meta or {}),
            "milestones": entries,
            "active_milestone": active_at_start,
            "earlier_milestones": include_earlier,
            "date_axis": date_axis,
        })
    return figure
