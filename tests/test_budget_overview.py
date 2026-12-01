import json
from types import SimpleNamespace

import pytest

from app import budget, investments
from app.chart_data import chart_data


def test_bgl_bundle_reconciles_pages_and_skips_notices(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    header = [
        "EXTRAIT DE COMPTE", "du 01/09/2026",
        "COMPTE OPTIFLEX IBAN LU00 0000 0000 0000 0000 (EUR) au 30/09/2026",
        "Date Natureopération Montant Datevaleur",
    ]
    first = header + [
        "Soldecréditeurau31/08/2026 100,00+",
        "01/09/2026 VIREMENTSEPA 50,00+ 01/09/2026",
        "Communication Contribution",
        "Donneurd'ordre EXAMPLE PERSON",
        "04/09/2026 OPERATIONDEPAIEMENT 12,00- 05/09/2026",
        "Communication Card purchase",
    ]
    second = header + [
        "Example shop", "Référence A12345",
        "30/09/2026 TENUEDECOMPTE 3,00- 30/09/2026",
        "Soldecréditeurau30/09/2026 135,00+",
    ]
    pages = [["AVIS DE CREDIT", "01/09/2026 VIREMENTSEPA 50,00+ 01/09/2026"], first, second]
    monkeypatch.setattr(budget, "pdf_pages", lambda _: iter(pages))

    periods = budget.statement_rows(b"")
    period, rows = next(iter(periods.items()))
    assert period[1:] == ("BGL BNP Paribas · •••• 0000", "2026-09-01", "2026-09-30")
    assert rows == [
        ["2026-09-01", "Virement de la part de EXAMPLE PERSON", "Contribution", 5000, ""],
        ["2026-09-04", "OPERATIONDEPAIEMENT", "Card purchase Example shop", -1200, ""],
        ["2026-09-30", "TENUEDECOMPTE", "", -300, ""],
    ]
    assert budget.import_pdf(b"") == "Imported 3 new bank transactions."
    assert budget.import_pdf(b"") == "Imported 0 new bank transactions."
    assert budget.overview({"account": period[0]})["breakdown"]["expenses"] == [
        {"name": budget.UNCATEGORIZED, "amount": 12}, {"name": "Bank fees", "amount": 3},
    ]

    second[-1] = "Soldecréditeurau30/09/2026 136,00+"
    with pytest.raises(ValueError, match="does not reconcile"):
        budget.import_pdf(b"")


def test_n26_import_checks_bank_totals_and_tracks_fund_subscriptions(monkeypatch, tmp_path):
    settings = lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(budget, "load_settings", settings)
    monkeypatch.setattr(investments, "load_settings", settings)
    header = ["Account Activity", "01.09.2026 until 30.09.2026"]
    footer = ["Example Person Issued on", "IBAN: DE00000000000000000000 • BIC: EXAMPLE1"]
    activity = header + [
        "Description Booking Date Amount",
        "Example Employer 01.09.2026 +1.200,00€",
        "Income SALAIRE", "Value Date 01.09.2026",
        "Example Shop 04.09.2026 -20,00€",
        "Mastercard • Groceries", "Value Date 04.09.2026",
        "Example Fund 06.09.2026 -100,00€",
        "Direct Debits PAGAMENTO MENSILE PAC FONDO", "Value Date 06.09.2026",
    ] + footer
    summary = header + [
        "Previous balance 0,00€", "Outgoing transactions -120,00€",
        "Incoming transactions +1.200,00€", "Your new balance +1.080,00€",
    ] + footer
    monkeypatch.setattr(budget, "pdf_pages", lambda _: iter([activity, summary]))

    assert budget.import_pdf(b"") == "Imported 3 new bank transactions."
    assert budget.import_pdf(b"") == "Imported 0 new bank transactions."
    result = budget.overview({})
    assert result["accounts"][0]["name"] == "N26 · •••• 0000"
    assert result["breakdown"]["expenses"] == [{"name": "Groceries", "amount": 20}]
    portfolio = investments.portfolio_overview(budget.investment_movements())
    assert portfolio["total"] is None
    assert portfolio["invested"] == "100"
    assert portfolio["sources"][-1]["cash_flow_only"]
    cash_flows = portfolio["figures"][0].to_plotly_json()
    assert cash_flows["layout"]["yaxis"]["title"]["text"] == "EUR"
    assert "yaxis2" not in cash_flows["layout"]
    assert all(trace.get("yaxis", "y") == "y" for trace in cash_flows["data"])
    summary[3:5] = ["Outgoing transactions -121,00€", "Incoming transactions +1.201,00€"]
    with pytest.raises(ValueError, match="does not reconcile"):
        budget.import_pdf(b"")


def test_merchant_rule_survives_new_imports_and_matches_full_description(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    budget.save_import({("primary", "Primary", "2026-01-01", "2026-01-31"): [
        ["2026-01-02", "Payment *example.shop", "", -900, ""],
    ]})
    budget.set_counterparty_rules("primary", [
        ("Payment *example.shop", False, "Other expenses", False),
    ], merchants=True)
    budget.save_import({
        ("primary", "Primary", "2026-02-01", "2026-02-28"): [
            ["2026-02-03", "PAYMENT *EXAMPLE.SHOP", "Changed reference", -1500, ""],
            ["2026-02-04", "Payment *example shop", "", -800, ""],
            ["2026-02-05", "Payment *example.shop", "", 700, ""],
        ],
        ("secondary", "Secondary", "2026-02-01", "2026-02-28"): [
            ["2026-02-06", "Payment *example.shop", "", -1000, ""],
        ],
    })
    with budget.ledger() as db:
        categories = [row["category"] for row in db.execute(budget.ROWS + " ORDER BY day")]
    assert categories == ["Other expenses", "Other expenses"] + [budget.UNCATEGORIZED] * 3


def test_budget_breakdown_and_charts_share_filtered_totals(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    budget.save_import({
        ("primary", "Primary", "2025-01-01", "2025-01-31"): [
            ["2025-01-05", "Virement", "Salaire", 10000, ""],
        ],
        ("primary", "Primary", "2026-02-01", "2026-02-15"): [
            ["2026-02-01", "Virement", "Salaire", 11000, ""],
            ["2026-02-02", "Virement", "Salaire", 9000, ""],
            ["2026-02-03", "Virement entre comptes", "", 99900, ""],
            ["2026-02-04", "Plan prev vieillesse", "", -9900, ""],
            ["2026-02-05", "Versement", "", 15000, ""],
            ["2026-02-06", "Police Grand-Ducale", "", -1250, ""],
            ["2026-02-08", "Arrete de compte", "", -575, ""],
            ["2026-02-09", "Arrete de compte", "", -1100, ""],
            ["2026-02-10", "Purchase for example person", "", -2000, ""],
            ["2026-02-11", "Security deposit returned to co-tenant", "", -7000, ""],
            ["2026-02-12", "Personal loan repayment", "", -5000, ""],
        ],
        ("secondary", "Secondary", "2026-02-02", "2026-02-18"): [
            ["2026-02-02", "Virement", "Salaire", 25000, ""],
            ["2026-02-03", "Repayment from example person", "", 2000, ""],
            ["2026-02-04", "Security deposit returned by landlord", "", 7000, ""],
            ["2026-02-05", "Personal loan advance", "", 5000, ""],
        ],
    })
    with budget.ledger() as db:
        group, = db.execute("SELECT group_id FROM transactions WHERE description = 'Versement'").fetchone()
        excluded_categories = {2000: budget.PASS_THROUGH, 5000: budget.PERSONAL_LOAN, 7000: budget.RENTAL_DEPOSIT}
        excluded_groups = db.execute(
            "SELECT group_id, ABS(cents) FROM transactions WHERE ABS(cents) IN (2000, 5000, 7000)").fetchall()
    budget.set_category(group, budget.PENDING_PENSION)
    for group, amount in excluded_groups:
        budget.set_category(group, excluded_categories[amount])
    assert all(abs(cents) not in excluded_categories for _, _, cents in budget.investment_movements())

    result = budget.overview({"account": "primary", "history": "6"})
    assert result["month"] == "2026-02"
    assert result["income"] == 1199
    assert result["expenses"] == 29.25
    assert result["transfer_credits"] == 999
    assert result["breakdown"] == {
        "income": [{"name": budget.INCOMING_TRANSFERS, "amount": 999}, {"name": "Salary", "amount": 200}],
        "expenses": [{"name": "Bank fees", "amount": 16.75}, {"name": "Tax and government", "amount": 12.50}],
    }
    monthly, daily, cumulative = map(chart_data, result["figures"])
    assert monthly["categories"] == ["2026-01", "2026-02"]
    assert monthly["series"][0]["points"] == [None, 1199]
    assert monthly["series"][2]["points"] == [100, None]
    assert daily["day_ticks"] is True
    assert daily["categories"][-1] == "2026-02-15"
    assert daily["series"][1]["step"] == "end"
    assert daily["series"][1]["points"][-1] == result["expenses"]
    assert cumulative["series"][-1]["points"][-1] == 1269.75
    assert result["lifetime"]["start"] == "2025-01-01"
    assert result["lifetime"]["end"] == "2026-02-15"
    assert result["comparison"] is None
    assert result["averages"]["current"] is None

    combined = budget.overview({"history": "all"})
    assert combined["breakdown"]["income"] == [{"name": "Salary", "amount": 450}]
    assert combined["transfer_credits"] is None
    assert combined["covered_days"] == 14
    assert {account["id"]: account["months"] for account in combined["accounts"]} == {
        "primary": ["2026-02", "2025-01"], "secondary": ["2026-02"],
    }
    assert chart_data(combined["figures"][0])["categories"][0] == "2026-01"
    older = budget.overview({"month": "2025-01"})
    assert older["income"] == 100 and older["breakdown"]["expenses"] == []


def test_annual_budget_compares_matching_dates_and_tracks_category_changes(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    budget.save_import({
        ("primary", "Primary", "2024-02-01", "2024-02-29"): [
            ["2024-02-08", "Example Store", "Mastercard • Groceries", -10000, ""],
            ["2024-02-20", "Arrete de compte", "", -2000, ""],
        ],
        ("primary", "Primary", "2025-02-01", "2025-02-15"): [
            ["2025-02-08", "Example Store", "Mastercard • Groceries", -15000, ""],
            ["2025-02-10", "Arrete de compte", "", -5000, ""],
        ],
        ("primary", "Primary", "2026-02-01", "2026-02-10"): [
            ["2026-02-08", "Example Store", "Mastercard • Groceries", -9000, ""],
            ["2026-02-05", "Plan prev vieillesse", "", -10000, ""],
        ],
        ("secondary", "Secondary", "2026-02-01", "2026-02-28"): [
            ["2026-02-03", "Example Store", "Mastercard • Groceries", -3000, ""],
            ["2026-02-03", "Virement", "Salaire", 10000, ""],
        ],
    })
    result = budget.overview({})
    assert result["years"] == ["2024", "2025", "2026"]
    assert result["year"] == "2026"
    annual = result["annual"]
    assert annual["expenses"] == 120
    assert annual["income"] == 100
    assert annual["comparison"]["current"]["expenses"] == 90
    assert annual["comparison"]["prior"]["expenses"] == 200
    assert annual["breakdown"]["expenses"] == [
        {"name": "Groceries", "amount": 120, "current": 90, "prior": 150},
        {"name": "Bank fees", "amount": 0, "current": 0, "prior": 50},
    ]
    assert annual["breakdown"]["income"] == [{"name": "Salary", "amount": 100, "current": 0, "prior": 0}]
    assert {(item["direction"], item["name"]): item["points"] for item in annual["changes"]} == {
        ("expenses", "Groceries"): [None, 50, -60],
        ("expenses", "Bank fees"): [None, 50, -50],
        ("income", "Salary"): [None, 0, 0],
    }

    older = budget.overview({"year": "2024"})
    assert older["annual"]["expenses"] == 120
    assert older["annual"]["comparison"] is None
    secondary = budget.overview({"account": "secondary"})
    assert secondary["annual"]["comparison"] is None
    assert secondary["annual"]["changes"] == []
    month = budget.overview({"account": "primary", "month": "2025-02"})
    assert not month["year"] and month["annual"] is None
    assert month["breakdown"]["expenses"][0] == {"name": "Groceries", "amount": 150, "current": 150, "prior": 100}


def test_single_account_uses_transfer_funding_without_double_counting_the_combined_budget(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    transfer = "Virement entre comptes"
    budget.save_import({
        ("shared", "Shared", "2025-01-01", "2025-01-31"): [
            ["2025-01-01", transfer, "", 100000, ""],
            ["2025-01-07", "Example Store", "Mastercard • Groceries", -90000, ""],
        ],
        ("shared", "Shared", "2026-01-01", "2026-01-31"): [
            ["2026-01-01", transfer, "", 120000, ""],
            ["2026-01-03", transfer, "", -1000, ""],
            ["2026-01-04", "Virement", "Remboursement", 100, ""],
            ["2026-01-07", "Example Store", "Mastercard • Groceries", -96000, ""],
        ],
        ("primary", "Primary", "2026-01-01", "2026-01-31"): [
            ["2026-01-01", transfer, "", -120000, ""],
            ["2026-01-03", transfer, "", 1000, ""],
            ["2026-01-04", "Virement", "Salaire", 200000, ""],
        ],
    })
    annual = budget.overview({"account": "shared"})["annual"]
    shared = budget.overview({"account": "shared", "month": "2026-01", "history": "all"})
    for result in (annual, shared):
        assert result["income"] == 1201 and result["expenses"] == 960 and result["net"] == 231
        assert result["ratio"] == pytest.approx(79.93338884)
        assert result["comparison"]["prior"] == {"income": 1000, "expenses": 900, "net": 100, "ratio": 90}
        assert result["comparison"]["current"]["net"] == 231
    transfer_category = next(item for item in annual["changes"] if item["name"] == budget.INCOMING_TRANSFERS)
    assert transfer_category["points"] == [None, 200]
    assert shared["averages"]["current"]["income"] == 1201
    assert shared["averages"]["prior"]["income"] == 1000
    average = annual["monthly_average"]
    assert (average["month_count"], average["compared_months"], average["income"]) == (1, 1, 1201)
    assert average["breakdown"]["income"][0] == {
        "name": budget.INCOMING_TRANSFERS, "amount": 1200, "current": 1200, "prior": 1000,
    }
    monthly, daily, cumulative = map(chart_data, shared["figures"])
    assert monthly["axes"] == ["EUR"] and monthly["month_ticks"]
    assert [series["name"] for series in monthly["series"]] == [
        "Income · 2026", "Expenses · 2026", "Income · 2025", "Expenses · 2025",
    ]
    assert [series["points"] for series in monthly["series"]] == [[1201], [960], [1000], [900]]
    for current, prior in zip(monthly["series"][:2], monthly["series"][2:]):
        assert current["type"] == prior["type"] == "line"
        assert current["axis"] == prior["axis"] == 0
        assert current["color"] == prior["color"]
        assert not current["dashed"] and prior["dashed"]
        assert current["lineWidth"] > prior["lineWidth"] > 2
    assert daily["series"][0]["points"][-1] == 1201
    assert cumulative["series"][-1]["points"][-1] == shared["lifetime"]["net"] == 331

    primary = budget.overview({"account": "primary"})
    assert primary["annual"]["net"] == 810
    combined = budget.overview({})["annual"]
    assert combined["income"] == 2001 and combined["expenses"] == 960 and combined["net"] == 1041
    assert combined["ratio"] == pytest.approx(47.976012)
    assert all(item["name"] != budget.INCOMING_TRANSFERS for item in combined["changes"])


def test_personal_budget_uses_shares_and_earliest_statement_end(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    budget.save_import({
        ("primary", "Primary", "2025-10-01", "2025-10-31"): [
            ["2025-10-01", "Employer", "Salary payroll", 10000, ""],
        ],
        ("shared", "Shared", "2025-10-01", "2025-10-31"): [
            ["2025-10-10", "Groceries", "", -6000, ""],
        ],
        ("other", "Other", "2025-10-01", "2025-10-31"): [
            ["2025-10-15", "Shopping", "", -1000, ""],
        ],
        ("primary", "Primary", "2026-10-01", "2027-01-31"): [
            ["2026-10-01", "Employer", "Salary payroll", 20000, ""],
            ["2026-11-01", "Employer", "Salary payroll", 90000, ""],
            ["2027-01-01", "Employer", "Salary payroll", 95000, ""],
        ],
        ("shared", "Shared", "2026-10-01", "2026-10-31"): [
            ["2026-10-01", "Virement entre comptes", "", 10000, ""],
            ["2026-10-10", "Groceries", "", -8000, ""],
            ["2026-10-11", "Personal purchase", "", -1000, ""],
            ["2026-10-12", "First fee", "", -1, ""],
            ["2026-10-13", "Second fee", "", -1, ""],
        ],
        ("other", "Other", "2026-10-01", "2026-11-30"): [
            ["2026-10-15", "Shopping", "", -2000, ""],
            ["2026-11-02", "Shopping", "", -10000, ""],
        ],
    })
    with budget.ledger() as db:
        personal_purchase = db.execute(
            "SELECT id FROM transactions WHERE description = 'Personal purchase'").fetchone()["id"]
    (tmp_path / "budget" / "shares.json").write_text(json.dumps({
        "accounts": {"shared": 50}, "transactions": {personal_purchase: 100},
    }))

    combined = budget.overview({"history": "all"})
    assert combined["combined_through"] == "2026-10-31"
    assert combined["months"] == combined["combined_months"] == ["2026-10", "2025-10"]
    assert combined["years"] == ["2025", "2026"]
    assert combined["year"] == "2026"
    annual = combined["annual"]
    assert (annual["income"], annual["expenses"], annual["net"]) == (200, 70.01, 129.99)
    assert annual["ratio"] == pytest.approx(35.005)
    assert annual["comparison"]["prior"]["expenses"] == 40
    assert annual["breakdown"]["expenses"][0]["amount"] == 70.01
    average = annual["monthly_average"]
    assert (average["month_count"], average["compared_months"], average["expenses"]) == (1, 1, 70.01)
    category = average["breakdown"]["expenses"][0]["name"]
    detail = budget.overview(dict(year="2026", basis="average", direction="expenses", category=category))
    assert detail["amount"] == detail["total"] == 70.01
    row = next(item for item in detail["movements"] if item["counterparty"] == "Groceries")
    assert row == {"account": "Shared", "day": "2026-10-10", "counterparty": "Groceries",
                   "memo": "", "amount": 40, "original_amount": 80}
    assert len(detail["movements"]) == 5
    change = next(x for x in annual["changes"] if x["direction"] == "expenses")
    assert change["points"] == [None, 30.01]
    with pytest.raises(ValueError, match="Choose a month"):
        budget.overview({"month": "2026-11"})

    october = budget.overview({"month": "2026-10", "history": "all"})
    assert october["comparison"]["current"]["expenses"] == 70.01
    assert october["averages"]["current"]["expenses"] == 70.01
    assert october["lifetime"]["end"] == "2026-10-31"
    assert october["lifetime"]["expenses"] == 110.01
    monthly, daily, cumulative = [chart_data(figure) for figure in october["figures"]]
    assert monthly["categories"][-1] == cumulative["categories"][-1] == "2026-10"
    assert monthly["series"][1]["points"][-1] == daily["series"][1]["points"][-1] == 70.01
    assert cumulative["series"][1]["points"][-1] == 110.01

    shared = budget.overview({"account": "shared", "month": "2026-10"})
    assert shared["income"] == 100
    assert shared["expenses"] == 90.02
    primary = budget.overview({"account": "primary", "month": "2026-11"})
    assert primary["income"] == 900
    assert primary["lifetime"]["end"] == "2027-01-31"
    assert primary["combined_months"] == combined["months"]


def test_budget_without_imports_has_no_breakdowns_or_figures(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    result = budget.overview({})
    assert result["breakdown"] == {"income": [], "expenses": []}
    assert result["figures"] == []


def test_budget_prior_year_uses_matching_days_and_year_to_date_uses_complete_months(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    budget.save_import({
        ("primary", "Primary", "2025-01-01", "2025-02-28"): [
            ["2025-01-02", "Payroll", "", 10000, ""],
            ["2025-01-03", "Groceries", "", -2000, ""],
            ["2025-01-05", "Arrete de compte", "", -500, ""],
            ["2025-02-02", "Payroll", "", 5000, ""],
            ["2025-02-28", "Groceries", "", -5000, ""],
        ],
        ("primary", "Primary", "2026-01-01", "2026-02-15"): [
            ["2026-01-02", "Payroll", "", 20000, ""],
            ["2026-01-03", "Groceries", "", -6000, ""],
            ["2026-02-05", "Payroll", "", 7500, ""],
            ["2026-02-12", "Groceries", "", -2500, ""],
        ],
    })
    result = budget.overview({})
    assert result["comparison"] == {
        "month": "2025-02", "days": 15,
        "current": {"income": 75, "expenses": 25, "net": 50, "ratio": 100 / 3},
        "prior": {"income": 50, "expenses": 0, "net": 50, "ratio": 0},
    }
    assert result["averages"]["month_count"] == 1
    assert result["averages"]["through"] == "2026-01"
    assert result["averages"]["current"]["income"] == 200
    assert result["averages"]["prior"]["expenses"] == 25
    average = result["annual"]["monthly_average"]
    assert (average["month_count"], average["compared_months"], average["expenses"]) == (1, 1, 60)
    assert average["breakdown"]["expenses"] == [
        {"name": budget.UNCATEGORIZED, "amount": 60, "current": 60, "prior": 20},
        {"name": "Bank fees", "amount": 0, "current": 0, "prior": 5},
    ]
    assert result["breakdown"]["expenses"] == [{"name": budget.UNCATEGORIZED, "amount": 25, "current": 25, "prior": 0}]
    january = budget.overview({"month": "2026-01", "history": "6"})
    assert january["comparison"]["days"] is None
    assert january["comparison"]["current"]["expenses"] == 60
    assert january["breakdown"]["expenses"] == [
        {"name": budget.UNCATEGORIZED, "amount": 60, "current": 60, "prior": 20},
        {"name": "Bank fees", "amount": 0, "current": 0, "prior": 5},
    ]
    assert january["lifetime"] == result["lifetime"]
    assert chart_data(january["figures"][-1]) == chart_data(result["figures"][-1])


def test_category_details_follow_monthly_annual_and_average_scopes(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    budget.save_import({
        ("primary", "Primary", "2026-01-01", "2026-03-15"): [
            ["2026-01-03", "Groceries", "January shop", -6000, ""],
            ["2026-03-12", "Groceries", "March shop", -2500, ""],
        ],
    })
    params = dict(direction="expenses", category=budget.UNCATEGORIZED)
    for account in ("", "primary"):
        annual = budget.overview(dict(account=account, year="2026"))["annual"]
        details = budget.overview(dict(params, account=account, year="2026"))
        average = budget.overview(dict(params, account=account, year="2026", basis="average"))
        month = budget.overview(dict(params, account=account, month="2026-03"))
        assert details["amount"] == annual["breakdown"]["expenses"][0]["amount"] == 85
        assert average["month_count"] == 2 and average["total"] == 60
        assert average["amount"] == annual["monthly_average"]["breakdown"]["expenses"][0]["amount"] == 30
        assert [row["memo"] for row in average["movements"]] == ["January shop"]
        assert month["amount"] == 25 and [row["memo"] for row in month["movements"]] == ["March shop"]


def test_combined_prior_year_requires_both_accounts_to_cover_each_day(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "load_settings", lambda: SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path)))
    budget.save_import({
        ("primary", "Primary", "2025-02-01", "2025-02-28"): [
            ["2025-02-02", "Payroll", "", 10000, ""],
            ["2025-02-05", "Groceries", "", -1000, ""],
        ],
        ("primary", "Primary", "2026-02-01", "2026-02-28"): [
            ["2026-02-02", "Payroll", "", 10000, ""],
            ["2026-02-20", "Groceries", "", -1000, ""],
            ["2026-02-25", "Groceries", "", -5000, ""],
        ],
        ("shared", "Shared", "2025-02-01", "2025-02-15"): [
            ["2025-02-10", "Groceries", "", -2000, ""],
        ],
        ("shared", "Shared", "2026-02-05", "2026-02-20"): [
            ["2026-02-09", "Groceries", "", -2500, ""],
        ],
        ("shared", "Shared", "2026-02-22", "2026-02-22"): [
            ["2026-02-22", "Groceries", "", -500, ""],
        ],
    })
    combined = budget.overview({})
    assert combined["combined_through"] == "2026-02-22"
    assert combined["income"] == 100 and combined["ratio"] == 40
    assert combined["comparison"] == {
        "month": "2025-02", "days": 11,
        "current": {"income": 0, "expenses": 25, "net": -25, "ratio": None},
        "prior": {"income": 0, "expenses": 30, "net": -30, "ratio": None},
    }
    assert combined["averages"]["current"] is None
    assert combined["breakdown"]["expenses"] == [
        {"name": budget.UNCATEGORIZED, "amount": 40, "current": 25, "prior": 30},
    ]
    shared = budget.overview({"account": "shared"})
    assert shared["ratio"] is None and shared["expenses"] == 30
    daily = chart_data(shared["figures"][1])
    assert daily["categories"][:1] == ["2026-02-05"]
    assert daily["series"][1]["points"][-3:] == [25, None, 30]
