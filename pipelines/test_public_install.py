"""Exercise the dashboard over ASGI without provider calls or real ledgers."""
import asyncio
import json

from app import dashboard, owner_access
from config import paths, settings
from pipelines.process_c3 import migrate_legacy_c3
from utils.car_data import load_car_data


EXAMPLE = "your-key-here"


def request(app, path, *, method="GET", query="", host="127.0.0.1:8501", headers=None, body=b""):
    async def exchange():
        messages = []
        incoming = iter([{"type": "http.request", "body": body, "more_body": False}])

        async def send(message):
            # FileResponse may reuse the underlying buffer until send completes.
            messages.append(message.copy())

        disconnect = asyncio.Event()

        async def receive():
            if message := next(incoming, None):
                return message
            await disconnect.wait()
            return {"type": "http.disconnect"}

        wire_headers = {"host": host, "content-length": str(len(body)), "authorization": f"Bearer {EXAMPLE}", **(headers or {})}
        await app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                   "http_version": "1.1", "method": method, "scheme": "http",
                   "path": path, "query_string": query.encode(),
                   "headers": [(key.encode(), value.encode()) for key, value in wire_headers.items()]},
                  receive, send)
        return messages[0]["status"], b"".join(message.get("body", b"") for message in messages[1:])

    return asyncio.run(exchange())


def test_empty_dashboard_opens_all_modules():
    app = dashboard.create_app(key=EXAMPLE)
    assert request(app, "/")[0] == 200
    assert request(app, "/static/dashboard.js")[0] == 200
    assert request(app, "/static/vendor/gentelella/gentelella.css")[0] == 200
    assert request(app, "/static/vendor/gentelella/LICENSE.txt")[0] == 200
    for view, options in (
        ("status", ""),
        ("energy", "kind=electricity"),
        ("energy", "kind=gas"),
        ("bills", "kind=electricity"),
        ("bills", "kind=gas"),
        *(("vehicle", f"view={view}") for view in ("overview", "fueling", "maintenance", "tasks")),
    ):
        status, body = request(app, f"/api/view/{view}", query=options)
        assert status == 200, (view, options, body)
        assert isinstance(json.loads(body), dict)
    assert not list(settings.load_settings().paths.data_dir.rglob("*.csv"))


def test_native_dashboard_loads_external_data_directory(monkeypatch, tmp_path):
    target = tmp_path / "private"
    monkeypatch.delenv("UTILITIES_DATA_DIR", raising=False)

    def load_environment(_):
        monkeypatch.setenv("UTILITIES_DATA_DIR", str(target))

    monkeypatch.setattr(paths, "load_dotenv", load_environment)
    assert paths.get_paths().c3_master == target / "c3" / "c3_master.csv"
    assert paths.get_paths(tmp_path).data_dir == tmp_path / "data"


def test_populated_energy_and_bill_views():
    data = settings.load_settings().paths
    data.electricity_master.write_text(
        "timestamp,consumption_kwh,power_kw,source\n"
        "2025-01-01T12:00:00+01:00,0.5,2,leneda_electricity\n"
        "2025-01-01T12:15:00+01:00,0.75,3,leneda_electricity\n", encoding="utf-8",
    )
    data.gas_master.write_text(
        "timestamp,gas_volume_m3,gas_energy_kwh,source\n"
        "2025-01-01T12:00:00+01:00,0.2,2,leneda_gas\n"
        "2025-01-01T12:15:00+01:00,0.3,3,leneda_gas\n", encoding="utf-8",
    )
    data.electricity_bills_master.write_text(
        "invoice_no,period_start,period_end,total_bill_eur,consumption_kwh\n"
        "DEMO-01,2025-01-01,2025-01-31,25,100\n", encoding="utf-8",
    )
    data.gas_bills_master.write_text(
        "invoice_no,period_start,period_end,invoice_kind,gaz_ttc,total_consumption_m3\n"
        "DEMO-02,2025-01-01,2025-01-31,annual_settlement,50,25\n", encoding="utf-8",
    )
    app = dashboard.create_app(key=EXAMPLE)
    for kind in ("electricity", "gas"):
        for view in ("overview", "comparison", "intraday", "heatmaps"):
            status, body = request(app, "/api/view/energy", query=f"kind={kind}&view={view}")
            assert status == 200, (kind, view, body)
            assert any(figure["data"] for figure in json.loads(body)["figures"]), (kind, view)
        status, body = request(app, "/api/view/bills", query=f"kind={kind}")
        assert status == 200, (kind, body)
        assert b"DEMO-" in body


def test_energy_overview_updates_every_chart_for_the_selected_range():
    data = settings.load_settings().paths
    data.electricity_master.write_text(
        "timestamp,consumption_kwh,power_kw,source\n"
        "2025-01-01T12:00:00+01:00,2,8,leneda_electricity\n"
        "2025-02-20T12:00:00+01:00,0.5,2,leneda_electricity\n"
        "2025-03-01T12:00:00+01:00,1,4,leneda_electricity\n", encoding="utf-8",
    )
    data.electricity_bills_master.write_text(
        "invoice_no,period_start,period_end,total_bill_eur,consumption_kwh\n"
        "DEMO-01,2025-01-01,2025-01-31,25,100\n"
        "DEMO-02,2025-03-01,2025-03-31,35,120\n", encoding="utf-8",
    )
    app = dashboard.create_app(key=EXAMPLE)
    status, body = request(app, "/api/view/energy", query="start=2025-03-01&end=2025-03-01")
    assert status == 200, body
    payload = json.loads(body)
    assert payload["reading_summary"] == {"count": 1, "average": 4.0, "peak": 4.0, "unit": "kW"}
    readings, trend, bills = payload["figures"]
    assert {str(value)[:10] for trace in readings["data"] for value in trace["x"]} == {"2025-03-01"}
    assert [value[:10] for value in trend["data"][0]["x"]] == ["2025-03-01"]
    assert trend["data"][0]["y"] == [3]
    assert {value[:7] for trace in bills["data"] for value in trace["x"]} == {"2025-03"}

    status, body = request(app, "/api/view/energy", query="end=2024-12-31")
    assert status == 200, body
    payload = json.loads(body)
    assert payload["message"] == "No readings or bills in this date range."
    assert "reading_summary" not in payload


def test_vehicle_import_post_and_export(tmp_path):
    imports = tmp_path / "imports"
    imports.mkdir()
    (imports / "DimVehicle.csv").write_text(
        "VehicleKey,VIN,Make,Model,FirstRegistrationDate\n"
        "27,TEST-VIN,Example,Example Hybrid,2020-01-01\n", encoding="utf-8",
    )
    (imports / "FactFueling.csv").write_text(
        "FuelKey,DateKey,VehicleKey,OdometerKM,Liters,TotalCost,StationBrand\n"
        "1,20250101,27,1000,20,30,Example Station\n", encoding="utf-8",
    )
    migrate_legacy_c3(imports)
    app = dashboard.create_app(key=EXAMPLE)
    headers = {"x-utilities-action": "dashboard"}
    _, body = request(app, "/api/view/vehicle")
    assert b"Example Hybrid" in body
    status, body = request(app, "/api/view/vehicle", query="view=fueling")
    assert status == 200, body
    fueling = json.loads(body)
    assert len(fueling["figures"][0]["data"]) == 2
    entry = fueling["tables"][0]["rows"][0]
    assert entry["PricePerLiter"] is None and entry["Notes"] is None
    status, body = request(app, "/api/write/fueling", method="POST", headers=headers,
                           body=b'{"date":"2025-01-15","odometer_km":1300,"liters":23,"total_cost":35}')
    assert status == 200, body
    status, body = request(app, "/api/write/maintenance", method="POST", headers=headers,
                           body=b'{"date":"2025-01-16","odometer_km":1301,"subtype":"Inspection","total_cost":45}')
    assert status == 200, body
    bundle = load_car_data()
    assert bundle.vehicle["VehicleKey"].tolist() == [27]
    assert bundle.fueling["VehicleKey"].tolist() == [27, 27]
    assert bundle.fueling["Liters"].sum() == 43
    assert bundle.maintenance["VehicleKey"].tolist() == [27]
    status, csv = request(app, "/api/export/vehicle.csv")
    assert status == 200 and b"23" in csv


def test_owner_and_write_guards():
    app = dashboard.create_app(key=EXAMPLE)
    for path in ("/api/view/status", "/api/view/vehicle", "/api/export/vehicle.csv"):
        assert request(app, path, headers={"authorization": ""})[0] == 401
        assert request(app, path, headers={"authorization": "Bearer different-key"})[0] == 401
        assert request(app, path, headers={"origin": "https://public.example"})[0] == 403
    assert request(app, "/", headers={"authorization": ""})[0] == 200
    assert request(app, "/", host="public.example")[0] == 400
    assert request(app, "/api/view/status", headers={"origin": owner_access.ORIGIN})[0] == 200
    assert request(app, "/api/write/fueling", method="POST", headers={"authorization": ""})[0] == 401
    assert request(app, "/api/write/fueling", method="POST")[0] == 403
    assert request(app, "/api/write/electricity", method="POST",
                   headers={"x-utilities-action": "dashboard"}, body=b"plain text")[0] == 400


def test_owner_key_is_stable_and_private(tmp_path):
    value = owner_access.owner_key(tmp_path)
    assert len(value) == 43
    assert owner_access.owner_key(tmp_path) == value
    assert (tmp_path / ".dashboard-owner").stat().st_mode & 0o777 == 0o600
