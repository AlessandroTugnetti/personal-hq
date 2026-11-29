"""Import Copernico statements and request forms into a private local ledger."""
from __future__ import annotations

from contextlib import closing, contextmanager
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


def italian_day(value):
    return datetime.strptime(value, "%d/%m/%Y").date().isoformat()


def italian_amount(value):
    return value.replace(".", "").replace(",", ".")


def copernico_pdf(content):
    with pdfplumber.open(BytesIO(content)) as pdf:
        lines = [
            " ".join(line.split())
            for page in pdf.pages
            for line in (page.extract_text() or "").splitlines()
        ]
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
        return f"Imported {len(rows)} requests as unconfirmed." if inserted.rowcount else "This request form is already imported."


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


def overview(_query):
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
    return {
        "statement_day": statement_day, "total": str(total),
        "positions": sorted(positions, key=lambda row: Decimal(row["value"]), reverse=True),
        "requests": [{"day": day, **row} for day, entries in requests for row in json.loads(entries)],
        "figures": figures, "priced_funds": len({isin for isin, _ in plotted}),
    }
