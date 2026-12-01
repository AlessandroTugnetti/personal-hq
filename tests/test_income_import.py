from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from pipelines.process_payslips import build_ledger, write_ledger


@pytest.mark.parametrize("damaged", ["Work Designation\n", "Net Payment Amount  1.000,00"])
def test_incomplete_payslip_preserves_existing_ledger(tmp_path, damaged):
    complete = """January 2025
Work Designation
0001  Base salary  1.000,00
Total gross  1.000,00
Total sbj. to contr.  1.000,00
Taxable  1.000,00
Net  1.000,00
Net Payment Amount  1.000,00
Annual cumul
"""
    statements = tmp_path / "source"
    statements.mkdir()
    documents = {"complete.pdf": complete, "damaged.pdf": damaged}
    for name in documents:
        (statements / name).write_bytes(name.encode())

    def open_statement(path):
        page = SimpleNamespace(extract_text=lambda **kwargs: documents[path.name])
        return nullcontext(SimpleNamespace(pages=[page]))

    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text('{"previous": true}', encoding="utf-8")
    with patch("pipelines.process_payslips.pdfplumber.open", side_effect=open_statement):
        ledger = build_ledger(statements)

    assert len(ledger["months"]) == 1
    assert [doc["kind"] for doc in ledger["documents"]] == ["Monthly payslip", "Needs review"]
    with pytest.raises(ValueError, match="Resolve the payroll import errors"):
        write_ledger(ledger, ledger_path)
    assert ledger_path.read_text(encoding="utf-8") == '{"previous": true}'
