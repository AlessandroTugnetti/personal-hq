"""Reconcile and organize EUR bank transactions in the owner's local ledger."""
from __future__ import annotations

from calendar import monthrange
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from itertools import chain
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
INCOMING_TRANSFERS = "Incoming transfers"
PENSION = "Investment · S-Pension"
PENDING_PENSION = "Possible S-Pension credit · pending reconciliation"
COPERNICO = "Investment · Copernico SIM"
OTHER_FUNDS = "Investment · Other funds"
REIMBURSEMENTS = "Reimbursements"
PASS_THROUGH = "Purchases on behalf of others"
RENTAL_DEPOSIT = "Rental deposit cash flows"
PERSONAL_LOAN = "Personal loan cash flows"
PENSION_FEES = "Pension service fees"
TUTORING = "Tutoring and babysitting"
PSYCHOLOGY = "Health · Psychology"
DENTAL = "Health · Dental"
LEGACY_INVESTMENTS = "Legacy investment cash flows"
INCOME_TAX = "Income tax payment"
ADMINISTRATIVE_FEES = "Administrative fees"
FINES = "Fines"
CONFIRMED_COUNTERPARTY = "Confirmed counterparty"
RECONCILE_COUNTERPARTY = "Confirmed counterparty, pending cross-account reconciliation"
INVESTMENTS = {PENSION: "pension", COPERNICO: "copernico", OTHER_FUNDS: "other_funds"}
COMMON = (UNCATEGORIZED, TRANSFER, PASS_THROUGH, RENTAL_DEPOSIT, PERSONAL_LOAN, *INVESTMENTS)
INCOME = (*COMMON, PENDING_PENSION, REIMBURSEMENTS, TUTORING, LEGACY_INVESTMENTS, "Salary", "Housing assistance", "Tax refund",
          "Gifts and support", "Interest", "Unemployment benefits", "Other income")
EXPENSES = (*COMMON, REIMBURSEMENTS, LEGACY_INVESTMENTS, FINES, "Housing", "Utilities", "Groceries", "Dining and canteen",
            "Transport", "Health", PSYCHOLOGY, DENTAL, "Education", "Shopping", "Subscriptions", "Cash withdrawal",
            "Bank fees", PENSION_FEES, "Insurance", "Pets", "Home and garden", INCOME_TAX, "Tax and government",
            ADMINISTRATIVE_FEES, "Gifts and support", "Travel", "Leisure", "Telecom", "Other expenses")
STAMP = r"\d{2}\.\d{2}\.\d{4}"
IBAN = r"LU\d{2}(?: ?[A-Z0-9]{4}){4}"
PERIOD = re.compile(rf"Date Libellé Extrait \d+ : ({STAMP}) - ({STAMP}) Date valeur Montant en EUR")
ACCOUNT = re.compile(rf"COMPTE .+ EN EUR : IBAN ({IBAN})")
CONTINUATION = re.compile(rf"Date Libellé \(Suite\) Compte : IBAN ({IBAN}) Date valeur Montant en EUR")
MONEY = r"(\d+(?:[ .]\d{3})*,\d{2})([+-])"
BALANCE = re.compile(rf"(Ancien|Nouveau) Solde {MONEY}")
TRANSACTION = re.compile(rf"(\d{{2}}\.\d{{2}}\.\d{{2}}) (.+?) \d{{2}}\.\d{{2}}\.\d{{2}} {MONEY}")
CSV_AMOUNT = re.compile(r"[+-]?\d{1,12}(?:\.\d{1,2})?")
# Report in hundredths of a cent so percentage shares add up before display rounding.
REPORT_UNITS_PER_EURO = 10_000
TRANSFER_PARTY = re.compile(r"VIREMENT\b.*? (?:DE LA PART DE|EN FAVEUR DE) (.+)")
PARTY_TITLE = re.compile(r"^(?:MR AN MRS |(?:(?:M|MM|MME|MR|MRS) )+)")
BGL_DATE = r"\d{2}/\d{2}/\d{4}"
BGL_ACCOUNT = re.compile(rf"COMPTE .+? IBAN ({IBAN}) \(EUR\) au ({BGL_DATE})")
BGL_BALANCE = re.compile(rf"Solde\s*(?:créditeur|débiteur)\s*au\s*({BGL_DATE}) {MONEY}")
BGL_TRANSACTION = re.compile(rf"({BGL_DATE}) (.+?) {MONEY} {BGL_DATE}")
BGL_PARTY = re.compile(r"Donneur\s*d'ordre (.+)|Bénéficiaire (.+)")
N26_HEADER = "Description Booking Date Amount"
N26_PERIOD = re.compile(rf"({STAMP}) until ({STAMP})")
N26_ACCOUNT = re.compile(r"IBAN: ([A-Z]{2}\d{2}[A-Z0-9]{11,30}) • BIC: [A-Z0-9]{8,11}")
N26_EUR = r"([+-]?)(\d+(?:[ .]\d{3})*,\d{2})\s*€"
N26_TRANSACTION = re.compile(rf"(.+?) ({STAMP}) {N26_EUR}")
N26_TOTAL = re.compile(rf"(Previous balance|Outgoing transactions|Incoming transactions|Your new balance) {N26_EUR}")
N26_CARD = re.compile(r"^Mastercard • ([\w &]+?)(?= Original amount|$)")
N26_CARD_EXPENSES = {
    "Bars & Restaurants": "Dining and canteen", "Car": "Transport", "Education": "Education",
    "Groceries": "Groceries", "Healthcare & Drug Stores": "Health", "Leisure": "Leisure",
    "Shopping": "Shopping", "Transport": "Transport",
}


def digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def normalized(text):
    text = unicodedata.normalize("NFKD", text.upper())
    return " ".join("".join(char if char.isalnum() else " " for char in text
                            if not unicodedata.combining(char)).split())


def counterparty_key(name):
    return " ".join(sorted(PARTY_TITLE.sub("", normalized(name)).split()))


def merchant_key(description):
    return "merchant:" + " ".join(description.casefold().split())


def counterparty_override(rules, description, cents):
    if not rules:
        return None
    match = TRANSFER_PARTY.fullmatch(normalized(description))
    key = counterparty_key(match[1]) if match else merchant_key(description)
    return rules.get((key, cents > 0))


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
    if amount < 0 and (
        ("PAGAMENTO MENSILE PAC FONDO" in purpose and "DIRECT DEBITS" in purpose)
        or ("SOTTOSCRIZIONE FONDI" in purpose and "OUTGOING TRANSFERS" in purpose)
    ):
        return OTHER_FUNDS, "Bank memo identifies a fund subscription"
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
        if label.replace(" ", "") in {
            "ARRETEDECOMPTE", "TENUEDECOMPTE", "ACHATHORSUE", "FAVISNONEXEC", "FRTRANENTSPEC",
        }:
            return "Bank fees", "Bank account settlement"
        if label.startswith("RETRAIT") and "ESPECES" in label:
            return "Cash withdrawal", "Cash use unknown"
        if "POLICE" in label and ("SNAT" in label or "GRAND DUCALE" in label):
            return "Tax and government", "Police or government payment"
        if "RESTOPOLIS" in text:
            return "Dining and canteen", "Restopolis"
        if re.search(r"\b(LOYER|RENT)\b", purpose):
            return "Housing", "Payment memo identifies rent"
        if (card := N26_CARD.match(memo)) and card[1] in N26_CARD_EXPENSES:
            return N26_CARD_EXPENSES[card[1]], "N26 card category"
    if holder and all(re.search(rf"\b{re.escape(word)}\b", label) for word in holder.split()):
        return UNCATEGORIZED, "Possible own-account transfer"
    if any(name in label for name in ("RAPYD", "AION", "MANGOPAY", "CUSTOM HOUSE", "N26")):
        return UNCATEGORIZED, "Bank or payment intermediary"
    if label.startswith("VIREMENT"):
        return UNCATEGORIZED, "Transfer purpose unclear"
    return UNCATEGORIZED, "Purpose unclear"


def statement_rows(content):
    pages = enumerate(pdf_pages(content), start=1)
    for page_no, page in pages:
        if "Account Activity" in page and N26_HEADER in page:
            return n26_statement_rows(chain([(page_no, page)], pages))
        if any(line.endswith("EXTRAIT DE COMPTE") for line in page):
            return bgl_statement_rows(chain([(page_no, page)], pages))
        if any(line.startswith("Date Libellé ") for line in page):
            return spuerkeess_statement_rows(chain([(page_no, page)], pages))
    raise ValueError("Choose a text-based Spuerkeess, BGL BNP Paribas or N26 EUR bank statement PDF.")


def spuerkeess_statement_rows(pages):
    """Read current-account tables, ignoring notices and reconciling every statement."""
    periods = {}
    active = None
    for page_no, page in pages:
        if any(line.endswith("EXTRAIT DE COMPTE") for line in page):
            raise ValueError("Import Spuerkeess and BGL statements in separate files.")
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


def bgl_statement_rows(pages):
    def iso_day(value):
        return datetime.strptime(value, "%d/%m/%Y").date().isoformat()

    periods = {}
    active = None
    for page_no, page in pages:
        if any(line.startswith("Date Libellé ") for line in page):
            raise ValueError("Import Spuerkeess and BGL statements in separate files.")
        if not any(line.endswith("EXTRAIT DE COMPTE") for line in page):
            continue
        account_line = next((match for line in page if (match := BGL_ACCOUNT.fullmatch(line))), None)
        start_line = next((match for line in page if (match := re.fullmatch(rf"du ({BGL_DATE})", line))), None)
        header = next((index for index, line in enumerate(page)
                       if re.fullmatch(r"Date Nature\s*opération Montant Date\s*valeur", line)), None)
        if not account_line or not start_line or header is None:
            raise ValueError(f"The BGL statement header on page {page_no} could not be read.")

        account, name = account_identity(account_line[1], "BGL BNP Paribas")
        first, last = iso_day(start_line[1]), iso_day(account_line[2])
        period = (account, name, first, last)
        if first > last or (active is not None and active != period):
            raise ValueError(f"A BGL statement before page {page_no} has no matching closing balance.")

        for line in page[header + 1:]:
            if balance := BGL_BALANCE.fullmatch(line):
                balance_day = iso_day(balance[1])
                value = cents_fr(balance[2], balance[3])
                if active is None and balance_day < first:
                    active, opening, rows = period, value, []
                    continue
                if active is None or balance_day != last or opening + sum(row[3] for row in rows) != value:
                    raise ValueError(f"The BGL statement ending on page {page_no} does not reconcile.")
                if periods.setdefault(period, rows) != rows:
                    raise ValueError(f"Conflicting BGL statements ending on page {page_no}.")
                active = None
                break
            if re.match(rf"^{BGL_DATE}\b", line):
                match = BGL_TRANSACTION.fullmatch(line)
                if not match or active is None or not first <= (day := iso_day(match[1])) <= last:
                    raise ValueError(f"A BGL transaction on page {page_no} could not be read.")
                rows.append([day, match[2], "", cents_fr(match[3], match[4]), ""])
                reading_memo = False
            elif active is not None and rows:
                row = rows[-1]
                if party := BGL_PARTY.fullmatch(line):
                    prefix = "Virement de la part de" if party[1] else "Virement en faveur de"
                    row[1] = f"{prefix} {party[1] or party[2]}"
                elif line.startswith("Communication "):
                    row[2] = line.removeprefix("Communication ")
                    reading_memo = True
                elif line.startswith(("Référence ", "Date", "Auprès", "Compte", "Votre")):
                    reading_memo = False
                elif reading_memo:
                    row[2] += f" {line}"
    if active is not None or not periods:
        raise ValueError("The BGL PDF contains an incomplete statement.")
    return periods


def n26_statement_rows(pages):
    """Read a single EUR Account Activity export and reconcile its signed totals."""
    rows, totals = [], {}
    period = iban = None
    for page_no, page in pages:
        if "Account Activity" not in page:
            continue
        dates = next((match.groups() for line in page if (match := N26_PERIOD.fullmatch(line))), None)
        footer = next((i for i, line in enumerate(page) if line.endswith(" Issued on")), None)
        account = None if footer is None else next(
            (match[1] for line in page[footer + 1:] if (match := N26_ACCOUNT.fullmatch(line))), None
        )
        if not dates or not account or period not in (None, dates) or iban not in (None, account):
            raise ValueError(f"The N26 account or statement dates change on page {page_no}.")
        period, iban = dates, account
        if N26_HEADER not in page:
            for line in page:
                if match := N26_TOTAL.fullmatch(line):
                    key, sign, amount = match.groups()
                    value = cents_fr(amount, sign)
                    if key in totals:
                        raise ValueError(f"Repeated N26 summary total on page {page_no}.")
                    totals[key] = value
            continue

        first, last = (datetime.strptime(stamp, "%d.%m.%Y").date().isoformat() for stamp in period)
        holder = normalized(page[footer].removesuffix(" Issued on"))
        pending = None
        details = []
        for line in page[page.index(N26_HEADER) + 1:footer]:
            if match := N26_TRANSACTION.fullmatch(line):
                description, booking, sign, amount = match.groups()
                day = datetime.strptime(booking, "%d.%m.%Y").date().isoformat()
                if pending or not first <= day <= last or not sign:
                    raise ValueError(f"An N26 transaction on page {page_no} could not be read.")
                pending = day, description, cents_fr(amount, sign)
            elif line.startswith("Value Date ") and pending:
                day, description, cents = pending
                rows.append([day, description, " ".join(details), cents, holder])
                pending, details = None, []
            elif pending:
                details.append(line)
            elif line:
                raise ValueError(f"Unexpected N26 transaction text on page {page_no}.")
        if pending:
            raise ValueError(f"An N26 transaction on page {page_no} has no value date.")
    if (not rows or len(totals) != 4
            or sum(row[3] for row in rows if row[3] > 0) != totals.get("Incoming transactions")
            or sum(row[3] for row in rows if row[3] < 0) != totals.get("Outgoing transactions")
            or totals["Previous balance"] + sum(row[3] for row in rows) != totals["Your new balance"]):
        raise ValueError("The N26 statement does not reconcile to its listed totals and balance.")
    return {(digest("iban", iban), f"N26 · •••• {iban[-4:]}", first, last): rows}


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


def set_counterparty_rules(account, assignments, *, merchants=False):
    """Apply private rules by transfer party or by exact card statement description."""
    rules = {}
    for name, incoming, category, reconcile in assignments:
        party = merchant_key(name) if merchants and name.strip() else counterparty_key(name)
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


def personal_shares():
    path = load_settings().paths.data_dir / "budget" / "shares.json"
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, {}
    except (ValueError, OSError) as exc:
        raise ValueError("Check budget/shares.json in the private data directory.") from exc
    if not isinstance(policy, dict) or policy.keys() - {"accounts", "transactions"}:
        raise ValueError("Budget shares must define accounts or transactions.")
    accounts, transactions = (policy.get(key, {}) for key in ("accounts", "transactions"))
    for shares in (accounts, transactions):
        if not isinstance(shares, dict) or any(type(share) is not int or not 0 <= share <= 100
                                                for share in shares.values()):
            raise ValueError("Budget shares must be whole percentages from 0 to 100.")
    return accounts, transactions


def statement_months(first, last):
    cursor = date.fromisoformat(first).replace(day=1)
    while cursor.isoformat() <= last:
        yield cursor.isoformat()[:7]
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)


def cash_flow_chart(monthly, year, *, funded):
    last_month = max(stamp for stamp in monthly if stamp.startswith(year))
    months = list(statement_months(f"{year}-01-01", last_month + "-01"))
    basis = ("Income includes incoming account transfers for this account."
             if funded else "Income and expenses use your share of each account and exclude account transfers.")
    figure = go.Figure(layout=dict(title="Monthly cash flow", yaxis_title="EUR", meta={
        "budget": True, "month_ticks": True,
        "glossary": f"{basis} Solid lines show the selected year. Dashed lines show the previous year "
        "through the same month. Each point shows the total recorded for that month. "
        "A partial statement month may show a partial total. Gaps indicate missing statements."}))
    for compared_year in (year, f"{int(year) - 1:04d}"):
        amounts = [monthly.get(compared_year + stamp[4:]) for stamp in months]
        for direction, (label, color) in enumerate((("Income", "#48d8b4"), ("Expenses", "#a497fd"))):
            figure.add_scatter(
                name=f"{label} · {compared_year}", x=months, mode="lines",
                y=[amount[direction] / REPORT_UNITS_PER_EURO if amount is not None else None for amount in amounts],
                line=dict(color=color, width=3.5 if compared_year == year else 2.5,
                          dash="solid" if compared_year == year else "dash"),
            )
    return figure


def month_pace_chart(month, covered, daily, *, funded):
    days = []
    totals = [[], []]
    running = [0, 0]
    for day in range(min(covered), max(covered) + 1):
        stamp = f"{month}-{day:02d}"
        days.append(stamp)
        for direction, amount in enumerate(daily.get(stamp, (0, 0, 0))[:2]):
            running[direction] += amount
            totals[direction].append(running[direction] / REPORT_UNITS_PER_EURO if day in covered else None)
    transfer_note = " Income includes incoming account transfers." if funded else ""
    figure = go.Figure(layout=dict(title="Income and expenses by day", yaxis_title="EUR", meta={
        "budget": True, "day_ticks": True,
        "glossary": "Running totals of income and expenses in the selected month."
        f"{transfer_note} Gaps mark days without imported statements."}))
    isolated_days = any(day - 1 not in covered and day + 1 not in covered for day in covered)
    for label, values in zip(("Income", "Expenses"), totals):
        if isolated_days:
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


def budget_totals(income, expenses, transfers_out=0, *, month_count=1):
    units = REPORT_UNITS_PER_EURO * month_count
    return dict(income=income / units, expenses=expenses / units,
                net=(income - expenses - transfers_out) / units,
                ratio=100 * expenses / income if income else None)


def budget_comparisons(month, monthly, daily, coverage, rows):
    year = int(month[:4])
    previous_year = f"{year - 1:04d}"
    previous_month = previous_year + month[4:]
    full = {stamp for stamp, days in coverage.items() if len(days) == month_length(stamp)}
    shared_days = coverage[month] & coverage.get(previous_month, set())
    comparison = None
    category_expenses = (Counter(), Counter())
    if month in full and previous_month in full:
        comparison = dict(current=budget_totals(*monthly[month]), prior=budget_totals(*monthly[previous_month]),
                          month=previous_month, days=None)
    elif shared_days:
        totals = []
        for stamp in (month, previous_month):
            day_totals = [daily.get(f"{stamp}-{day:02d}", (0, 0, 0)) for day in shared_days]
            totals.append(budget_totals(*(sum(values) for values in zip(*day_totals))))
        comparison = dict(current=totals[0], prior=totals[1], month=previous_month, days=len(shared_days))

    if comparison:
        for _, day, direction, category, amount in rows:
            stamp = day[:7]
            if direction == 1 and stamp in (month, previous_month):
                if comparison["days"] is None or int(day[8:]) in shared_days:
                    category_expenses[int(stamp == previous_month)][category] += amount

    complete = [stamp for stamp in monthly if f"{year}-01" <= stamp <= month and stamp in full]
    prior = [previous_year + stamp[4:] for stamp in complete]

    def average(stamps):
        totals = (sum(values) for values in zip(*(monthly[stamp] for stamp in stamps)))
        return budget_totals(*totals, month_count=len(stamps))

    averages = dict(current=average(complete) if complete else None,
                    prior=average(prior) if prior and all(stamp in full for stamp in prior) else None,
                    month_count=len(complete), through=complete[-1] if complete else None,
                    prior_year=previous_year)
    return comparison, averages, category_expenses


def cumulative_cash_flow(monthly, *, funded):
    formula = "income minus expenses and outgoing transfers" if funded else "income minus expenses"
    transfer_note = " Income includes incoming account transfers." if funded else ""
    months = list(statement_months(min(monthly) + "-01", max(monthly) + "-01"))
    income, expenses, transfers_out = 0, 0, 0
    lines = [[], [], []]
    for stamp in months:
        if stamp not in monthly:
            for points in lines:
                points.append(None)
            continue
        incoming, spending, sent = monthly[stamp]
        income += incoming
        expenses += spending
        transfers_out += sent
        for points, cents in zip(lines, (income, expenses, income - expenses - transfers_out)):
            points.append(cents / REPORT_UNITS_PER_EURO)
    figure = go.Figure(layout=dict(title="Cumulative cash flow", yaxis_title="EUR", meta={
        "budget": True,
        "glossary": f"Running totals from the first statement. Net cash flow is {formula}."
        f"{transfer_note} The opening bank balance is excluded. Gaps indicate months without imported records."}))
    for label, points in zip(("Income", "Expenses", "Net cash flow"), lines):
        if len(months) == 1:
            figure.add_bar(name=label, x=months, y=points)
        else:
            figure.add_scatter(name=label, x=months, y=points, mode="lines")
    return budget_totals(income, expenses, transfers_out), figure


def complete_statement_months(year, coverage):
    starts = {bank: min(months) for bank, months in coverage.items() if months}
    complete = {}
    for month in range(1, 13):
        stamp = f"{year}-{month:02d}"
        active = {bank for bank, start in starts.items() if start <= stamp}
        days = month_length(stamp)
        if active and all(len(coverage[bank].get(stamp, ())) == days for bank in active):
            complete[stamp] = active
    return complete


def annual_category_averages(year, coverage, rows):
    current_months = complete_statement_months(year, coverage)
    if not current_months:
        return None
    prior_year = f"{int(year) - 1:04d}"
    prior_months = complete_statement_months(prior_year, coverage)
    matched_now = {stamp for stamp, banks in current_months.items() if banks == prior_months.get(prior_year + stamp[4:])}
    matched_prior = {prior_year + stamp[4:] for stamp in matched_now}
    actual, current, prior = [(Counter(), Counter()) for _ in range(3)]
    for _, day, direction, category, amount in rows:
        if direction == 2:
            continue
        stamp = day[:7]
        if stamp in current_months:
            actual[direction][category] += amount
        if stamp in matched_now:
            current[direction][category] += amount
        if stamp in matched_prior:
            prior[direction][category] += amount
    month_count, compared_months = len(current_months), len(matched_now)
    units = REPORT_UNITS_PER_EURO * month_count
    comparable_units = REPORT_UNITS_PER_EURO * compared_months
    result = dict(month_count=month_count, compared_months=compared_months, breakdown={})
    for direction, label in enumerate(("income", "expenses")):
        amounts = actual[direction]
        names = sorted(amounts.keys() | prior[direction].keys(), key=lambda name: (-amounts[name], name))
        result[label] = sum(amounts.values()) / units
        result["breakdown"][label] = [
            dict(name=name, amount=amounts[name] / units,
                 current=current[direction][name] / comparable_units if compared_months else None,
                 prior=prior[direction][name] / comparable_units if compared_months else None)
            for name in names
        ]
    return result


def annual_budget(year, years, coverage, rows):
    pairs = {}
    compared_years = set()
    for bank, months in coverage.items():
        pairs[bank] = {}
        for stamp, days in months.items():
            earlier = f"{int(stamp[:4]) - 1:04d}{stamp[4:]}"
            shared = days & months.get(earlier, set())
            if shared:
                pairs[bank][stamp] = shared
                compared_years.add(stamp[:4])

    totals = (Counter(), Counter(), Counter())
    matched_now = defaultdict(lambda: (Counter(), Counter(), Counter()))
    matched_before = defaultdict(lambda: (Counter(), Counter(), Counter()))
    category_names = (set(), set(), set())
    for bank, day, direction, category, amount in rows:
        row_year, stamp, date_number = day[:4], day[:7], int(day[8:])
        later = f"{int(row_year) + 1:04d}{stamp[4:]}"
        bank_pairs = pairs[bank]
        category_names[direction].add(category)
        if row_year == year:
            totals[direction][category] += amount
        if date_number in bank_pairs.get(stamp, ()):
            matched_now[row_year][direction][category] += amount
        if date_number in bank_pairs.get(later, ()):
            matched_before[later[:4]][direction][category] += amount

    has_prior = year in compared_years
    category_breakdown = {}
    changes = []
    for direction, label in enumerate(("income", "expenses")):
        actual = totals[direction]
        current = matched_now[year][direction]
        prior = matched_before[year][direction]
        names = sorted(actual.keys() | current.keys() | prior.keys(), key=lambda name: (-actual[name], name))
        category_breakdown[label] = [
            dict(name=name, amount=actual[name] / REPORT_UNITS_PER_EURO,
                 current=current[name] / REPORT_UNITS_PER_EURO if has_prior else None,
                 prior=prior[name] / REPORT_UNITS_PER_EURO if has_prior else None)
            for name in names
        ]
        for name in sorted(category_names[direction], key=lambda name: (-actual[name], name)):
            points = [
                (matched_now[stamp][direction][name] - matched_before[stamp][direction][name]) / REPORT_UNITS_PER_EURO
                if stamp in compared_years else None for stamp in years
            ]
            if any(point is not None for point in points):
                changes.append(dict(name=name, direction=label, points=points))
    comparison = None
    if has_prior:
        comparison = dict(current=budget_totals(*(sum(values.values()) for values in matched_now[year])),
                          prior=budget_totals(*(sum(values.values()) for values in matched_before[year])))
    return dict(breakdown=category_breakdown, comparison=comparison, changes=changes,
                monthly_average=annual_category_averages(year, coverage, rows),
                **budget_totals(*(sum(values.values()) for values in totals)))


def overview(query):
    account = query.get("account") or ""
    month = query.get("month") or ""
    year = query.get("year") or ""
    category_detail = query.get("category")
    with ledger() as db:
        accounts = [] if db is None else [dict(row) for row in db.execute("SELECT * FROM accounts ORDER BY name, id")]
        if account and all(item["id"] != account for item in accounts):
            raise ValueError("Unknown account.")
        params = (account, account)
        periods = [] if db is None else db.execute(
            "SELECT account, first_day, last_day FROM periods").fetchall()
        rows = [] if db is None else db.execute(
            ROWS + " WHERE (? = '' OR t.account = ?) ORDER BY t.day DESC, t.id", params).fetchall()

    by_account = defaultdict(list)
    for bank, first, last in periods:
        by_account[bank].append((first, last))
    account_coverage = {bank: covered_days(windows) for bank, windows in by_account.items()}
    combined_through = min((max(last for _, last in windows) for windows in by_account.values()), default="")
    combined_months = sorted({stamp for days in account_coverage.values() for stamp in days
                              if stamp <= combined_through[:7]}, reverse=True)
    if account:
        windows = {account: by_account[account]}
        selected = {account: account_coverage.get(account, {})}
        account_shares, transaction_shares = {}, {}
    else:
        windows = {bank: [(first, min(last, combined_through)) for first, last in bank_periods
                          if first <= combined_through] for bank, bank_periods in by_account.items()}
        selected = {bank: covered_days(bank_periods) for bank, bank_periods in windows.items()}
        account_shares, transaction_shares = personal_shares()
    periods = [period for bank_periods in windows.values() for period in bank_periods]
    recorded = covered_days(periods)
    monthly = {stamp: [0, 0, 0] for stamp in sorted(recorded)}
    years = sorted({stamp[:4] for stamp in monthly})
    if year and year not in years:
        raise ValueError("Choose a year with bank records.")
    if not month and years:
        year = year or years[-1]
    else:
        year = ""
    month = month or max(monthly, default="")
    if month and month not in monthly:
        raise ValueError("Choose a month with bank records.")
    if category_detail is not None:
        detail_direction = ("income", "expenses").index(query.get("direction"))
        basis = query.get("basis", "total")
        if basis not in ("total", "average") or (basis == "average" and not year):
            raise ValueError("Choose a valid category display.")
        if basis == "average":
            detail_months = complete_statement_months(year, selected)
        else:
            detail_months = {stamp for stamp in monthly if stamp.startswith(year)} if year else {month}
        account_names = {item["id"]: item["name"] for item in accounts}
        movements = []
        detail_total = 0
    categories = (Counter(), Counter())
    daily = defaultdict(lambda: [0, 0, 0])
    budget_rows = []
    funded = bool(account)
    transfer_credits = 0
    for row in rows:
        bank, cents, category, day = row["account"], row["cents"], row["category"], row["day"]
        if not funded and day > combined_through:
            continue
        direction = int(cents < 0)
        stamp = day[:7]
        share = transaction_shares.get(row["id"], account_shares.get(bank, 100))
        amount = abs(cents) * share
        if not amount:
            continue
        if category == TRANSFER:
            if not funded:
                continue
            if direction == 0:
                category = INCOMING_TRANSFERS
                if stamp == month:
                    transfer_credits += amount
            else:
                direction = 2
        elif category in (PENDING_PENSION, PASS_THROUGH, RENTAL_DEPOSIT, PERSONAL_LOAN) or category in INVESTMENTS:
            continue
        if category_detail is not None:
            if direction == detail_direction and category == category_detail and stamp in detail_months:
                detail_total += amount
                movements.append(dict(day=day, account=account_names[bank], counterparty=row["description"],
                                      memo=row["memo"], amount=amount / REPORT_UNITS_PER_EURO,
                                      original_amount=abs(cents) / 100))
            continue
        monthly[stamp][direction] += amount
        daily[day][direction] += amount
        budget_rows.append((bank, day, direction, category, amount))
        if stamp == month and direction < 2:
            categories[direction][category] += amount
    if category_detail is not None:
        month_count = len(detail_months) if basis == "average" else None
        total = detail_total / REPORT_UNITS_PER_EURO
        return dict(total=total, amount=total / month_count if month_count else total,
                    month_count=month_count, movements=movements)
    figures = []
    comparison = averages = lifetime = None
    category_expenses = (Counter(), Counter())
    if monthly:
        comparable = {stamp: set.intersection(*(days.get(stamp, set()) for days in selected.values()))
                      for stamp in monthly}
        comparison, averages, category_expenses = budget_comparisons(month, monthly, daily, comparable, budget_rows)
        totals, cumulative = cumulative_cash_flow(monthly, funded=funded)
        lifetime = dict(start=min(first for first, _ in periods), end=max(last for _, last in periods), **totals)
        figures = [cash_flow_chart(monthly, year or month[:4], funded=funded),
                   month_pace_chart(month, recorded[month], daily, funded=funded), cumulative]
    breakdown = {label: [dict(name=name, amount=amount / REPORT_UNITS_PER_EURO)
                         for name, amount in sorted(totals.items(), key=lambda item: (-item[1], item[0]))]
                 for label, totals in zip(("income", "expenses"), categories)}
    if comparison:
        current, prior = category_expenses
        breakdown["expenses"] = [
            dict(name=name, amount=categories[1][name] / REPORT_UNITS_PER_EURO,
                 current=current[name] / REPORT_UNITS_PER_EURO, prior=prior[name] / REPORT_UNITS_PER_EURO)
            for name in sorted(categories[1].keys() | prior.keys(), key=lambda name: (-categories[1][name], name))
        ]
    for item in accounts:
        item["months"] = sorted(account_coverage.get(item["id"], ()), reverse=True)
        if not account:
            item["share"] = account_shares.get(item["id"], 100)
    return dict(accounts=accounts, account=account, months=list(reversed(monthly)), month=month,
                combined_through=combined_through, combined_months=combined_months,
                years=years, year=year, annual=annual_budget(year, years, selected, budget_rows) if year else None,
                breakdown=breakdown, comparison=comparison, averages=averages, lifetime=lifetime, figures=figures,
                transfer_credits=transfer_credits / REPORT_UNITS_PER_EURO if account else None,
                covered_days=len(comparable[month]) if month else 0,
                month_days=month_length(month) if month else 0,
                **budget_totals(*monthly.get(month, (0, 0, 0))))
