"""Import investment statements, requests and prices into a private local ledger."""
from __future__ import annotations

from calendar import monthrange
from contextlib import closing, contextmanager
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO, StringIO
import csv
import json
import re
import sqlite3

import pdfplumber
import plotly.graph_objects as go

from app.milestones import annotate, local_milestones
from config.settings import load_settings

ISIN = r"[A-Z]{2}[A-Z0-9]{9}[0-9]"
ITALIAN_DATE = r"\d{2}/\d{2}/\d{4}"
ITALIAN_NUMBER = r"[+-]?\d[\d.]*,\d{2,6}"
POSITION = re.compile(
    rf"^\S+\s+(?P<name>.+?)\s+(?P<isin>{ISIN})\s+(?P<currency>[A-Z]{{3}})\s+"
    rf"(?P<net>{ITALIAN_NUMBER})\s+(?P<subscribed>{ITALIAN_DATE})\s+(?P<value>{ITALIAN_NUMBER})$"
)
REQUEST = re.compile(
    rf"^\S+\s+(?P<isin>{ISIN})\s+(?P<name>.+?)\s+(?P<amount>{ITALIAN_NUMBER})"
    rf"(?:\s+(?P<units>{ITALIAN_NUMBER}|\d+))?$"
)
ORDER_TYPES = {
    "rimborso parziale": "Partial redemption",
    "rimborso totale": "Full redemption",
    "sottoscrizione": "Subscription",
}
PENSION_HEADER = re.compile(r"^Extrait S-Pension$", re.I | re.M)
PENSION_CONTRACT = re.compile(r"^concerne:\s*contrat S-Pension n[°º]\s*(\d[\d. /-]*)$", re.I | re.M)
PENSION_VALUE = re.compile(
    rf"^Valeur actuelle du contrat S-Pension au (\d{{2}}\.\d{{2}}\.\d{{4}})\s*:\s*({ITALIAN_NUMBER}) EUR$",
    re.I | re.M,
)
PENSION_CONTRIBUTION = re.compile(rf"^Montant du versement\s*:\s*({ITALIAN_NUMBER}) EUR$", re.M)
PENSION_NAV = re.compile(rf"^Prix d[’']une part\s*:\s*({ITALIAN_NUMBER}) EUR$", re.M)


def italian_day(value):
    return datetime.strptime(value, "%d/%m/%Y").date().isoformat()


def italian_amount(value):
    return value.replace(".", "").replace(",", ".")


def pdf_pages(content):
    with pdfplumber.open(BytesIO(content)) as pdf:
        for page in pdf.pages:
            lines = (page.extract_text() or "").splitlines()
            page.close()
            yield [" ".join(line.split()) for line in lines]


def copernico_pdf(content):
    lines = [line for page in pdf_pages(content) for line in page]
    text = "\n".join(lines)
    statement_date = re.search(rf"\bData stampa\s*:\s*({ITALIAN_DATE})\b", text, re.I)
    if statement_date and "Controvalore in" in text and "FO FONDI" in text:
        positions = []
        for line in lines:
            if not re.search(rf"\b{ISIN}\b.*\b{ITALIAN_DATE}\b", line):
                continue
            match = POSITION.fullmatch(line)
            if not match:
                raise ValueError("A Copernico position row could not be read. No data was imported.")
            row = match.groupdict()
            row.update(net=italian_amount(row["net"]), value=italian_amount(row["value"]),
                       subscribed=italian_day(row["subscribed"]))
            positions.append(row)
        if positions:
            return "statement", italian_day(statement_date[1]), positions

    request_dates = set(re.findall(rf"\bLuogo e data\s*:.*?\b({ITALIAN_DATE})\b", text, re.I))
    if len(request_dates) == 1 and "N° pratica ISIN e descrizione comparto" in text:
        rows = []
        order_type = None
        for line in lines:
            if line.lower() in ORDER_TYPES:
                order_type = ORDER_TYPES[line.lower()]
            if not order_type or not re.match(rf"^\S+\s+{ISIN}\b", line):
                continue
            match = REQUEST.fullmatch(line)
            if not match:
                raise ValueError("A Copernico request row could not be read. No data was imported.")
            row = match.groupdict()
            row.update(kind=order_type, amount=italian_amount(row["amount"]),
                       units=italian_amount(row["units"]) if row["units"] else None)
            rows.append(row)
        if rows:
            return "request", italian_day(request_dates.pop()), rows

    raise ValueError("Choose a Copernico position statement or a Modulo Unico Fondi request. Recommendations and MiFID profiles do not contain new ledger entries.")


def pension_pdf(content):
    records = {}
    contracts = set()
    for index, lines in enumerate(pdf_pages(content), start=1):
        text = "\n".join(lines)
        if not PENSION_HEADER.search(text):
            continue
        contract = PENSION_CONTRACT.search(text)
        values = PENSION_VALUE.findall(text)
        contributions = PENSION_CONTRIBUTION.findall(text)
        prices = PENSION_NAV.findall(text)
        subscriptions = [line.upper() for line in lines if line.startswith("Souscription ")]
        if (not contract or len(values) != 1 or len(contributions) != 1 or len(prices) != 1
                or subscriptions != ["SOUSCRIPTION LUX-PENSION 100%"]):
            raise ValueError(f"Page {index} needs one LUX-PENSION 100% contribution, unit price and contract value.")
        contracts.add(re.sub(r"\D", "", contract[1]))
        stamp, value = values[0]
        day = italian_day(stamp.replace(".", "/"))
        record = tuple(italian_amount(amount) for amount in (value, contributions[0], prices[0]))
        contract_value, contribution, nav = map(Decimal, record)
        if contract_value < 0 or contribution <= 0 or nav <= 0:
            raise ValueError(f"Invalid pension amounts on page {index}.")
        if records.setdefault(day, record) != record:
            raise ValueError(f"The pension statements have conflicting values for {day}.")
    if not records:
        raise ValueError("Choose a text-based Spuerkeess S-Pension statement PDF.")
    if len(contracts) != 1:
        raise ValueError("Choose statements for one S-Pension contract.")
    return sha256(contracts.pop().encode()).hexdigest(), records


@contextmanager
def ledger(*, write=False):
    folder = load_settings().paths.data_dir / "investments"
    path = folder / "portfolio.sqlite3"
    if not write and not path.exists():
        yield None
        return
    if write:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        if write:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS statements (day TEXT PRIMARY KEY, positions TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (digest TEXT PRIMARY KEY, day TEXT NOT NULL, entries TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS quotes (
                    isin TEXT NOT NULL, day TEXT NOT NULL, nav REAL NOT NULL,
                    currency TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (isin, day)
                );
                CREATE TABLE IF NOT EXISTS pension_statements (
                    day TEXT PRIMARY KEY, contract_hash TEXT NOT NULL, value TEXT NOT NULL,
                    contribution TEXT NOT NULL, nav TEXT NOT NULL
                );
            """)
        else:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'statements'").fetchone():
                yield None
                return
        yield db


def import_pdf(content):
    kind, day, rows = copernico_pdf(content)
    payload = json.dumps(rows, sort_keys=True, ensure_ascii=False)
    with ledger(write=True) as db:
        if kind == "statement":
            current = db.execute("SELECT positions FROM statements WHERE day = ?", (day,)).fetchone()
            if current and current[0] == payload:
                return "This position statement is already imported."
            db.execute("INSERT OR REPLACE INTO statements VALUES (?, ?)", (day, payload))
            return f"Imported {len(rows)} positions from the {day} statement."
        digest = sha256(f"{day}:{payload}".encode()).hexdigest()
        inserted = db.execute("INSERT OR IGNORE INTO requests VALUES (?, ?, ?)", (digest, day, payload))
        return f"Imported {len(rows)} order requests." if inserted.rowcount else "This request form is already imported."


def import_pension_pdf(content):
    contract_hash, records = pension_pdf(content)
    with ledger(write=True) as db:
        contract = db.execute("SELECT contract_hash FROM pension_statements LIMIT 1").fetchone()
        if contract and contract[0] != contract_hash:
            raise ValueError("This installation already tracks a different S-Pension contract.")
        existing = {day: (value, contribution, nav) for day, value, contribution, nav in db.execute(
            "SELECT day, value, contribution, nav FROM pension_statements"
        )}
        if any(day in existing and existing[day] != record for day, record in records.items()):
            raise ValueError("These pension statements conflict with amounts already saved for the same date.")
        new = [(day, contract_hash, *record) for day, record in records.items() if day not in existing]
        db.executemany("INSERT INTO pension_statements VALUES (?, ?, ?, ?, ?)", new)
    return f"Imported {len(new):,} pension statements." if new else "These pension statements are already imported."


def import_nav(content):
    reader = csv.DictReader(StringIO(content.decode("utf-8-sig"), newline=""))
    if not {"isin", "date", "nav", "currency"} <= set(reader.fieldnames or ()):
        raise ValueError("Use a CSV with isin, date, nav and currency columns. Source is optional.")
    quotes = {}
    currencies = {}
    for row in reader:
        isin = (row["isin"] or "").strip().upper()
        currency = (row["currency"] or "").strip().upper()
        stamp = (row["date"] or "").strip()
        source = (row.get("source") or "").strip()
        try:
            nav = Decimal((row["nav"] or "").strip())
            valid = (re.fullmatch(ISIN, isin) and re.fullmatch(r"[A-Z]{3}", currency)
                     and date.fromisoformat(stamp).isoformat() == stamp
                     and nav.is_finite() and Decimal("0.000001") <= nav <= Decimal("100000000000")
                     and len(source) <= 350 and None not in row)
        except (ValueError, InvalidOperation):
            valid = False
        if not valid:
            raise ValueError(f"Check the ISIN, date, positive NAV and three-letter currency on CSV row {reader.line_num}.")
        if currencies.setdefault(isin, currency) != currency:
            raise ValueError("Use one quote currency per ISIN.")
        quote = float(nav), currency, source
        if quotes.setdefault((isin, stamp), quote) != quote:
            raise ValueError(f"Conflicting prices on CSV row {reader.line_num}.")
    if not quotes:
        raise ValueError("The CSV contains no prices.")
    with ledger(write=True) as db:
        for isin, currency in currencies.items():
            if db.execute("SELECT 1 FROM quotes WHERE isin = ? AND currency <> ? LIMIT 1",
                          (isin, currency)).fetchone():
                raise ValueError("A version of this ISIN is already tracked in another quote currency.")
        db.executemany("INSERT OR REPLACE INTO quotes VALUES (?, ?, ?, ?, ?)",
                       ((isin, day, *values) for (isin, day), values in quotes.items()))
    return f"Saved {len(quotes):,} NAV observations."


def pension_start(statement_day, bank_movements):
    dates = [day for provider, day, cents in bank_movements if provider == "pension" and cents > 0]
    if statement_day:
        dates.append(statement_day)
    return [{"date": min(dates), "label": "Spuerkeess S-Pension", "note": "First documented pension record"}] if dates else []


def pension_overview(bank_movements=()):
    with ledger() as db:
        ready = db is not None and db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'pension_statements'"
        ).fetchone()
        rows = db.execute(
            "SELECT day, value, contribution, nav FROM pension_statements ORDER BY day"
        ).fetchall() if ready else []
    if not rows:
        return {"statements": [], "figures": []}

    dates, values, contributions, prices = zip(*rows)
    baseline = Decimal(prices[0])
    returns = [float(100 * (Decimal(price) / baseline - 1)) for price in prices]
    figures = []
    if len(rows) > 1:
        balance = go.Figure(layout=dict(
            title="Pension contract value", yaxis_title="EUR",
            meta={"timeline": True, "glossary": "The contract value reported on each statement date. Changes include contributions and market movements. Some months may be missing."},
        ))
        balance.add_scatter(name="Contract value", mode="lines", x=dates, y=list(map(float, values)))
        performance = go.Figure(layout=dict(
            title="LUX-PENSION fund performance", yaxis_title="NAV change (%)",
            meta={"timeline": True, "glossary": "Change in the fund’s EUR unit price since the earliest imported statement. Personal contributions and fees are excluded."},
        ))
        performance.add_scatter(name="LUX-PENSION 100%", mode="lines", x=dates, y=returns)
        figures = [balance, performance]
        start = pension_start(dates[0], bank_movements)
        for figure in figures:
            annotate(figure, start, include_earlier=True)
    return {
        "statements": [dict(day=day, value=value, contribution=contribution, nav=nav)
                       for day, value, contribution, nav in reversed(rows)],
        "documented_contributions": str(sum(map(Decimal, contributions))),
        "fund_change": returns[-1] if figures else None,
        "first_day": dates[0],
        "figures": figures,
    }


def copernico_start(positions, contributions):
    dates = [position["subscribed"] for position in positions if position.get("subscribed")]
    dates.extend(contributions)
    if not dates:
        return []
    return [{"date": min(dates), "label": "Copernico SIM", "note": "First documented investment"}]


def overview(query, bank_movements=()):
    if query.get("provider") == "pension":
        return pension_overview(bank_movements)
    with ledger() as db:
        statements = [] if db is None else db.execute("SELECT * FROM statements ORDER BY day").fetchall()
        requests = [] if db is None else db.execute("SELECT day, entries FROM requests ORDER BY day DESC, digest").fetchall()
        quotes = [] if db is None else db.execute("SELECT * FROM quotes ORDER BY day").fetchall()

    snapshots = [
        (day, sum((Decimal(row["value"]) for row in json.loads(rows)), Decimal(0)))
        for day, rows in statements
    ]
    positions = json.loads(statements[-1][1]) if statements else []
    statement_day, total = snapshots[-1] if snapshots else (None, Decimal(0))
    values = dict(snapshots)
    contributions, withdrawals = Counter(), Counter()
    for provider, day, cents in bank_movements:
        if provider == "copernico" and cents > 0:
            contributions[day] += cents
        elif provider == "copernico" and cents < 0:
            withdrawals[day] -= cents
    statement_history = [
        dict(day=day, value=str(values[day]) if day in values else None,
             contribution=str(Decimal(contributions[day]) / 100) if day in contributions else None,
             withdrawal=str(Decimal(withdrawals[day]) / 100) if day in withdrawals else None)
        for day in sorted(values.keys() | contributions.keys() | withdrawals.keys(), reverse=True)
    ]
    cumulative = go.Figure(layout=dict(
        title="Fund performance since subscription", yaxis_title="NAV change (%)",
        meta={"timeline": True, "glossary": "Change in each fund’s NAV in its quote currency, starting at the first available quote on or after subscription. Excludes your cash flows, personal fees and currency conversion. Check the first quote date under each position."},
    ))
    plotted = set()
    for position in positions:
        isin, subscribed = position["isin"], position["subscribed"]
        prices = [(day, nav, currency, source) for fund, day, nav, currency, source in quotes
                  if fund == isin and day >= subscribed]
        position["weight"] = float(100 * Decimal(position["value"]) / total) if total > 0 else None
        position["nav"] = None
        if len(prices) < 2:
            continue
        start, baseline, currency, _ = prices[0]
        end, latest, _, _ = prices[-1]
        position["nav"] = {"from": start, "through": end, "currency": currency,
                           "change": (latest / baseline - 1) * 100,
                           "sources": sorted({source for _, _, _, source in prices if source})}
        if (isin, start) in plotted:
            continue
        plotted.add((isin, start))
        name = f"{position['name']} · {currency}"
        if sum(other["isin"] == isin for other in positions) > 1:
            name += f" · {start}"
        cumulative.add_scatter(name=name, mode="lines", x=[point[0] for point in prices],
                               y=[(point[1] / baseline - 1) * 100 for point in prices])
    figures = [cumulative] if plotted else []
    if len(snapshots) > 1:
        recorded = go.Figure(layout=dict(
            title="Statement values over time", yaxis_title="EUR",
            meta={"timeline": True, "glossary": "Total Copernico position value on each statement date. Changes include contributions, withdrawals and market movements."},
        ))
        recorded.add_scatter(name="Position value", mode="lines", x=[row[0] for row in snapshots],
                             y=[float(row[1]) for row in snapshots])
        figures.append(recorded)
    start = copernico_start((position for _, rows in statements for position in json.loads(rows)), contributions)
    for figure in figures:
        annotate(figure, start, include_earlier=True)
    return {
        "statement_day": statement_day, "total": str(total),
        "statement_history": statement_history,
        "positions": sorted(positions, key=lambda row: Decimal(row["value"]), reverse=True),
        "requests": [{"day": day, **row} for day, entries in requests for row in json.loads(entries)],
        "figures": figures, "priced_funds": len({isin for isin, _ in plotted}),
    }


def portfolio_overview(bank_movements):
    """Combine reported values and documented cash flows across providers."""
    with ledger() as db:
        statements = [] if db is None else db.execute("SELECT day, positions FROM statements ORDER BY day").fetchall()
        pension = [] if db is None or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'pension_statements'").fetchone() else db.execute(
            "SELECT day, value, contribution FROM pension_statements ORDER BY day").fetchall()

    statement = statements[-1] if statements else None
    sources = {
        "copernico": ("Copernico SIM", statement[0] if statement else None,
                      sum((Decimal(row["value"]) for row in json.loads(statement[1])), Decimal(0))
                      if statement else None),
        "pension": ("Pension plan", pension[-1][0] if pension else None,
                    Decimal(pension[-1][1]) if pension else None),
    }
    pension_flows = [(day, Decimal(amount)) for day, _, amount in pension]
    unmatched_pension = pension_flows.copy()
    movements = [("pension", day, amount, "Pension statement") for day, amount in pension_flows if amount]
    for provider, day, cents in bank_movements:
        if provider == "other_funds":
            sources.setdefault(provider, ("Other funds", None, None))
        amount = Decimal(cents) / 100
        if provider == "pension" and amount > 0:
            matching = [(abs((date.fromisoformat(day) - date.fromisoformat(booked)).days), index)
                        for index, (booked, contribution) in enumerate(unmatched_pension) if amount == contribution]
            if matching:
                days, index = min(matching)
                if days <= 7:
                    unmatched_pension.pop(index)
                    continue
        movements.append((provider, day, amount, "Bank transaction"))

    total = sum((value for _, _, value in sources.values() if value is not None), Decimal(0))
    invested = defaultdict(Decimal)
    withdrawn = defaultdict(Decimal)
    monthly = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for provider, day, amount, _ in movements:
        if amount > 0:
            invested[provider] += amount
            monthly[day[:7]][0] += amount
        else:
            withdrawn[provider] -= amount
            monthly[day[:7]][1] -= amount
    figures = []
    if monthly:
        first, last = min(monthly), max(monthly)
        month = date.fromisoformat(first + "-01")
        timeline, deposits, withdrawals, net = [], [], [], []
        balance = Decimal(0)
        while month.isoformat()[:7] <= last:
            timeline.append(month.replace(day=monthrange(month.year, month.month)[1]).isoformat())
            deposit, withdrawal = monthly.get(month.isoformat()[:7], (Decimal(0), Decimal(0)))
            balance += deposit - withdrawal
            deposits.append(float(deposit))
            withdrawals.append(-float(withdrawal))
            net.append(float(balance))
            month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
        flow = go.Figure(layout=dict(title="Investment cash flows", yaxis_title="EUR", barmode="relative", meta={
            "glossary": "Bars show monthly contributions and withdrawals. The line accumulates recorded contributions minus withdrawals. Fund price changes and order requests are excluded."}))
        flow.add_bar(name="Invested", x=timeline, y=deposits)
        flow.add_bar(name="Withdrawn", x=timeline, y=withdrawals)
        flow.add_scatter(name="Cumulative net invested", x=timeline, y=net, mode="lines")
        starts = copernico_start((position for _, rows in statements for position in json.loads(rows)),
                                 [day for provider, day, cents in bank_movements if provider == "copernico" and cents > 0])
        starts.extend(pension_start(pension[0][0] if pension else None, bank_movements))
        figures.append(annotate(flow, [*starts, *local_milestones("investments")], include_earlier=True, date_axis=True))

    return {
        "total": str(total) if any(day for _, day, _ in sources.values()) else None,
        "invested": str(sum(invested.values())),
        "withdrawn": str(sum(withdrawn.values())),
        "sources": [dict(provider=provider, name=name, day=day, value=str(value) if value is not None else None,
                         cash_flow_only=provider == "other_funds",
                         weight=float(100 * value / total) if value is not None and total else None,
                         invested=str(invested[provider]), withdrawn=str(withdrawn[provider]),
                         movement_count=sum(movement[0] == provider for movement in movements))
                    for provider, (name, day, value) in sources.items()],
        "movements": [dict(provider=sources[provider][0], day=day, amount=str(amount), evidence=evidence)
                      for provider, day, amount, evidence in sorted(movements, key=lambda row: row[1], reverse=True)],
        "figures": figures,
    }
