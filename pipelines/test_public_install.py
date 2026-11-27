"""Exercise the dashboard over ASGI without provider calls or real ledgers."""
import asyncio
import json
import sqlite3

from app import dashboard
from config import paths, settings
from pipelines.process_c3 import migrate_legacy_c3
from utils.car_data import load_car_data


def request(app, path, *, method="GET", query="", host="localhost:8501", headers=None, body=b""):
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

        wire_headers = {"host": host, "content-length": str(len(body)), **(headers or {})}
        await app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                   "http_version": "1.1", "method": method, "scheme": "http",
                   "path": path, "query_string": query.encode(),
                   "headers": [(key.encode(), value.encode()) for key, value in wire_headers.items()]},
                  receive, send)
        return messages[0]["status"], b"".join(message.get("body", b"") for message in messages[1:])

    return asyncio.run(exchange())


def test_empty_dashboard_opens_all_modules():
    app = dashboard.create_app()
    assert request(app, "/")[0] == 200
    assert request(app, "/static/dashboard.js")[0] == 200
    for view, options in (
        ("status", ""),
        ("energy", "kind=electricity"),
        ("energy", "kind=gas"),
        ("bills", "kind=electricity"),
        ("bills", "kind=gas"),
        *(("vehicle", f"view={view}") for view in ("overview", "fueling", "maintenance", "tasks")),
        *(("starlink", f"view={view}") for view in ("dish", "probes", "comparison", "devices")),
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
    app = dashboard.create_app()
    for kind in ("electricity", "gas"):
        for view in ("overview", "comparison", "intraday", "heatmaps"):
            status, body = request(app, "/api/view/energy", query=f"kind={kind}&view={view}")
            assert status == 200, (kind, view, body)
            assert any(figure["data"] for figure in json.loads(body)["figures"]), (kind, view)
        status, body = request(app, "/api/view/bills", query=f"kind={kind}")
        assert status == 200, (kind, body)
        assert b"DEMO-" in body


def test_populated_starlink_reads_and_writes_inside_data_directory():
    storage = settings.load_settings().paths.data_dir / "starlink"
    storage.mkdir()
    with sqlite3.connect(storage / "dish.sqlite3") as conn:
        conn.executescript("""
            CREATE TABLE history (time INTEGER, id TEXT, counter INTEGER, pop_ping_latency_ms REAL,
              pop_ping_drop_rate REAL, downlink_throughput_bps REAL, uplink_throughput_bps REAL, power_w REAL);
            INSERT INTO history VALUES (1735689600, 'synthetic', 1, 20, 0, 1000000, 200000, 30);
        """)
    app = dashboard.create_app()
    status, body = request(app, "/api/write/freeze", method="POST", headers={"x-utilities-action": "dashboard"},
                           body=b'{"note":"Synthetic test interruption"}')
    assert status == 200, body
    assert (storage / "monitor.sqlite3").is_file()
    status, body = request(app, "/api/view/starlink", query="view=dish&start=2025-01-01&end=2025-01-01")
    assert status == 200, body
    result = json.loads(body)
    assert result["metrics"]["Latest sample in range"] == "2025-01-01 00:00 UTC"
    assert len(result["figures"]) == 4 and result["figures"][0]["data"]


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
    app = dashboard.create_app()
    headers = {"x-utilities-action": "dashboard"}
    _, body = request(app, "/api/view/vehicle")
    assert b"Example Hybrid" in body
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
    app = dashboard.create_app(owner_login="owner@example.test", remote_host="dashboard.example.ts.net")
    host = "dashboard.example.ts.net"
    for path in ("/", "/api/view/vehicle", "/api/export/vehicle.csv", "/plotly.js", "/static/dashboard.js"):
        assert request(app, path, host=host)[0] == 403
        assert request(app, path, host=host, headers={"tailscale-user-login": "another@example.test"})[0] == 403
    assert request(app, "/", host="wrong.example.ts.net")[0] == 400
    assert request(app, "/", host=host, headers={"tailscale-user-login": "owner@example.test"})[0] == 200
    headers = {"tailscale-user-login": "owner@example.test"}
    assert request(app, "/api/write/fueling", method="POST", host=host, headers=headers)[0] == 403
    headers["x-utilities-action"] = "dashboard"
    assert request(app, "/api/write/electricity", method="POST", host=host, headers=headers, body=b"plain text")[0] == 400
