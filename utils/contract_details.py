"""Contract summaries from the most recent billed period, never legacy env values."""
from __future__ import annotations

import json

import pandas as pd


def _text(value: object) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def latest_contract_details(bills: pd.DataFrame, energy: str) -> dict:
    """Select one invoice coherently; never fill gaps from another contract."""
    if bills.empty:
        return {"fields": [], "missing": [], "invoice": "", "date": ""}
    ordered = bills.copy()
    for column in ("period_end", "invoice_date"):
        ordered[f"_{column}"] = pd.to_datetime(ordered.get(column), errors="coerce")
    row = ordered.sort_values(["_period_end", "_invoice_date"], na_position="first", kind="stable").iloc[-1]
    try:
        account = json.loads(_text(row.get("account_json")) or "{}")
    except (ValueError, TypeError):
        account = {}
    if not isinstance(account, dict):
        account = {}
    # Gas's expanded ledger exposes the same fields as ordinary columns.
    for key in ("customer_no", "client_account", "meter_no", "pod", "contract_no", "contract_start"):
        if _text(row.get(key)):
            account[key] = _text(row[key])
    if energy == "gas" and _text(row.get("source")).startswith("enovos_"):
        account["provider"] = "Enovos"
    fields = []
    missing = []
    specs = [("Provider", "provider"), ("Tariff", "tariff_name"),
             ("Customer number", "customer_no"), ("Customer account", "client_account"),
             ("Installation number", "installation_no"), ("Meter number", "meter_no"),
             ("POD", "pod"), ("Contract number", "contract_no"),
             ("Contract start", "contract_start"), ("Contract end", "contract_end_date")]
    for label, key in specs:
        if energy == "gas" and key in {"installation_no", "contract_end_date"}:
            continue
        if energy == "electricity" and key in {"contract_no", "contract_start"}:
            continue
        value = _text(row.get(key)) or _text(account.get(key))
        if value and key in {"contract_start", "contract_end_date"}:
            parsed = pd.to_datetime(value, errors="coerce")
            value = parsed.strftime("%Y-%m-%d") if pd.notna(parsed) else value
        if value:
            fields.append((label, value))
        else:
            missing.append(label)
    invoice_date = row.get("_invoice_date")
    return {"fields": fields, "missing": missing, "invoice": _text(row.get("invoice_no")),
            "date": invoice_date.strftime("%Y-%m-%d") if pd.notna(invoice_date) else "",
            "identifier_source": _text(account.get("identifier_source"))}
