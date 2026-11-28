"""Synthetic regressions for public plotting changes, without local loaders."""
import pandas as pd
import pytest
import json


@pytest.mark.parametrize('periods,expected_points', [(['2026-03-31', 'invalid'], 1), (['invalid'], 0)])
def test_sharing_savings_ignores_invalid_periods(monkeypatch, periods, expected_points):
    from app import plots
    monkeypatch.setattr(plots, 'load_electricity_bills_data', lambda: pd.DataFrame())
    monkeypatch.setattr(plots, '_monthly_supplier_energy_tariff_incl_vat', lambda data: pd.DataFrame({
        'period_end': pd.to_datetime(['2026-02-28']),
        'supplier_energy_tariff_ttc_eur_per_kwh': [0.3],
    }))
    monkeypatch.setattr(plots, '_figure_from_cache', lambda key, builder: builder())
    frame = pd.DataFrame({'period_end': periods, 'shared_consumption_kwh': [100.0]*len(periods),
                          'total_bill_eur': [20.0]*len(periods)})
    figure = plots.build_sharing_savings_plot(frame)
    if expected_points:
        assert len(figure.data) == 3
        assert len(figure.data[0].x) == expected_points
        assert list(figure.data[0].y) == [30.0]
        assert list(figure.data[2].y) == [10.0]
    else:
        assert len(figure.data) == 0
    assert frame['period_end'].tolist() == periods


def test_contract_uses_latest_period_without_previous_provider_fields(monkeypatch):
    from utils.contract_details import latest_contract_details
    monkeypatch.setenv("GAS_CONTRACT_NUMBER", "OBSOLETE")
    frame = pd.DataFrame([
        {"period_end": "2025-12-31", "invoice_date": "2026-12-01", "invoice_no": "old-late-upload",
         "source": "previous_provider", "account_json": json.dumps({"contract_no": "OLD-CONTRACT", "pod": "OLD-POD"})},
        {"period_end": "2026-09-30", "invoice_date": "2026-10-09", "invoice_no": "current",
         "source": "enovos_gas_monthly_advance_pdf", "account_json": json.dumps({"customer_no": "000123", "client_account": "000456", "meter_no": "TESTGASMETER"}),
         "tariff_name": "Synthetic gas tariff"},
    ])
    profile = latest_contract_details(frame, "gas")
    fields = dict(profile["fields"])
    assert profile["invoice"] == "current"
    assert fields["Provider"] == "Enovos"
    assert fields["Customer number"] == "000123"
    assert fields["Customer account"] == "000456"
    assert "POD" in profile["missing"]
    assert "Contract number" in profile["missing"]
    assert "OLD" not in str(profile)
    newer = pd.DataFrame([{"period_end": "2026-10-31", "invoice_date": "2026-11-09", "invoice_no": "next",
                           "account_json": json.dumps({"provider": "Next supplier", "client_account": "000999"})}])
    updated = latest_contract_details(pd.concat([frame, newer], ignore_index=True), "gas")
    assert dict(updated["fields"])["Customer account"] == "000999"
    assert dict(updated["fields"])["Provider"] == "Next supplier"
    assert "Customer number" in updated["missing"]


def test_contract_invoice_date_breaks_period_ties_and_empty_is_explicit():
    from utils.contract_details import latest_contract_details
    assert latest_contract_details(pd.DataFrame(), "electricity")["fields"] == []
    frame = pd.DataFrame([
        {"period_end": "2026-09-30", "invoice_date": "2026-10-01", "invoice_no": "first"},
        {"period_end": "2026-09-30", "invoice_date": "2026-10-16", "invoice_no": "corrected", "account_json": "invalid"},
    ])
    assert latest_contract_details(frame, "electricity")["invoice"] == "corrected"


def test_contract_table_preserves_identifiers_as_plain_values():
    from app.views import table

    identifier = '<b>Example & Co</b>'
    result = table("Contract", pd.DataFrame({"Provider": [identifier]}))
    assert result["rows"] == [{"Provider": identifier}]


def test_gas_consumption_uses_one_measured_unit_and_does_not_invent_percentages():
    from app.consumption import summarize

    frame = pd.DataFrame({
        "timestamp": pd.to_datetime(["2025-01-01", "2026-01-01", "2026-01-02"]),
        "gas_volume_m3": [0, 1, 2],
        "gas_energy_kwh": [0, 10, None],
    })
    result = summarize(frame, "gas")
    day, month, year = result["periods"]
    assert result["unit"] == "m³"
    assert day["total"] == 2 and day["previous"] is None and day["change"] is None
    assert month["total"] == year["total"] == 3
    assert month["previous"] == 0 and month["change"] is None


def test_leap_day_consumption_has_no_daily_baseline():
    from app.consumption import summarize

    frame = pd.DataFrame({
        "timestamp": pd.to_datetime(["2023-02-28 11:00", "2023-02-28 13:00", "2024-02-29 12:00"]),
        "consumption_kwh": [2, 9, 3],
    })
    day, month, year = summarize(frame, "electricity")["periods"]
    assert day["previous"] is None
    assert month["previous"] == year["previous"] == 2
