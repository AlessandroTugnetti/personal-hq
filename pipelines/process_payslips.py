"""Build the private payroll ledger from the supplied Luxembourg PDF layout."""
from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

import pdfplumber
from pdfminer.pdfexceptions import PDFException
from pdfplumber.utils.exceptions import PdfminerException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.paths import get_paths


AMOUNT = r"[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
MONTHS = "January February March April May June July August September October November December".split()
PERIOD = re.compile(rf"\b({'|'.join(MONTHS)})\s*[-–]?\s*(20\d{{2}})\b", re.IGNORECASE)
PAYROLL_HEADER = re.compile(r"(Work\s+Designation[^\n]*(?:\n|$))")
PAY_CODES = {
    "0001": "Base salary", "1122": "One-off bonus", "1975": "Bike maintenance contribution",
    "2100": "Employee chamber contribution", "1700": "Meal voucher employee share",
    "1701": "Meal vouchers in kind (credit)", "1702": "Meal vouchers in kind (offset)",
}
TOTALS = {
    "totalgross": "gross", "totalsbj.tocontr.": "contribution_total",
    "taxexemptions": "tax_exemptions", "taxable": "taxable",
    "taxablenp": "taxable_np", "net": "net", "netpaymentamount": "paid",
}


def cents(value: str) -> int:
    return int(Decimal(value.replace(".", "").replace(",", ".")) * 100)


def compact(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold()


def parse_monthly(text: str, source: str) -> dict:
    sections = PAYROLL_HEADER.split(text, maxsplit=1)
    if len(sections) != 3:
        raise ValueError("Missing payroll header")
    header, _, body = sections
    period = PERIOD.search(header)
    if not period:
        raise ValueError("Missing payroll month")
    month = date(int(period[2]), MONTHS.index(period[1].title()) + 1, 1).strftime("%Y-%m")
    sections = re.split(
        r"(Annual\s*cumul[^\n]*\n)", body, maxsplit=1, flags=re.IGNORECASE
    )
    if len(sections) != 3:
        raise ValueError("Missing annual payroll totals")
    body, _, footer = sections
    totals = {}
    lines = []
    components = set()
    stage = "Earnings"
    for line in body.splitlines():
        if not line.strip():
            continue
        label, *fields = re.split(r"\s{2,}", line.strip())
        code = None
        if fields and re.fullmatch(r"\d{4}", label):
            code, label = label, fields.pop(0)
        elif match := re.match(r"^(\d{4})\s+(.+)$", label):
            code, label = match.groups()
        key = compact(label)
        values = [value.group() for value in re.finditer(AMOUNT, " ".join(fields))]
        amount = cents(values[-1]) if values else 0
        if code is None and key in TOTALS:
            totals[TOTALS[key]] = amount
            if key == "totalgross":
                stage = "Deductions"
            if key == "net":
                stage = "After net"
            continue

        details = {}
        if code:
            label = PAY_CODES.get(code, label)
            if len(values) == 3:
                details = {"quantity": str(Decimal(values[0].replace(".", "").replace(",", "."))), "unit_value": cents(values[1])}
            group = stage
        elif insurance := re.fullmatch(r"(health|pension|care)insurance(np)?([\d,]+)%", key):
            name, special, rate = insurance.groups()
            label = f"{name.title()} insurance"
            if special:
                label += " (non-periodic)"
            if name == "health" and rate == "0,25":
                label += " (0.25% line)"
            group = "Social contributions"
            details = {"rate": rate, "base": cents(values[0]) if len(values) > 1 else None}
            amount = -amount
        elif key in {"tax", "taxnp"}:
            group = "Withholding"
            label = "Income tax" if key == "tax" else "Income tax (non-periodic)"
            amount = -amount
        elif key.startswith("ci"):
            group = "Tax credits"
            label = {"cis-cim": "CIS / CIM", "cie-cic": "CIE / CIC", "ci-co2": "CI-CO₂"}.get(
                key, label
            )
        elif key == "recalculation":
            group = "Recalculations"
        else:
            raise ValueError(f"Unrecognized payroll row: {label}")

        component = code or label
        if component in components:
            raise ValueError(f"Repeated payroll component: {label}")
        components.add(component)
        lines.append({"component": component, "label": label, "group": group,
                      "amount": amount, **details})

    required = {"gross", "contribution_total", "taxable", "net", "paid"}
    if not required <= totals.keys() or not any(line["component"] == "0001" for line in lines):
        raise ValueError("Payroll layout is incomplete")
    index = re.search(rf"\bIndex\s*:\s*({AMOUNT})", footer)
    earnings = sum(line["amount"] for line in lines if line["group"] == "Earnings")
    before_net = sum(line["amount"] for line in lines if line["group"] != "After net")
    cash = sum(line["amount"] for line in lines)
    residuals = {"gross": totals["gross"] - earnings, "net": totals["net"] - before_net,
                 "paid": totals["paid"] - cash}
    if any(residuals.values()):
        raise ValueError(f"Payroll does not reconcile: {residuals}")
    return {"period": month, "source": source, "totals": totals, "lines": lines,
            "salary_index": index[1] if index else None}


def certificate_gross(pages) -> int | None:
    for page in pages:
        words = page.extract_words()
        for anchor in words:
            if anchor["text"].casefold() != "sous-total:":
                continue
            same_row = [word for word in words if abs(word["top"] - anchor["top"]) < 4
                        and 0 <= word["x0"] - anchor["x1"] <= 100
                        and re.fullmatch(AMOUNT, word["text"])]
            if same_row:
                return cents(min(same_row, key=lambda word: word["x0"])["text"])
    return None


def parse_certificate(text: str, source: str, pages) -> dict:
    year = re.search(r"année\s*:?\s*(20\d\d)", text, re.IGNORECASE)
    if not year:
        year = re.search(r"(?<!\d)(20\d\d)(?!\d)", Path(source).stem)
    if not year:
        raise ValueError("Missing certificate year")
    anchors = {
        "gross": r"sous-total\s*:\s*",
        "taxable": r"D\)\s*rémunérations servant de base à la retenue\s+",
        "withholding": r"E\)\s*impôt retenu\s+",
    }
    amounts = {}
    for key, anchor in anchors.items():
        match = re.search(rf"{anchor}({AMOUNT})", text, re.IGNORECASE)
        if match:
            amounts[key] = cents(match[1])
    if "gross" not in amounts and (gross := certificate_gross(pages)) is not None:
        amounts["gross"] = gross
    if not anchors.keys() <= amounts.keys():
        raise ValueError("Certificate totals could not be located")
    return {"year": int(year[1]), "source": source, "amounts": amounts}


def build_ledger(source_dir: Path) -> dict:
    months, certificates, documents = {}, [], []
    seen = set()
    for path in sorted(source_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        source = str(path.relative_to(source_dir))
        kind = "Needs review"
        try:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest in seen:
                documents.append({"source": source, "kind": "Duplicate PDF"})
                continue
            seen.add(digest)
            with pdfplumber.open(path) as pdf:
                text = "\n".join(page.extract_text(layout=True) or "" for page in pdf.pages)
                if re.search(r"certificat de salaire", text, re.IGNORECASE):
                    certificate = parse_certificate(text, source, pdf.pages)
                    if any(row["year"] == certificate["year"] for row in certificates):
                        raise ValueError(f"Multiple annual certificates for {certificate['year']}")
                    certificates.append(certificate)
                    documents.append({"source": source, "kind": "Annual certificate"})
                    continue
            if PAYROLL_HEADER.search(text) or "netpaymentamount" in compact(text):
                statement = parse_monthly(text, source)
                period = statement["period"]
                if period in months:
                    raise ValueError(f"Multiple distinct statements for {period}; review adjustments")
                months[period] = statement
                kind = "Monthly payslip"
            elif not text.strip():
                kind = "Scanned contract attachment" if "contrat" in path.stem.casefold() else "Scanned attachment"
            else:
                kind = "Other attachment"
        except (ValueError, OSError, PDFException, PdfminerException) as exc:
            documents.append({"source": source, "kind": kind, "detail": str(exc)})
            continue
        documents.append({"source": source, "kind": kind})
    return {"version": 1, "months": [months[period] for period in sorted(months)],
            "certificates": sorted(certificates, key=lambda certificate: certificate["year"]),
            "documents": documents}


def write_ledger(ledger: dict, output: Path) -> None:
    if not ledger["months"] or any(doc["kind"] == "Needs review" for doc in ledger["documents"]):
        raise ValueError("Resolve the payroll import errors before replacing the ledger")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            json.dump(ledger, pending, ensure_ascii=False, indent=2)
            pending.write("\n")
            pending.close()
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or get_paths().data_dir / "income" / "ledger.json"
    ledger = build_ledger(args.source)
    for document in ledger["documents"]:
        if document["kind"] == "Needs review":
            print(f"{document['source']}: {document['detail']}", file=sys.stderr)
    try:
        write_ledger(ledger, output)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Imported {len(ledger['months'])} months and {len(ledger['certificates'])} annual certificates "
          f"from {len(ledger['documents'])} PDFs.")


if __name__ == "__main__":
    main()
