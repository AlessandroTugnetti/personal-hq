"""Read the private ledger and compare reported payroll periods."""
from collections import defaultdict
import json

from config.paths import get_paths
from app.milestones import local_milestones


def month_key(serial):
    return f"{serial // 12:04d}-{serial % 12 + 1:02d}"


def month_serial(period):
    year, month = map(int, period.split("-"))
    return 12 * year + month - 1


def totals(statement):
    amounts = statement["totals"]
    groups = defaultdict(int)
    for line in statement["lines"]:
        groups[line["group"]] += line["amount"]
    base = sum(line["amount"] for line in statement["lines"] if line["component"] == "0001")
    return {
        **amounts, "base": base, "other_earnings": amounts["gross"] - base,
        "social": -groups["Social contributions"], "withholding": -groups["Withholding"],
        "credits": groups["Tax credits"], "recalculations": groups["Recalculations"],
        "after_net": groups["After net"], "taxable": amounts["taxable"] + amounts.get("taxable_np", 0),
    }


def month_comparison(statement, prior):
    components = {line["component"]: line for line in statement["lines"]}
    previous = {line["component"]: line for line in prior["lines"]} if prior else {}
    rows = []
    for component in dict.fromkeys([*components, *previous]):
        current = components.get(component)
        earlier = previous.get(component)
        amount = current["amount"] if current else 0
        change = amount - (earlier["amount"] if earlier else 0) if prior else None
        rows.append({**(current or earlier), "amount": amount, "change": change, "present": bool(current)})
    return {"period": statement["period"], "previous": prior["period"] if prior else None,
            "salary_index": statement["salary_index"],
            "totals": statement["totals"], "lines": rows}


def payroll_view(ledger, period=None):
    statements = {row["period"]: row for row in ledger["months"]}
    if not statements:
        return {"message": "Import payslips to see payroll history."}
    monthly = {key: totals(statement) for key, statement in statements.items()}
    start, end = min(monthly), max(monthly)
    timeline = [month_key(month) for month in range(month_serial(start), month_serial(end) + 1)]
    history = []
    grouped = defaultdict(list)
    for key in timeline:
        current = monthly.get(key)
        prior = monthly.get(month_key(month_serial(key) - 1))
        if current:
            grouped[int(key[:4])].append(current)
        history.append({"period": key, "amounts": current,
                        "change": current["paid"] - prior["paid"] if current and prior else None})

    certificates = {record["year"]: record for record in ledger["certificates"]}
    annual = []
    for year in sorted(grouped.keys() | certificates.keys(), reverse=True):
        records = grouped[year]
        summed = {key: sum(record[key] for record in records) for key in
                  ("base", "other_earnings", "gross", "social", "withholding", "credits",
                   "recalculations", "net", "after_net", "paid", "taxable")}
        certified = certificates.get(year, {}).get("amounts", {})
        matched = [(entry, monthly[f"{year - 1}-{key[5:]}"])
                   for key, entry in monthly.items()
                   if key.startswith(f"{year}-") and f"{year - 1}-{key[5:]}" in monthly]
        annual.append({"year": year, "matched_months": len(matched),
                       "paid_change": sum(current["paid"] - prior["paid"] for current, prior in matched)
                       if matched else None, "months": len(records), "amounts": summed if records else None,
                       "certificate": certified,
                       "difference": {key: summed[key] - amount for key, amount in certified.items()}
                       if len(records) == 12 else {}})

    series = {}
    for key, statement in statements.items():
        for line in statement["lines"]:
            entry = series.setdefault(line["component"], {"label": line["label"], "amounts": {}})
            entry["amounts"][key] = line["amount"]
    components = [
        {"label": entry["label"], "points": [
            entry["amounts"].get(key, 0) if key in statements else None for key in timeline
        ]} for entry in series.values()
    ]
    selected = statements.get(period, statements[end])
    comparison = month_comparison(selected, statements.get(month_key(month_serial(selected["period"]) - 1)))
    return {"start": start, "end": end, "month_count": len(statements), "history": history,
            "annual": annual, "comparison": comparison, "components": components,
            "documents": ledger["documents"]}


def overview(query):
    path = get_paths().data_dir / "income" / "ledger.json"
    try:
        with path.open(encoding="utf-8") as file:
            ledger = json.load(file)
    except FileNotFoundError:
        return {"message": "No payroll records have been imported on this computer."}
    view = payroll_view(ledger, query.get("period"))
    if "history" in view:
        view["milestones"] = local_milestones("income")
    return view
