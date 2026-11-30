from types import SimpleNamespace

from app import budget
from app.chart_data import chart_data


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
        ],
        ("secondary", "Secondary", "2026-02-02", "2026-02-18"): [
            ["2026-02-02", "Virement", "Salaire", 25000, ""],
        ],
    })
    with budget.ledger() as db:
        group, = db.execute("SELECT group_id FROM transactions WHERE description = 'Versement'").fetchone()
    budget.set_category(group, budget.PENDING_PENSION)

    result = budget.overview({"account": "primary", "history": "6"})
    assert result["month"] == "2026-02"
    assert result["income"] == 200
    assert result["expenses"] == 29.25
    assert result["breakdown"] == {
        "income": [{"name": "Salary", "amount": 200}],
        "expenses": [{"name": "Bank fees", "amount": 16.75}, {"name": "Tax and government", "amount": 12.50}],
    }
    monthly, daily, cumulative = map(chart_data, result["figures"])
    assert monthly["categories"] == ["2025-09", "2025-10", "2025-11", "2025-12", "2026-01", "2026-02"]
    assert monthly["series"][0]["points"] == [None] * 5 + [200]
    assert daily["day_ticks"] is True
    assert daily["categories"][-1] == "2026-02-15"
    assert daily["series"][1]["step"] == "end"
    assert daily["series"][1]["points"][-1] == result["expenses"]
    assert cumulative["series"][-1]["points"][-1] == 270.75
    assert result["lifetime"]["start"] == "2025-01-01"
    assert result["lifetime"]["end"] == "2026-02-15"
    assert result["comparison"] is None
    assert result["averages"]["current"] is None

    combined = budget.overview({"history": "all"})
    assert combined["breakdown"]["income"] == [{"name": "Salary", "amount": 450}]
    assert chart_data(combined["figures"][0])["categories"][0] == "2025-01"
    older = budget.overview({"month": "2025-01"})
    assert older["income"] == 100 and older["breakdown"]["expenses"] == []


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
    assert result["averages"]["prior"]["expenses"] == 20
    january = budget.overview({"month": "2026-01", "history": "6"})
    assert january["comparison"]["days"] is None
    assert january["comparison"]["current"]["expenses"] == 60
    assert january["lifetime"] == result["lifetime"]
    assert chart_data(january["figures"][-1]) == chart_data(result["figures"][-1])
