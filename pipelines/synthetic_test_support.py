"""Pure invoice text builders. Expected parser results stay in each test."""


def electricity_header_text(*, invoice_no, invoice_date, date_label="Date facture", extra_lines=()):
    return "\n".join((f"N° facture {invoice_no}", f"{date_label} {invoice_date}",
                      "Période 01.03.2026 - 31.03.2026", *extra_lines))
