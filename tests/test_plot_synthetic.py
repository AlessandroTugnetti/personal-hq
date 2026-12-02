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


def test_contract_summary_preserves_provider_as_plain_text():
    from app.views import contract_summary

    provider = '<b>Example & Co</b>'
    result = contract_summary(pd.DataFrame([{"provider": provider}]), "sharing", "Energy sharing")
    assert result["provider"] == provider


def test_supplier_timeline_keeps_documented_precision_and_detects_a_later_switch():
    from app.milestones import supplier_milestones

    frame = pd.DataFrame([
        {"period_start": "2023-02-01", "account_json": '{"provider":"First supplier"}'},
        {"period_start": "2024-06-01", "account_json": '{"provider":"Brand (Next supplier)"}'},
        {"period_start": "2024-07-01", "account_json": '{"provider":"Brand (Next supplier)"}'},
        {"period_start": "2024-08-01", "source": pd.NA},
        {"period_start": "2025-01-03", "provider": "First supplier"},
    ])
    configured = [{"date": "2024-06", "label": "Next supplier", "note": "First billed month"}]

    events = supplier_milestones(frame, configured)

    assert [event["date"] for event in events] == ["2023-02-01", "2024-06", "2025-01-03"]
    assert events[1] == configured[0]
    assert events[0]["label"] == events[-1]["label"] == "First supplier"


def test_consumption_timeline_preserves_prior_supplier_at_start_of_comparison():
    from app.consumption import supplier_markers

    changes = [
        {"date": "2023-10-12", "label": "First supplier"},
        {"date": "2024-02-12", "label": "Next supplier"},
        {"date": "2024-03-03", "label": "Future supplier"},
    ]
    latest = pd.Timestamp("2024-02-25")

    assert supplier_markers(changes, latest, "year") == [
        {**changes[0], "category": "Jan"}, {**changes[1], "category": "Feb"},
    ]
    assert supplier_markers(changes, latest, "month") == [
        {**changes[0], "category": "1"}, {**changes[1], "category": "12"},
    ]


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
        "timestamp": pd.to_datetime(["2023-02-28 11:00", "2023-02-28 13:00", "2024-02-28 13:00", "2024-02-29 12:00"]),
        "consumption_kwh": [2, 9, 9, 3],
    })
    day, month, year = summarize(frame, "electricity")["periods"]
    assert day["previous"] is None
    current, threshold = day["chart"]["series"]
    assert current["name"] == "2024 consumption" and current["type"] == "bar"
    assert threshold["reference"] and set(threshold["points"]) == {3}
    assert month["previous"] == year["previous"] == 9
    assert month["total"] == year["total"] == 12
    assert month["change"] == year["change"] == 0


@pytest.mark.parametrize("kind", ["electricity", "gas"])
def test_consumption_peaks_use_matching_calendar_slots_and_recent_years(kind):
    from app.consumption import summarize

    stamps = pd.date_range("2024-01-01", "2026-03-31 18:00", freq="h")
    readings = pd.Series(1.0, index=stamps)
    readings.loc[(stamps.month == 1) & (stamps.year == 2024)] = 12
    readings.loc[(stamps.month == 2) & (stamps.year == 2026)] = 12
    readings.loc[(stamps.month == 3) & (stamps.day == 5)] += 25
    readings.loc[(stamps.month == 3) & (stamps.dayofweek == stamps[-1].dayofweek) & (stamps.hour == 19)] += 10
    result = summarize(pd.DataFrame({"timestamp": stamps, "consumption_kwh": readings.to_numpy()}), kind)
    day, month, year = result["periods"]
    assert day["historical_peaks"][0]["label"] == "19:00"
    assert month["historical_peaks"][0]["label"] == "5"
    assert year["historical_peaks"][0]["label"] == "Feb"
    assert all(len(card["historical_peaks"]) == 3 for card in (day, month, year))


def test_annual_change_and_chart_ignore_unpaired_readings_but_total_keeps_them():
    from app.consumption import summarize

    frame = pd.DataFrame({
        "timestamp": pd.to_datetime(["2025-01-01", "2025-02-01", "2025-03-01",
                                     "2026-02-01", "2026-03-01", "2026-03-02"]),
        "consumption_kwh": [999, 10, 8, 12, 6, 500],
        "active_power_kw": [0, 1, 2, 1, 2, 4],
    })
    day, month, year = summarize(frame, "electricity")["periods"]
    assert year["total"] == 518
    assert year["previous"] == 18
    assert year["change"] == 0 and year["matched_subset"]
    assert year["chart"]["series"][0]["points"][:3] == [None, 12, 6]
    assert year["chart"]["series"][1]["points"][:3] == [None, 10, 8]
    for period in (day, month, year):
        assert "exceedance" not in period
        assert period["chart"]["axes"] == ["kWh", "kW"]
        current, *priors, threshold = period["chart"]["series"]
        assert current["name"] == "2026 consumption"
        assert [prior["name"] for prior in priors] == ([] if period is day else ["2025 consumption"])
        assert threshold["axis"] == 1 and threshold["name"] == "3 kW threshold"
        assert threshold["reference"] and set(threshold["points"]) == {3}
    assert [len(period["chart"]["series"])
            for period in summarize(frame.drop(columns="active_power_kw"), "electricity")["periods"]] == [2, 3, 3]
    assert all(len(period["chart"]["axes"]) == 1 for period in summarize(frame, "gas")["periods"])


def test_energy_rate_excludes_full_sharing_bill_and_uses_supplier_line_quantity():
    from app.plots import _combined_electricity_monthly_frame

    supplier = pd.DataFrame([{
        "period_end": "2026-03-31", "consumption_kwh": 0.2, "total_bill_eur": 25,
        "energy_amount_eur": 21, "energie_consommation_jour_quantity": 100,
    }])
    sharing = pd.DataFrame([{
        "period_end": "2026-03-31", "shared_consumption_kwh": 20, "total_bill_eur": 2100,
        "energy_unit_price_eur_per_kwh": 0.16, "all_in_eur_per_kwh": 105,
    }])
    result = _combined_electricity_monthly_frame(supplier, sharing).iloc[0]
    assert result["supplier_energy_tariff_eur_per_kwh"] == pytest.approx(0.21)
    assert result["sharing_all_in_eur_per_kwh"] == 105
    assert result["weighted_energy_tariff_eur_per_kwh"] == pytest.approx((0.21 * 0.2 + 0.16 * 20) / 20.2)
    result = _combined_electricity_monthly_frame(supplier, sharing.drop(columns=["energy_unit_price_eur_per_kwh"])).iloc[0]
    assert pd.isna(result["weighted_energy_tariff_eur_per_kwh"])
