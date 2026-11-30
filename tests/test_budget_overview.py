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
    monthly, daily = map(chart_data, result["figures"])
    assert monthly["categories"] == ["2025-09", "2025-10", "2025-11", "2025-12", "2026-01", "2026-02"]
    assert monthly["series"][0]["points"] == [None] * 5 + [200]
    assert daily["day_ticks"] is True
    assert daily["categories"][-1] == "2026-02-15"
    assert daily["series"][1]["step"] == "end"
    assert daily["series"][1]["points"][-1] == result["expenses"]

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
