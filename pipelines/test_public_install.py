"""Exercise the dashboard over ASGI without provider calls or real ledgers."""
import asyncio
from contextlib import nullcontext
import json
from types import SimpleNamespace

from app import budget, dashboard, investments, owner_access
from config import paths, settings
from pipelines.process_c3 import migrate_legacy_c3
from pipelines import process_sharing_invoices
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
    assert request(app, "/static/vendor/echarts/echarts.js")[0] == 200
    assert request(app, "/plotly.js")[0] == 404
    assert request(app, "/static/vendor/gentelella/gentelella.css")[0] == 200
    assert request(app, "/static/vendor/gentelella/LICENSE.txt")[0] == 200
    for view, options in (
        ("status", ""),
        ("energy", "kind=electricity"),
        ("energy", "kind=gas"),
        ("bills", "kind=electricity"),
        ("bills", "kind=gas"),
        ("investments", ""),
        ("investments", "provider=overview"),
        ("budget", ""),
        ("income", ""),
        *(("vehicle", f"view={view}") for view in ("overview", "fueling", "maintenance", "tasks")),
    ):
        status, body = request(app, f"/api/view/{view}", query=options)
        assert status == 200, (view, options, body)
        assert isinstance(json.loads(body), dict)
    assert not list(settings.load_settings().paths.data_dir.rglob("*.csv"))


def test_budget_reconciles_import_and_updates_totals_without_double_counting_pension(monkeypatch):
    app = dashboard.create_app(key=EXAMPLE)
    first = [
        "COMPTE COURANT EN EUR : IBAN LU00 0000 0000 0000 0001",
        "TITULAIRE : EXAMPLE HOLDER",
        "Date Libellé Extrait 001 : 01.01.2025 - 31.01.2025 Date valeur Montant en EUR",
        "Ancien Solde 0,00+",
        "10.01.25 VIREMENT DE LA PART DE EXAMPLE HOLDER 10.01.25 700,00+",
        "20.01.25 DOMICILIATION SOUSCRIPTIONS PREVOYANCE VIEILLESSE 20.01.25 100,00-",
    ]
    continued = [
        "Date Libellé (Suite) Compte : IBAN LU00 0000 0000 0000 0001 Date valeur Montant en EUR",
        "23.01.25 VIREMENT EN FAVEUR DE EXAMPLE MERCHANT 23.01.25 20,00-",
        "Communication : Example purchase",
        "23.01.25 VIREMENT EN FAVEUR DE EXAMPLE MERCHANT 23.01.25 20,00-",
        "Communication : Example purchase",
        "Nouveau Solde 560,00+",
    ]

    def pages(content):
        last = continued if content == b"%PDF-valid" else [*continued[:-1], "Nouveau Solde 50,00+"]
        return iter([first, last, ["A debit advice", continued[1]]])

    monkeypatch.setattr("app.budget.pdf_pages", pages)
    write = {"method": "POST", "headers": {"x-utilities-action": "dashboard"}}
    assert request(app, "/api/write/budget-pdf", body=b"%PDF-invalid", **write)[0] == 400
    _, body = request(app, "/api/view/budget")
    assert json.loads(body)["accounts"] == []
    assert request(app, "/api/view/budget", headers={"authorization": ""})[0] == 401
    assert request(app, "/api/write/budget-pdf", method="POST", body=b"%PDF-valid")[0] == 403
    status, body = request(app, "/api/write/budget-pdf", body=b"%PDF-valid", **write)
    assert status == 200 and "4 new bank" in json.loads(body)["message"]
    status, body = request(app, "/api/write/budget-pdf", body=b"%PDF-valid", **write)
    assert status == 200 and "0 new bank" in json.loads(body)["message"]

    status, body = request(app, "/api/view/budget")
    data = json.loads(body)
    assert status == 200 and b"LU00" not in body
    assert (data["income"], data["expenses"], data["net"]) == (700, 40, 660)
    assert data["ratio"] == 100 * 40 / 700
    assert not {"groups", "categories"}.intersection(data)
    assert data["breakdown"] == {
        "income": [{"name": "Uncategorized", "amount": 700}],
        "expenses": [{"name": "Uncategorized", "amount": 40}],
    }
    assert b"Example purchase" not in body
    with budget.ledger() as db:
        income = db.execute(budget.ROWS + " WHERE cents = 70000").fetchone()
    assert income["category"] == "Uncategorized" and income["reason"] == "Possible own-account transfer"
    category = "Transfer between own accounts"
    status, _ = request(app, "/api/write/budget-category", **write,
                        body=json.dumps({"group": income["group_id"], "category": category}).encode())
    assert status == 404
    budget.set_category(income["group_id"], category)
    account = data["accounts"][0]["id"]
    csv = b"account,date,description,amount\nOther account,2025-01-10,Refund,200.00\n"
    assert request(app, "/api/write/budget-csv", body=csv, **write)[0] == 200
    assert json.loads(request(app, "/api/view/budget")[1])["income"] == 200
    status, body = request(app, "/api/view/budget", query=f"account={account}")
    assert status == 200
    funded = json.loads(body)
    assert (funded["income"], funded["expenses"], funded["net"]) == (700, 40, 660)
    assert funded["ratio"] == 100 * 40 / 700

    with investments.ledger(write=True) as db:
        db.execute("INSERT INTO statements VALUES (?, ?)", ("2025-01-15", '[{"value":"500"}]'))
        db.execute("INSERT INTO requests VALUES (?, ?, ?)", ("sample-order", "2025-01-12", '[{"amount":"50"}]'))
        db.execute("INSERT INTO pension_statements VALUES (?, ?, ?, ?, ?)",
                   ("2025-01-21", "example", "200", "100", "2"))
    status, body = request(app, "/api/view/investments", query="provider=overview")
    data = json.loads(body)
    assert status == 200
    assert (data["total"], data["invested"], data["withdrawn"]) == ("700", "100", "0")
    assert data["movements"] == [
        {"provider": "Pension plan", "day": "2025-01-21", "amount": "100", "evidence": "Pension statement"}
    ]
    assert [source["movement_count"] for source in data["sources"]] == [0, 1]
    cash_flow = data["figures"][0]
    assert cash_flow["series"][-1]["points"] == [100]
    assert cash_flow["categories"] == ["2025-01-31"]
    assert cash_flow["milestones"] == [
        {"date": "2025-01-20", "label": "Spuerkeess S-Pension", "note": "First documented pension record"},
    ]

    later = (b"account,date,description,amount\n"
             b"Other account,2025-02-21,Plan prev. vieillesse,-100\n"
             b"Other account,2025-03-05,Copernico SIM,50\n")
    assert request(app, "/api/write/budget-csv", body=later, **write)[0] == 200
    data = json.loads(request(app, "/api/view/investments", query="provider=overview")[1])
    assert [source["movement_count"] for source in data["sources"]] == [1, 2]
    assert data["figures"][0]["series"][1]["points"] == [0, 0, -50]
    assert data["figures"][0]["series"][-1]["points"] == [100, 200, 150]


def test_confirmed_counterparties_apply_to_existing_and_future_statements(monkeypatch):
    iban = "LU00 0000 0000 0000 0001"

    def statement(account, month, number, opening, closing, *payments):
        return [
            f"COMPTE COURANT EN EUR : IBAN {account}",
            "TITULAIRE : EXAMPLE HOLDER",
            f"Date Libellé Extrait {number} : 01.{month}.2025 - 28.{month}.2025 Date valeur Montant en EUR",
            f"Ancien Solde {opening}+",
            *payments,
            f"Nouveau Solde {closing}+",
        ]

    initial = statement(iban, "01", "001", "0,00", "25,00",
                        "08.01.25 VIREMENT DE LA PART DE MME EXAMPLE SENDER 08.01.25 25,00+")
    later = statement(iban, "02", "002", "25,00", "88,00",
                      "02.02.25 VIREMENT DE LA PART DE Sender Example 02.02.25 40,00+",
                      "Communication : New purpose text",
                      "06.02.25 VIREMENT INSTANTANE S-NET : 001-123456 EN FAVEUR DE Example Sender 06.02.25 12,00-",
                      "09.02.25 VIREMENT DE LA PART DE Example Sender Junior 09.02.25 35,00+")
    other = statement("LU00 0000 0000 0000 0002", "02", "001", "0,00", "5,00",
                      "10.02.25 VIREMENT DE LA PART DE Example Sender 10.02.25 5,00+")
    documents = {b"initial": [initial], b"later": [later, other]}
    monkeypatch.setattr(budget, "pdf_pages", lambda content: iter(documents[content]))

    assert "1 new bank" in budget.import_pdf(b"initial")
    account, _ = budget.account_identity(iban)
    budget.set_counterparty_rules(account, [
        ("Example Sender", True, budget.REIMBURSEMENTS, True),
        ("Example Sender", False, budget.REIMBURSEMENTS, True),
    ])
    assert "4 new bank" in budget.import_pdf(b"later")
    assert "0 new bank" in budget.import_pdf(b"later")
    with budget.ledger() as db:
        rows = db.execute(budget.ROWS + " ORDER BY day").fetchall()
    assert [row["category"] for row in rows] == [
        budget.REIMBURSEMENTS, budget.REIMBURSEMENTS, budget.REIMBURSEMENTS,
        budget.UNCATEGORIZED, budget.UNCATEGORIZED,
    ]
    assert [row["reason"] == budget.RECONCILE_COUNTERPARTY for row in rows] == [True, True, True, False, False]


def test_investment_imports_distinguish_orders_and_start_nav_at_subscription(monkeypatch):
    app = dashboard.create_app(key=EXAMPLE)
    profiles = {
        b"%PDF-example-statement": (
            "Data stampa: 31/01/2025\nFO FONDI\nControvalore in EUR\n"
            "FAKE-POSITION Example Fund ZZ0000000001 EUR 100,00 03/01/2025 110,00"
        ),
        b"%PDF-example-request": (
            "N° pratica ISIN e descrizione comparto\nRimborso parziale\n"
            "FAKE-ORDER ZZ0000000001 Example Fund 20,00 2,000\nLuogo e data: Example 21/01/2025"
        ),
    }
    monkeypatch.setattr(investments.pdfplumber, "open", lambda stream: nullcontext(
        SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: profiles[stream.getvalue()], close=lambda: None)])
    ))
    statement, order = profiles
    post = {"method": "POST", "headers": {"x-utilities-action": "dashboard"}}
    path = "/api/write/investment-pdf"
    assert request(app, path, body=statement, method="POST")[0] == 403
    for content in (statement, order):
        assert request(app, path, body=content, **post)[0] == 200
        status, body = request(app, path, body=content, **post)
        assert status == 200 and "already imported" in json.loads(body)["message"]
    nav = b"isin,date,nav,currency\nZZ0000000001,2025-01-02,1,USD\nZZ0000000001,2025-01-03,5,USD\nZZ0000000001,2025-01-30,6,USD\n"
    assert request(app, "/api/write/investment-nav", body=nav, **post)[0] == 200
    assert request(app, "/api/write/investment-nav", body=nav.replace(b"USD", b"EUR"), **post)[0] == 400
    assert request(app, "/api/view/investments", headers={"authorization": ""})[0] == 401
    movements = (b"account,date,description,amount\n"
                 b"Example,2025-01-08,Copernico SIM,-100\n"
                 b"Example,2025-01-08,Copernico SIM,-30\n"
                 b"Example,2025-01-08,Copernico SIM,20\n")
    assert request(app, "/api/write/budget-csv", body=movements, **post)[0] == 200
    status, body = request(app, "/api/view/investments")
    view = json.loads(body)
    assert status == 200 and view["total"] == "110.00" and view["priced_funds"] == 1
    assert len(view["requests"]) == 1 and view["requests"][0]["units"] == "2.000"
    assert view["statement_history"] == [
        {"day": "2025-01-31", "value": "110.00", "contribution": None, "withdrawal": None},
        {"day": "2025-01-08", "value": None, "contribution": "130", "withdrawal": "20"},
    ]
    assert view["positions"][0]["nav"]["currency"] == "USD"
    assert "FAKE-ORDER" not in body.decode() and "FAKE-POSITION" not in body.decode()
    chart, = view["figures"]
    assert chart["timeline"] and chart["categories"] == ["2025-01-03", "2025-01-30"]
    assert [round(value) for value in chart["series"][0]["points"]] == [0, 20]


def test_pension_import_preserves_statement_dates_and_separates_nav_from_value(monkeypatch):
    def statement(day, value, nav, contract="0000000000/01"):
        return (
            f"Extrait S-Pension\nconcerne: contrat S-Pension n° {contract}\n"
            f"Souscription LUX-PENSION 100%\nMontant du versement : 100,00 EUR\n"
            f"Prix d’une part : {nav} EUR\n"
            f"Valeur actuelle du contrat S-Pension au {day} : {value} EUR"
        )

    first = statement("10.01.2025", "100,00", "200,00")
    latest = statement("10.04.2025", "300,00", "250,00")
    sources = {
        b"%PDF-bundle": [latest, "Unrelated bank activity mentioning S-Pension", first, first],
        b"%PDF-conflict": [statement("10.04.2025", "900,00", "250,00")],
        b"%PDF-other-contract": [statement("10.05.2025", "400,00", "250,00", "0000000000/02")],
        b"%PDF-malformed": [first, "Extrait S-Pension\nMissing figures"],
    }
    monkeypatch.setattr(investments.pdfplumber, "open", lambda stream: nullcontext(SimpleNamespace(
        pages=[SimpleNamespace(extract_text=lambda page=page: page, close=lambda: None)
               for page in sources[stream.getvalue()]]
    )))
    app = dashboard.create_app(key=EXAMPLE)
    view = "/api/view/investments"
    path = "/api/write/pension-pdf"
    query = "provider=pension"
    post = {"method": "POST", "headers": {"x-utilities-action": "dashboard"}}
    with investments.ledger(write=True) as db:
        db.execute("DROP TABLE pension_statements")  # Existing Copernico-only ledger.
    assert json.loads(request(app, view, query=query)[1]) == {"statements": [], "figures": []}
    assert request(app, view, query=query, headers={"authorization": ""})[0] == 401
    assert request(app, path, method="POST", headers={**post["headers"], "authorization": ""})[0] == 401
    assert request(app, path, body=b"%PDF-malformed", **post)[0] == 400
    assert json.loads(request(app, view, query=query)[1])["statements"] == []
    status, body = request(app, path, body=b"%PDF-bundle", **post)
    assert status == 200 and "2 pension statements" in json.loads(body)["message"]
    status, body = request(app, path, body=b"%PDF-bundle", **post)
    assert status == 200 and "already imported" in json.loads(body)["message"]
    assert request(app, path, body=b"%PDF-conflict", **post)[0] == 400
    assert request(app, path, body=b"%PDF-other-contract", **post)[0] == 400

    status, body = request(app, view, query=query)
    data = json.loads(body)
    assert status == 200 and b"0000000000/01" not in body
    assert [row["day"] for row in data["statements"]] == ["2025-04-10", "2025-01-10"]
    assert data["statements"][0]["value"] == "300.00"
    assert data["documented_contributions"] == "200.00" and data["fund_change"] == 25
    value, nav = data["figures"]
    assert value["categories"] == nav["categories"] == ["2025-01-10", "2025-04-10"]
    assert value["milestones"] == nav["milestones"] == [
        {"date": "2025-01-10", "label": "Spuerkeess S-Pension", "note": "First documented pension record"},
    ]
    assert value["series"][0]["points"] == [100, 300]
    assert nav["series"][0]["points"] == [0, 25]
    assert json.loads(request(app, view)[1])["positions"] == []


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
        "invoice_no,period_start,period_end,total_bill_eur,consumption_kwh,account_json\n"
        'DEMO-01,2025-01-01,2025-01-31,25,100,"{""contract_no"":""TEST-ELECTRICITY""}"\n', encoding="utf-8",
    )
    data.electricity_sharing_bills_master.write_text(
        "invoice_no,period_end,shared_consumption_kwh,total_bill_eur,energy_unit_price_eur_per_kwh,provider\n"
        "DEMO-03,2025-01-31,20,5,0.18,WattSwap\n", encoding="utf-8",
    )
    data.gas_bills_master.write_text(
        "invoice_no,period_start,period_end,invoice_kind,gaz_ttc,total_consumption_m3,contract_no\n"
        "DEMO-02,2025-01-01,2025-01-31,annual_settlement,50,25,TEST-GAS\n", encoding="utf-8",
    )
    app = dashboard.create_app(key=EXAMPLE)
    for kind in ("electricity", "gas"):
        status, body = request(app, "/api/view/energy", query=f"kind={kind}")
        assert status == 200, (kind, body)
        assert [card["period"] for card in json.loads(body)["periods"]] == ["day", "month", "year"]
        status, body = request(app, "/api/view/utilities", query=f"kind={kind}")
        assert status == 200, (kind, body)
        view = json.loads(body)
        assert len(view["consumption"]["periods"]) == 3
        assert any(figure["series"] and figure["glossary"] for figure in view["figures"])
        assert ["Contract number", f"TEST-{kind.upper()}"] in view["contracts"][0]["identifiers"]
        if kind == "electricity":
            assert ["Latest invoice", "DEMO-03"] in view["contracts"][1]["identifiers"]
            volume_figures = [figure for figure in view["figures"] if "kWh" in figure["axes"]]
            assert view["figures"][0]["title"] == "Billed electricity and household benchmarks"
            assert "Electricity Bills: Supplier, Sharing, Total" not in {figure["title"] for figure in view["figures"]}
            assert len(volume_figures) == 1
            series = volume_figures[0]["series"]
            assert [trace["points"] for trace in series[:3]] == [[100], [20], [120]]
            assert all(trace["reference"] and trace["opacity"] == 0.25 for trace in series[3:])
            assert any(figure["title"] == "Shared Electricity Unit Price" and figure["series"]
                       for figure in view["figures"])


def test_sharing_invoice_preserves_contract_identifiers(monkeypatch):
    monkeypatch.setattr(process_sharing_invoices, "_extract_pdf_text", lambda _: (
        "WattSwap énergie partagée\nNuméro de facture DEMO-03\n"
        "Numéro de contrat:0003\nCustomer number # DEMO-07\n"
    ))
    rows = process_sharing_invoices.process_sharing_invoice_pdf_bytes(b"", "demo.pdf")
    assert json.loads(rows.iloc[0]["account_json"]) == {"contract_no": "0003", "customer_no": "DEMO-07"}


def test_consumption_cards_use_the_same_calendar_cutoff():
    meter = settings.load_settings().paths.electricity_master
    meter.write_text(
        "timestamp,consumption_kwh,power_kw,source\n"
        "2025-01-01T12:00:00+01:00,10,40,leneda_electricity\n"
        "2025-03-01T12:00:00+01:00,10,40,leneda_electricity\n"
        "2025-03-03T12:00:00+01:00,4,16,leneda_electricity\n"
        "2025-03-03T13:00:00+01:00,100,400,leneda_electricity\n"
        "2025-03-04T12:00:00+01:00,100,400,leneda_electricity\n"
        "2026-01-01T12:00:00+01:00,2,8,leneda_electricity\n"
        "2026-03-01T12:00:00+01:00,12,48,leneda_electricity\n"
        "2026-03-03T12:00:00+01:00,6,24,leneda_electricity\n"
        "2026-03-05T12:00:00+01:00,100,400,invoice\n", encoding="utf-8",
    )
    app = dashboard.create_app(key=EXAMPLE)
    status, body = request(app, "/api/view/energy")
    assert status == 200, body
    payload = json.loads(body)
    assert payload["unit"] == "kWh"
    assert payload["through"] == "2026-03-03T12:00:00"
    day, month, year = payload["periods"]
    assert [(card["total"], card["previous"]) for card in (day, month, year)] == [(6, 4), (18, 14), (20, 24)]
    assert day["change"] == 50 and year["change"] < 0
    current, prior = day["chart"]["series"][:2]
    assert (current["points"][12], prior["points"][12]) == (6, 4)
    assert prior["points"][13] is None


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
    assert json.loads(body)["metrics"]["Current odometer"] == {"value": "1,000 km", "detail": "Read 2025-01-01"}
    figures = json.loads(body)["figures"]
    assert any(figure["title"] == "Odometer timeline" and figure["series"] for figure in figures)
    history = next(figure for figure in figures if figure["title"] == "Fueling history")
    assert [(series["type"], series["unit"], series["points"]) for series in history["series"]] == [
        ("bar", "L", [20]), ("bar", "€", [30]), ("bar", "€/L", [1.5]),
    ]
    status, body = request(app, "/api/write/fueling", method="POST", headers=headers,
                           body=b'{"date":"2025-01-15","odometer_km":1300,"liters":23,"total_cost":35}')
    assert status == 200, body
    status, body = request(app, "/api/view/vehicle")
    assert status == 200, body
    metrics = json.loads(body)["metrics"]
    assert metrics["Average time between refuels"]["value"] == "14.0 days"
    assert metrics["Average refuels per month"]["value"] == "2.2"
    assert metrics["Estimated fuel consumption"] == {"value": "7.7 L/100 km", "detail": "13.0 km/L"}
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
    for path in ("/api/view/status", "/api/view/energy", "/api/view/bills", "/api/view/vehicle", "/api/export/vehicle.csv"):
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
    data_dir = tmp_path / "data"
    value = owner_access.owner_key(data_dir)
    assert len(value) == 43
    assert owner_access.owner_key(data_dir) == value
    assert data_dir.stat().st_mode & 0o777 == 0o700
    assert (data_dir / ".dashboard-owner").stat().st_mode & 0o777 == 0o600


def test_vehicle_uses_recent_fueling_to_plan_and_persists_task_completion():
    import pandas as pd
    from utils.car_data import save_c3_master

    today = pd.Timestamp.today().normalize()
    save_c3_master(pd.DataFrame([
        {"record_type": "maintenance", "record_id": "purchase", "event_date": today - pd.Timedelta(days=100),
         "SubType": "Purchase", "OdometerKM": 900, "TotalCost": 9000},
        {"record_type": "maintenance", "record_id": "parts", "event_date": today - pd.Timedelta(days=15),
         "SubType": "Wipers", "OdometerKM": 1100, "TotalCost": 30},
        {"record_type": "fueling", "record_id": "fuel-1", "event_date": today - pd.Timedelta(days=20),
         "OdometerKM": 1000, "TotalCost": 40, "Liters": 20},
        {"record_type": "fueling", "record_id": "fuel-2", "event_date": today - pd.Timedelta(days=10),
         "OdometerKM": 1200, "TotalCost": 40, "Liters": 20},
        {"record_type": "plan", "record_id": "mileage", "event_date": today - pd.Timedelta(days=100),
         "SubType": "Change oil", "TriggerType": "Odometer", "TriggerOdometerKM": 1600},
        {"record_type": "plan", "record_id": "calendar", "event_date": today - pd.Timedelta(days=1),
         "SubType": "Inspection", "TriggerType": "Time"},
        {"record_type": "plan", "record_id": "mixed", "event_date": today + pd.Timedelta(days=5),
         "SubType": "Swap tyres", "TriggerType": "TimeOrOdometer", "TriggerOdometerKM": 1600},
    ]))
    app = dashboard.create_app(key=EXAMPLE)
    _, body = request(app, "/api/view/vehicle", query="view=tasks")
    tasks = {task["record_id"]: task for task in json.loads(body)["tasks"]}
    assert tasks["mileage"]["due_date"] == (today + pd.Timedelta(days=10)).date().isoformat()
    assert tasks["mileage"]["odometer_km"] == 1600
    assert not tasks["mileage"]["overdue"]
    assert tasks["calendar"]["overdue"]
    assert tasks["mixed"]["due_date"] == (today + pd.Timedelta(days=5)).date().isoformat()
    assert tasks["mixed"]["odometer_km"] == 1500
    _, body = request(app, "/api/view/vehicle")
    overview = json.loads(body)
    assert {"Current odometer", "Distance since ownership", "Running cost per km"} <= set(overview["metrics"])
    assert overview["figures"][2]["series"][0]["points"] == [30]
    status, body = request(app, "/api/write/tasks", method="POST", headers={"x-utilities-action": "dashboard"},
                           body=b'{"record_type":"plan","record_id":"calendar","completed":true}')
    assert status == 200, body
    _, body = request(app, "/api/view/vehicle", query="view=tasks")
    assert {task["record_id"] for task in json.loads(body)["tasks"]} == {"mileage", "mixed"}
    assert load_car_data().plan.set_index("record_id").loc["calendar", "completed"]


def test_vehicle_running_cost_uses_only_costs_during_ownership():
    import pandas as pd
    from utils.car_data import save_c3_master

    save_c3_master(pd.DataFrame([
        {"record_type": "maintenance", "record_id": "purchase", "event_date": "2024-01-15",
         "SubType": "Purchase", "OdometerKM": 900, "TotalCost": 9000},
        {"record_type": "fueling", "record_id": "before-purchase", "event_date": "2024-01-14",
         "OdometerKM": 895, "TotalCost": 35},
        {"record_type": "fueling", "record_id": "after-purchase", "event_date": "2024-02-05",
         "OdometerKM": 1200, "TotalCost": 60},
        {"record_type": "maintenance", "record_id": "repair", "event_date": "2024-02-05",
         "SubType": "Wipers", "OdometerKM": 1200, "TotalCost": 30},
    ]))
    status, body = request(dashboard.create_app(key=EXAMPLE), "/api/view/vehicle")
    assert status == 200
    vehicle = json.loads(body)
    assert vehicle["metrics"]["Running cost per km"]["value"] == "€0.3000"
    assert [series["name"] for series in vehicle["figures"][1]["series"]] == ["Amount paid"]


def test_vehicle_overview_includes_ct_checklist_date_and_part_cards():
    import pandas as pd
    from utils.car_data import save_c3_master

    c3_dir = settings.load_settings().paths.c3_dir
    (c3_dir / "current_tyres.json").write_text(json.dumps({"tyres": [
        {"Position": "Front wheel, photographed side", "Brand": "Test Tyres", "Model": "T100", "Size": "195/65 R15"},
        {"Position": "Rear", "Brand": "Test Tyres", "Model": "T200"}]}))
    (c3_dir / "current_parts.json").write_text(json.dumps([
        {"name": "Bulb", "brand": "Test Lighting", "model": "L100", "icon": "light", "details": {"Power": "5 W"}},
        {"name": "Unknown bulb", "brand": "Test Lighting"},
    ]))
    save_c3_master(pd.DataFrame([
        {"record_type": "compliance", "record_id": "ct", "event_date": "2025-04-16",
         "VehicleKey": 9, "ComplianceType": "CTExpiry"},
        {"record_type": "event_type", "record_id": "ct-precheck", "EventTypeKey": 11,
         "SubType": "CT Pre-check", "EventType": "Inspection"},
        {"record_type": "plan", "record_id": "precheck", "event_date": "2025-03-31",
         "VehicleKey": 9, "EventTypeKey": 11, "Notes": "Inspect tyre wear"},
        {"record_type": "plan", "record_id": "reminder", "event_date": "2025-04-01",
         "VehicleKey": 9, "SubType": "CT Due"},
        {"record_type": "plan", "record_id": "unpaired", "event_date": "2025-03-17",
         "VehicleKey": 10, "SubType": "CT Overdue"},
    ]))
    app = dashboard.create_app(key=EXAMPLE)
    status, body = request(app, "/api/view/vehicle")
    assert status == 200, body
    view = json.loads(body)
    tasks = {task["record_id"]: task for task in view["tasks"]}
    assert set(tasks) == {"ct", "precheck", "unpaired"}
    assert tasks["ct"]["due_date"] == "2025-04-16" and tasks["ct"]["show_exact_date"]
    assert tasks["unpaired"]["due_date"] == "2025-03-17" and tasks["unpaired"]["show_exact_date"]
    assert tasks["precheck"]["ct_precheck"] and not tasks["precheck"]["show_exact_date"]
    assert "tables" not in view
    assert [(part["name"], part["icon"]) for part in view["parts"]] == [
        ("Front Wheel", "tyre"), ("Rear Wheel", "tyre"), ("Bulb", "light"),
    ]
    assert view["parts"][0]["details"] == [["Size", "195/65 R15"]]
    assert ["Power", "5 W"] in view["parts"][2]["details"]


def test_refresh_reports_completed_stages_without_calling_provider(monkeypatch):
    app = dashboard.create_app(key=EXAMPLE)
    assert request(app, "/api/refresh", headers={"authorization": ""})[0] == 401

    def import_synthetic_readings(progress):
        for current in (0, 1, 2):
            progress(current, f"Stage {current + 1}")
            status, body = request(app, "/api/refresh")
            assert status == 200
            assert json.loads(body) == {"running": True, "total": 3, "completed": current, "label": f"Stage {current + 1}"}

    monkeypatch.setattr(dashboard.callbacks, "refresh_canonical_datasets", import_synthetic_readings)
    status, body = request(app, "/api/write/refresh", method="POST", headers={"x-utilities-action": "dashboard"})
    assert status == 200, body
    status, body = request(app, "/api/refresh")
    assert status == 200
    assert json.loads(body) == {"running": False, "total": 3, "completed": 3, "label": "Readings refreshed"}
