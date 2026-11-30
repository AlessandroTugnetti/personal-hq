"""Reconcile and organize EUR bank transactions in the owner's local ledger."""
from __future__ import annotations

from calendar import monthrange
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import csv
import json
import re
import sqlite3
import unicodedata

import plotly.graph_objects as go

from app.investments import pdf_pages
from config.settings import load_settings

UNCATEGORIZED = "Uncategorized"
TRANSFER = "Transfer between own accounts"
PENSION = "Investment · S-Pension"
PENDING_PENSION = "Possible S-Pension credit · pending reconciliation"
COPERNICO = "Investment · Copernico SIM"
REIMBURSEMENTS = "Reimbursements"
TUTORING = "Tutoring and babysitting"
PSYCHOLOGY = "Health · Psychology"
DENTAL = "Health · Dental"
LEGACY_INVESTMENTS = "Legacy investment cash flows"
INCOME_TAX = "Income tax payment"
ADMINISTRATIVE_FEES = "Administrative fees"
FINES = "Fines"
CONFIRMED_COUNTERPARTY = "Confirmed counterparty"
RECONCILE_COUNTERPARTY = "Confirmed counterparty, pending cross-account reconciliation"
INVESTMENTS = {PENSION: "pension", COPERNICO: "copernico"}
COMMON = (UNCATEGORIZED, TRANSFER, *INVESTMENTS)
INCOME = (*COMMON, PENDING_PENSION, REIMBURSEMENTS, TUTORING, LEGACY_INVESTMENTS, "Salary", "Housing assistance", "Tax refund",
          "Gifts and support", "Interest", "Other income")
EXPENSES = (*COMMON, REIMBURSEMENTS, LEGACY_INVESTMENTS, FINES, "Housing", "Utilities", "Groceries", "Dining and canteen",
            "Transport", "Health", PSYCHOLOGY, DENTAL, "Education", "Shopping", "Subscriptions", "Cash withdrawal",
            "Bank fees", INCOME_TAX, "Tax and government", ADMINISTRATIVE_FEES, "Gifts and support", "Other expenses")
STAMP = r"\d{2}\.\d{2}\.\d{4}"
IBAN = r"LU\d{2}(?: ?[A-Z0-9]{4}){4}"
PERIOD = re.compile(rf"Date Libellé Extrait \d+ : ({STAMP}) - ({STAMP}) Date valeur Montant en EUR")
ACCOUNT = re.compile(rf"COMPTE .+ EN EUR : IBAN ({IBAN})")
CONTINUATION = re.compile(rf"Date Libellé \(Suite\) Compte : IBAN ({IBAN}) Date valeur Montant en EUR")
MONEY = r"(\d+(?:[ .]\d{3})*,\d{2})([+-])"
BALANCE = re.compile(rf"(Ancien|Nouveau) Solde {MONEY}")
TRANSACTION = re.compile(rf"(\d{{2}}\.\d{{2}}\.\d{{2}}) (.+?) \d{{2}}\.\d{{2}}\.\d{{2}} {MONEY}")
CSV_AMOUNT = re.compile(r"[+-]?\d{1,12}(?:\.\d{1,2})?")
TRANSFER_PARTY = re.compile(r"VIREMENT\b.*? (?:DE LA PART DE|EN FAVEUR DE) (.+)")
PARTY_TITLE = re.compile(r"^(?:MR AN MRS |(?:(?:M|MM|MME|MR|MRS) )+)")


def digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def normalized(text):
    text = unicodedata.normalize("NFKD", text.upper())
    return " ".join("".join(char if char.isalnum() else " " for char in text
                            if not unicodedata.combining(char)).split())


def counterparty_key(name):
    return " ".join(sorted(PARTY_TITLE.sub("", normalized(name)).split()))


def counterparty_override(rules, description, cents):
    if rules and (match := TRANSFER_PARTY.fullmatch(normalized(description))):
        return rules.get((counterparty_key(match[1]), cents > 0))
    return None


def account_identity(text, bank="Bank account"):
    text = " ".join(text.split())
    if not text or len(text) > 120:
        raise ValueError("Enter a short account label or a Luxembourg IBAN.")
    compact = text.replace(" ", "").upper()
    if re.fullmatch(IBAN, compact):
        return digest("iban", compact), f"{bank} · •••• {compact[-4:]}"
    return digest("label", text.casefold()), text


def cents_fr(amount, sign):
    return int(re.sub(r"\D", "", amount)) * (-1 if sign == "-" else 1)


def classify(description, memo, amount, holder):
    label = normalized(description)
    purpose = normalized(memo)
    text = f"{label} {purpose}"
    if "SOUSCRIPTIONS PREVOYANCE VIEILLESSE" in text or "PLAN PREV VIEILLESSE" in text:
        return PENSION, "Pension contribution or withdrawal"
    if "COPERNICO SIM" in text:
        return COPERNICO, "Copernico investment movement"
    if "VIREMENT ENTRE COMPTES" in label:
        return TRANSFER, "Bank-labeled own-account transfer"
    if amount > 0:
        if "AIDES LOGEMENT" in text:
            return "Housing assistance", "State housing assistance"
        if "RECETTES DES CONTRIBUTIONS" in label and re.search(r"\b(IMPOT|REMBOURSEMENT)\b", purpose):
            return "Tax refund", "Tax administration refund"
        if re.search(r"\b(SALAIRE|PAYROLL)\b", purpose):
            return "Salary", "Payment memo identifies wages"
        if label == "VERSEMENT" or label.startswith("VERSEMENT ESPECES"):
            return UNCATEGORIZED, "Deposit source unclear"
        if "RECETTES DES CONTRIBUTIONS" in label:
            return UNCATEGORIZED, "Tax administration credit"
    else:
        if label == "ARRETE DE COMPTE":
            return "Bank fees", "Bank account settlement"
        if label.startswith("RETRAIT") and "ESPECES" in label:
            return "Cash withdrawal", "Cash use unknown"
        if "POLICE" in label and ("SNAT" in label or "GRAND DUCALE" in label):
            return "Tax and government", "Police or government payment"
        if "RESTOPOLIS" in text:
            return "Dining and canteen", "Restopolis"
        if re.search(r"\b(LOYER|RENT)\b", purpose):
            return "Housing", "Payment memo identifies rent"
    if holder and all(re.search(rf"\b{re.escape(word)}\b", label) for word in holder.split()):
        return UNCATEGORIZED, "Possible own-account transfer"
    if any(name in label for name in ("RAPYD", "AION", "MANGOPAY", "CUSTOM HOUSE", "N26")):
        return UNCATEGORIZED, "Bank or payment intermediary"
    if label.startswith("VIREMENT"):
        return UNCATEGORIZED, "Transfer purpose unclear"
    return UNCATEGORIZED, "Purpose unclear"


def statement_rows(content):
    """Read current-account tables, ignoring notices and reconciling every statement."""
    periods = {}
    active = None
    for page_no, page in enumerate(pdf_pages(content), start=1):
        header = next((line for line in page if line.startswith("Date Libellé ")), "")
        if not header:
            continue
        primary = PERIOD.fullmatch(header)
        continuation = CONTINUATION.fullmatch(header)
        if primary:
            if active is not None:
                raise ValueError(f"A statement before page {page_no} has no closing balance.")
            iban = next((match[1] for line in page if (match := ACCOUNT.fullmatch(line))), None)
            if iban is None:
                raise ValueError(f"No EUR account identifier was found on page {page_no}.")
            account, name = account_identity(iban, "Spuerkeess")
            start, end = (datetime.strptime(value, "%d.%m.%Y").date().isoformat() for value in primary.groups())
            if start > end:
                raise ValueError(f"Invalid statement period on page {page_no}.")
            holder = next((normalized(line.partition(":")[2])
                           for line in page if line.startswith("TITULAIRE :")), "")
            active = ((account, name, start, end), holder, [])
            opening = None
        elif continuation:
            if active is None or account_identity(continuation[1])[0] != active[0][0]:
                raise ValueError(f"The continuation on page {page_no} has no matching statement.")
        else:
            raise ValueError(f"The account table on page {page_no} could not be read.")

        period, holder, rows = active
        for line in page[page.index(header) + 1:]:
            balance = BALANCE.fullmatch(line)
            if balance:
                value = cents_fr(*balance.groups()[1:])
                if balance[1] == "Ancien":
                    if not primary or opening is not None or rows:
                        raise ValueError(f"Unexpected opening balance on page {page_no}.")
                    opening = value
                    continue
                if opening is None or opening + sum(row[3] for row in rows) != value:
                    raise ValueError(f"The statement ending on page {page_no} does not reconcile.")
                if periods.setdefault(period, rows) != rows:
                    raise ValueError(f"Conflicting tables for the statement ending on page {page_no}.")
                active = None
                break
            if re.match(r"^\d{2}\.\d{2}\.\d{2}\b", line):
                match = TRANSACTION.fullmatch(line)
                if not match or opening is None:
                    raise ValueError(f"A transaction on page {page_no} could not be read.")
                day = datetime.strptime(match[1], "%d.%m.%y").date().isoformat()
                if not period[2] <= day <= period[3]:
                    raise ValueError(f"A transaction falls outside the statement period on page {page_no}.")
                rows.append([day, match[2], "", cents_fr(match[3], match[4]), holder])
            elif rows and re.match(r"^Communication\s*:", line):
                rows[-1][2] = line.partition(":")[2].strip()
    if active is not None:
        raise ValueError("The final account statement has no closing balance.")
    if not periods:
        raise ValueError("Choose a text-based Spuerkeess EUR bank statement PDF.")
    return periods


def csv_rows(content):
    reader = csv.DictReader(StringIO(content.decode("utf-8-sig")))
    if not {"account", "date", "description", "amount"} <= set(reader.fieldnames or ()):
        raise ValueError("CSV headers must include account, date, description and amount.")
    periods = defaultdict(list)
    for line, row in enumerate(reader, start=2):
        account, name = account_identity(row["account"] or "")
        day = row["date"] or ""
        description = " ".join((row["description"] or "").split())
        amount = row["amount"] or ""
        if (date.fromisoformat(day).isoformat() != day or not description or len(description) > 500
                or not CSV_AMOUNT.fullmatch(amount) or (row.get("currency") or "EUR") != "EUR"):
            raise ValueError(f"Invalid date, description, or signed EUR amount on CSV line {line}.")
        periods[account, name, day, day].append([day, description, "", int(Decimal(amount) * 100), ""])
    if not periods:
        raise ValueError("The CSV does not contain any transactions.")
    return periods


@contextmanager
def ledger(*, write=False):
    folder = load_settings().paths.data_dir / "budget"
    path = folder / "ledger.sqlite3"
    if not write and not path.exists():
        yield None
        return
    if write:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        if write:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, name TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS periods (
                    account TEXT NOT NULL, first_day TEXT NOT NULL, last_day TEXT NOT NULL,
                    PRIMARY KEY (account, first_day, last_day)
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    id TEXT PRIMARY KEY, account TEXT NOT NULL, day TEXT NOT NULL,
                    description TEXT NOT NULL, memo TEXT NOT NULL, cents INTEGER NOT NULL,
                    group_id TEXT NOT NULL, suggestion TEXT NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS categories (group_id TEXT PRIMARY KEY, category TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS counterparty_rules (
                    account TEXT NOT NULL, party TEXT NOT NULL, incoming INTEGER NOT NULL,
                    category TEXT NOT NULL, reason TEXT NOT NULL,
                    PRIMARY KEY (account, party, incoming)
                );
            """)
        else:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'transactions'").fetchone():
                yield None
                return
        yield db


def save_import(periods):
    with ledger(write=True) as db:
        before = db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        rules = defaultdict(dict)
        for rule in db.execute("SELECT * FROM counterparty_rules"):
            rules[rule["account"]][rule["party"], rule["incoming"]] = rule["category"], rule["reason"]
        for (account, name, first, last), rows in periods.items():
            db.execute("INSERT OR IGNORE INTO accounts VALUES (?, ?)", (account, name))
            db.execute("INSERT OR IGNORE INTO periods VALUES (?, ?, ?)", (account, first, last))
            duplicates = Counter()
            for day, description, memo, cents, holder in rows:
                if cents == 0:
                    continue
                identity = (day, description.casefold(), memo.casefold(), cents)
                duplicates[identity] += 1
                suggestion, reason = classify(description, memo, cents, holder)
                group = digest(account, normalized(description), normalized(memo), cents > 0, suggestion, reason)
                suggestion, reason = counterparty_override(rules[account], description, cents) or (suggestion, reason)
                db.execute("INSERT OR IGNORE INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (digest(account, identity, duplicates[identity]), account, day,
                            description, memo, cents, group, suggestion, reason))
        count = db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] - before
    return f"Imported {count} new bank transactions."


def import_pdf(content):
    return save_import(statement_rows(content))


def import_csv(content):
    return save_import(csv_rows(content))


def set_counterparty_rules(account, assignments):
    """Save private (name, incoming, category, reconcile) rules and apply them to existing records."""
    rules = {}
    for name, incoming, category, reconcile in assignments:
        party = counterparty_key(name)
        if not party or category not in (INCOME if incoming else EXPENSES):
            raise ValueError("Choose a counterparty name and a category for its payment direction.")
        value = category, RECONCILE_COUNTERPARTY if reconcile else CONFIRMED_COUNTERPARTY
        if rules.setdefault((party, incoming), value) != value:
            raise ValueError("Conflicting rules for the same counterparty and direction.")

    with ledger(write=True) as db:
        if not db.execute("SELECT 1 FROM accounts WHERE id = ?", (account,)).fetchone():
            raise ValueError("Unknown account.")
        db.executemany("""
            INSERT INTO counterparty_rules VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account, party, incoming) DO UPDATE SET
                category = excluded.category, reason = excluded.reason
        """, ((account, *key, *value) for key, value in rules.items()))
        rows = db.execute("SELECT id, description, cents FROM transactions WHERE account = ?", (account,))
        updates = [(*override, row["id"]) for row in rows
                   if (override := counterparty_override(rules, row["description"], row["cents"]))]
        db.executemany("UPDATE transactions SET suggestion = ?, reason = ? WHERE id = ?", updates)


def set_category(group, category):
    with ledger(write=True) as db:
        row = db.execute("SELECT cents FROM transactions WHERE group_id = ? LIMIT 1", (group,)).fetchone()
        if row is None or category not in (INCOME if row[0] > 0 else EXPENSES):
            raise ValueError("Choose an existing transaction group and an available category.")
        db.execute("INSERT INTO categories VALUES (?, ?) ON CONFLICT(group_id) DO UPDATE SET category = excluded.category",
                   (group, category))


ROWS = """SELECT t.*, COALESCE(c.category, t.suggestion) AS category
          FROM transactions t LEFT JOIN categories c ON c.group_id = t.group_id"""


def investment_movements():
    with ledger() as db:
        rows = [] if db is None else db.execute(ROWS + " ORDER BY t.day, t.id").fetchall()
    return [(INVESTMENTS[row["category"]], row["day"], -row["cents"])
            for row in rows if row["category"] in INVESTMENTS]


def statement_months(first, last):
    cursor = date.fromisoformat(first).replace(day=1)
    while cursor.isoformat() <= last:
        yield cursor.isoformat()[:7]
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)


def cash_flow_chart(monthly, history):
    months = list(statement_months(min(monthly) + "-01", max(monthly) + "-01"))
    if history != "all":
        months = months[-int(history):]
    values = [monthly.get(month, (None, None)) for month in months]
    figure = go.Figure(layout=dict(title="Monthly cash flow", yaxis_title="EUR",
        yaxis2={"title": "% of income"}, barmode="group", meta={
            "budget": True,
            "glossary": "Booked income and expenses. The line shows spending as a share of income. Months with no income have no ratio. Gaps indicate months without imported records. Transfers between your accounts, current investment movements and pension credits awaiting reconciliation are excluded."}))
    figure.add_bar(name="Income", x=months, y=[income / 100 if income is not None else None for income, _ in values])
    figure.add_bar(name="Expenses", x=months, y=[expenses / 100 if expenses is not None else None for _, expenses in values])
    figure.add_scatter(name="Expenses / income", x=months, mode="lines", yaxis="y2",
                       y=[100 * expenses / income if income else None for income, expenses in values])
    return figure


def month_pace_chart(month, periods, daily):
    start = date.fromisoformat(month + "-01")
    following = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    last = max(date.fromisoformat(last) for first, last in periods
               if first < following.isoformat() and last >= start.isoformat())
    end = min(last, following - timedelta(days=1))
    days = []
    totals = [[], []]
    running = [0, 0]
    for offset in range((end - start).days + 1):
        stamp = (start + timedelta(days=offset)).isoformat()
        days.append(stamp)
        for direction, amount in enumerate(daily.get(stamp, (0, 0))):
            running[direction] += amount
            totals[direction].append(running[direction] / 100)
    figure = go.Figure(layout=dict(title="Income and spending by day", yaxis_title="EUR", meta={
        "budget": True, "day_ticks": True,
        "glossary": "Running total of recorded income and spending in the selected month. Flat stretches mean no new bookings in the imported data. The chart ends on the latest date covered by those imports."}))
    for label, values in zip(("Income", "Expenses"), totals):
        if len(days) == 1:
            figure.add_bar(name=label, x=days, y=values)
        else:
            figure.add_scatter(name=label, x=days, y=values, mode="lines", line_shape="hv")
    return figure


def covered_days(periods):
    coverage = defaultdict(set)
    for first, last in periods:
        cursor = date.fromisoformat(first)
        end = date.fromisoformat(last)
        while cursor <= end:
            coverage[cursor.isoformat()[:7]].add(cursor.day)
            cursor += timedelta(days=1)
    return coverage


def month_length(stamp):
    year, month = map(int, stamp.split("-"))
    return monthrange(year, month)[1]


def budget_totals(income, expenses, *, month_count=1):
    return dict(income=income / (100 * month_count), expenses=expenses / (100 * month_count),
                net=(income - expenses) / (100 * month_count),
                ratio=100 * expenses / income if income else None)


def budget_comparisons(month, monthly, daily, periods):
    coverage = covered_days(periods)
    year = int(month[:4])
    previous_year = f"{year - 1:04d}"
    previous_month = previous_year + month[4:]
    full = {stamp for stamp, days in coverage.items() if len(days) == month_length(stamp)}
    shared_days = coverage[month] & coverage[previous_month]
    comparison = None
    if month in full and previous_month in full:
        comparison = dict(current=budget_totals(*monthly[month]), prior=budget_totals(*monthly[previous_month]),
                          month=previous_month, days=None)
    elif shared_days:
        totals = []
        for stamp in (month, previous_month):
            day_totals = [daily.get(f"{stamp}-{day:02d}", (0, 0)) for day in shared_days]
            totals.append(budget_totals(*(sum(values) for values in zip(*day_totals))))
        comparison = dict(current=totals[0], prior=totals[1], month=previous_month, days=len(shared_days))

    complete = [stamp for stamp in monthly if f"{year}-01" <= stamp <= month and stamp in full]
    prior = [previous_year + stamp[4:] for stamp in complete]

    def average(stamps):
        totals = (sum(monthly[stamp][direction] for stamp in stamps) for direction in (0, 1))
        return budget_totals(*totals, month_count=len(stamps))

    averages = dict(current=average(complete) if complete else None,
                    prior=average(prior) if prior and all(stamp in full for stamp in prior) else None,
                    month_count=len(complete), through=complete[-1] if complete else None,
                    prior_year=previous_year)
    return comparison, averages


def cumulative_cash_flow(monthly):
    months = list(statement_months(min(monthly) + "-01", max(monthly) + "-01"))
    income, expenses = 0, 0
    lines = [[], [], []]
    for stamp in months:
        if stamp not in monthly:
            for points in lines:
                points.append(None)
            continue
        incoming, outgoing = monthly[stamp]
        income += incoming
        expenses += outgoing
        for points, cents in zip(lines, (income, expenses, income - expenses)):
            points.append(cents / 100)
    figure = go.Figure(layout=dict(title="Cumulative cash flow", yaxis_title="EUR", meta={
        "budget": True,
        "glossary": "Running totals from the first imported record. Net cash flow is recorded income minus spending and excludes the opening bank balance. Gaps indicate months without imported records."}))
    for label, points in zip(("Income", "Expenses", "Net cash flow"), lines):
        if len(months) == 1:
            figure.add_bar(name=label, x=months, y=points)
        else:
            figure.add_scatter(name=label, x=months, y=points, mode="lines")
    return budget_totals(income, expenses), figure


def overview(query):
    account = query.get("account") or ""
    month = query.get("month") or ""
    history = query.get("history") or "12"
    if history not in {"6", "12", "all"}:
        raise ValueError("Choose 6 months, 12 months, or all history.")
    with ledger() as db:
        accounts = [] if db is None else [dict(row) for row in db.execute("SELECT * FROM accounts ORDER BY name, id")]
        if account and all(item["id"] != account for item in accounts):
            raise ValueError("Unknown account.")
        params = (account, account)
        periods = [] if db is None else db.execute(
            "SELECT first_day, last_day FROM periods WHERE (? = '' OR account = ?)", params).fetchall()
        rows = [] if db is None else db.execute(
            ROWS + " WHERE (? = '' OR t.account = ?) ORDER BY t.day DESC, t.id", params).fetchall()

    months = {month for period in periods for month in statement_months(*period)}
    monthly = {month: [0, 0] for month in sorted(months)}
    month = month or max(months, default="")
    if month and month not in months:
        raise ValueError("Choose a month with bank records.")
    categories = (Counter(), Counter())
    daily = defaultdict(lambda: [0, 0])
    for row in rows:
        cents, category, day = row["cents"], row["category"], row["day"]
        direction = 0 if cents > 0 else 1
        stamp = day[:7]
        if category not in (TRANSFER, PENDING_PENSION) and category not in INVESTMENTS:
            monthly[stamp][direction] += abs(cents)
            daily[day][direction] += abs(cents)
            if stamp == month:
                categories[direction][category] += abs(cents)
    figures = []
    comparison = averages = lifetime = None
    if monthly:
        comparison, averages = budget_comparisons(month, monthly, daily, periods)
        totals, cumulative = cumulative_cash_flow(monthly)
        lifetime = dict(start=min(first for first, _ in periods), end=max(last for _, last in periods), **totals)
        figures = [cash_flow_chart(monthly, history), month_pace_chart(month, periods, daily), cumulative]
    breakdown = {label: [dict(name=name, amount=cents / 100)
                         for name, cents in sorted(totals.items(), key=lambda item: (-item[1], item[0]))]
                 for label, totals in zip(("income", "expenses"), categories)}
    return dict(accounts=accounts, account=account, months=list(reversed(monthly)), month=month, history=history,
                breakdown=breakdown, comparison=comparison, averages=averages, lifetime=lifetime, figures=figures,
                **budget_totals(*monthly.get(month, (0, 0))))
