from __future__ import annotations

import pandas as pd
import pytest

from pipelines.process_c3 import build_c3_master_from_tables
from app.car_module import (
    _fueling_insights,
    resolve_subtype_value,
    resolve_vendor_value,
    should_enable_custom_subtype,
    should_enable_custom_vendor,
)
from utils.car_data import (
    _ensure_event_type,
    _ensure_vendor,
    normalize_task_category,
)


def test_build_c3_master_from_tables_normalizes_event_dates_and_parents() -> None:
    tables = {
        "DimVehicle.csv": pd.DataFrame(
            [{"VehicleKey": "V1", "VIN": "VIN1", "FirstRegistrationDate": "2016-06-01"}]
        ),
        "FactFueling.csv": pd.DataFrame(
            [{"FuelKey": "F1", "DateKey": 20250301, "VehicleKey": "V1", "Liters": 42.5}]
        ),
        "FactMaintenanceItems.csv": pd.DataFrame(
            [{"MaintItemKey": "MI1", "MaintKey": "M1", "ItemKey": "I1", "Qty": 1}]
        ),
    }

    master = build_c3_master_from_tables(tables)

    assert set(master["record_type"]) == {"vehicle", "fueling", "maintenance_item"}
    fueling = master.loc[master["record_type"] == "fueling"].iloc[0]
    item = master.loc[master["record_type"] == "maintenance_item"].iloc[0]
    vehicle = master.loc[master["record_type"] == "vehicle"].iloc[0]

    assert fueling["event_date"] == pd.Timestamp("2025-03-01")
    assert item["parent_record_id"] == "M1"
    assert vehicle["event_date"] == pd.Timestamp("2016-06-01")


def test_task_category_mapping_covers_maintenance_and_compliance() -> None:
    assert normalize_task_category(subtype="Annual Service") == "annual_maintenance"
    assert normalize_task_category(subtype="Timing Belt Service") == "timing_belt"
    assert normalize_task_category(compliance_type="CTExpiry", notes="technical inspection expiry") == "ct_due"


def test_custom_field_helpers_enable_and_resolve_values() -> None:
    assert should_enable_custom_subtype("Custom subtype")
    assert should_enable_custom_vendor("Custom vendor")
    assert not should_enable_custom_subtype("Annual Service")
    assert not should_enable_custom_vendor("Example Motors")
    assert resolve_subtype_value("Custom subtype", "  Annual Maintenance Plus  ") == "Annual Maintenance Plus"
    assert resolve_vendor_value("Custom vendor", "  Example Motors  ") == "Example Motors"
    assert resolve_subtype_value("Timing Belt Service", "ignored") == "Timing Belt Service"
    assert resolve_vendor_value("CAR AVENUE", "ignored") == "CAR AVENUE"


def test_vendor_and_subtype_persistence_prevent_case_insensitive_duplicates() -> None:
    master = pd.DataFrame(
        [
            {"record_type": "vendor", "VendorKey": 4, "VendorName": "Example Motors"},
            {"record_type": "event_type", "EventTypeKey": 83, "EventType": "Maintenance", "SubType": "Annual Maintenance"},
        ]
    )

    updated_master, vendor_key = _ensure_vendor(master, "  example motors  ")
    updated_master, event_type_key = _ensure_event_type(updated_master, "  annual maintenance  ", event_type="Maintenance")

    assert vendor_key == 4
    assert event_type_key == 83
    assert len(updated_master.loc[updated_master["record_type"] == "vendor"]) == 1
    assert len(updated_master.loc[updated_master["record_type"] == "event_type"]) == 1


def test_fueling_insights_exclude_anomalous_gap_and_follow_new_entries() -> None:
    dates = pd.date_range("2026-01-01", periods=6, freq="21D")
    frame = pd.DataFrame({
        "date": dates,
        "OdometerKM": [100, 200, 300, 400, 500, 1000],
        "Liters": [10] * 6,
    })
    insights = _fueling_insights(frame)
    assert insights["refuels_per_month"] == pytest.approx(365.2425 / 12 / 21)
    assert insights["days_per_refuel"] == pytest.approx(21)
    assert insights["km_per_litre"] == pytest.approx(10)
    assert insights["litres_per_100km"] == pytest.approx(10)
    assert insights["intervals_used"] == 4
    assert insights["intervals_excluded"] == 1

    completed = frame.copy()
    completed.loc[5, "Liters"] = 25
    completed = pd.concat([completed, pd.DataFrame([{
        "date": dates[4] + pd.Timedelta(days=10), "OdometerKM": 750, "Liters": 25,
    }])], ignore_index=True)
    completed_insights = _fueling_insights(completed)
    assert completed_insights["intervals_excluded"] == 0
    assert completed_insights["km_per_litre"] == pytest.approx(10)

    updated = pd.concat([frame, pd.DataFrame([{
        "date": dates[-1] + pd.Timedelta(days=21), "OdometerKM": 1100, "Liters": 10,
    }])], ignore_index=True)
    assert _fueling_insights(updated)["intervals_used"] == 5

    ordinary_variation = pd.DataFrame({
        "date": pd.date_range("2026-01-01", periods=7, freq="21D"),
        "OdometerKM": [100, 200, 300, 400, 500, 600, 730],
        "Liters": [10] * 7,
    })
    assert _fueling_insights(ordinary_variation)["intervals_excluded"] == 0


def test_fueling_insights_rank_stations_by_litre_weighted_price() -> None:
    frame = pd.DataFrame({
        "date": pd.date_range("2026-01-01", periods=5, freq="7D"),
        "StationBrand": ["Example Fuel North", "example fuel north", "Example Fuel South", "Example Fuel South", "One-off"],
        "Liters": [10, 30, 10, 10, 10],
        "TotalCost": [20, 45, 17, 17, 5],
    })
    winner = _fueling_insights(frame)["best_station"]
    assert winner == {"name": "example fuel north", "eur_per_litre": 1.625, "visits": 2}
    assert _fueling_insights(frame.iloc[:2])["best_station"] is None
    assert _fueling_insights(pd.DataFrame())["refuels_per_month"] is None
