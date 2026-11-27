"""Exercise the dashboard over ASGI without provider calls or real ledgers."""
import asyncio
import json

from app import dashboard
from config import settings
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
