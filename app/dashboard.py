"""Loopback web server for the private dashboard."""
from __future__ import annotations

from datetime import date
import json
from math import isfinite
from pathlib import Path
from secrets import compare_digest
from threading import Lock, RLock

import pandas as pd
from pdfminer.pdfexceptions import PDFException
from pdfplumber.utils.exceptions import PdfminerException
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.staticfiles import StaticFiles
import uvicorn

from app import budget, callbacks, income, investments, views
from app.chart_data import chart_data
from app.owner_access import HOST, ORIGIN, PORT, owner_key
from config.settings import load_settings
from utils.car_data import append_fueling_entry, append_maintenance_entry, set_todo_completion
from utils.data_loader import load_energy_data

STATIC = Path(__file__).with_name("static")
STATE_LOCK = RLock()
REFRESH_LOCK = Lock()
REFRESH_STATE = {"running": False, "completed": 0, "total": 3, "label": ""}
MAX_PDF = 20 * 1024 * 1024
MAX_BANK_PDF = 32 * 1024 * 1024


def investment_view(query):
    provider = query.get("provider")
    if provider == "overview":
        return investments.portfolio_overview(budget.investment_movements())
    if provider == "pension":
        return investments.pension_overview()
    return investments.overview(query, budget.investment_movements())


VIEWS = {"status": lambda _: views.status(), "energy": views.energy, "bills": views.bills,
         "vehicle": views.vehicle, "utilities": views.utilities, "investments": investment_view,
         "budget": budget.overview, "income": income.overview}
CSP = ("default-src 'self'; script-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; worker-src 'self' blob:; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


class ClientInput(ValueError):
    """An input error that can safely be displayed."""


def encode(document):
    if "figures" in document:
        document["figures"] = [chart_data(figure) for figure in document["figures"]]
    return JSONResponse(document)


async def home(request):
    return FileResponse(STATIC / "index.html")


def health(request):
    return PlainTextResponse("ok")


def read_view(request):
    name = request.path_params["name"]
    if name not in VIEWS:
        return JSONResponse({"error": "Unknown dashboard section."}, status_code=404)
    with STATE_LOCK:
        try:
            return encode(VIEWS[name](request.query_params))
        except (ValueError, OverflowError):
            return JSONResponse({"error": "Check the selected display options."}, status_code=400)


def csv_download(request):
    kind = request.path_params["kind"]
    with STATE_LOCK:
        if kind in {"electricity", "gas"}:
            data = load_energy_data(kind).to_csv(index=False)
            return Response(data, media_type="text/csv", headers={
                "Content-Disposition": f'attachment; filename="{kind}-readings.csv"'})
        if kind in {"vehicle", "electricity-invoices", "sharing-invoices", "gas-invoices", "gas-tariffs"}:
            paths = load_settings().paths
            source = {"vehicle": paths.c3_master, "electricity-invoices": paths.electricity_bills_master,
                      "sharing-invoices": paths.electricity_sharing_bills_master, "gas-invoices": paths.gas_bills_master,
                      "gas-tariffs": paths.gas_advances_master}[kind]
            if source.is_file():
                return FileResponse(source, media_type="text/csv", filename=f"{kind}.csv")
            return PlainTextResponse("No records to export.", status_code=404)
        return PlainTextResponse("Unknown export.", status_code=404)


async def bounded_body(request, limit):
    length = request.headers.get("content-length", "")
    if length and (not length.isdecimal() or len(length) > 10 or int(length) > limit):
        raise ClientInput("The upload is too large.")
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise ClientInput("The upload is too large.")
    return bytes(data)


async def refresh_status(request):
    with REFRESH_LOCK:
        return JSONResponse(dict(REFRESH_STATE))


def refresh():
    def progress(completed, label):
        with REFRESH_LOCK:
            REFRESH_STATE.update(completed=completed, label=label)

    with REFRESH_LOCK:
        if REFRESH_STATE["running"]:
            raise ClientInput("Readings are already refreshing.")
        REFRESH_STATE.update(running=True, completed=0, label="Preparing to refresh")
    try:
        with STATE_LOCK:
            callbacks.refresh_canonical_datasets(progress)
            status = views.status()
        progress(REFRESH_STATE["total"], "Readings refreshed")
        return status
    except Exception:
        with REFRESH_LOCK:
            REFRESH_STATE["label"] = "Refresh failed"
        raise
    finally:
        with REFRESH_LOCK:
            REFRESH_STATE["running"] = False


def import_invoice(kind, filename, content):
    with STATE_LOCK:
        if kind == "electricity":
            return len(callbacks.append_uploaded_invoice(filename, content))
        if kind == "sharing":
            return len(callbacks.append_uploaded_sharing_invoice(filename, content))
        gas_types = {"gas": "auto", "gas-settlement": "annual_settlement", "gas-advance": "monthly_advance"}
        if kind in gas_types:
            bills, advances = callbacks.append_uploaded_gas_decompte(filename, content, gas_types[kind])
            return len(bills) + len(advances)
        raise ClientInput("Choose an invoice type.")


def text_field(payload, field, limit=1000):
    value = payload.get(field, "")
    if not isinstance(value, str) or len(value) > limit:
        raise ClientInput(f"Check {field.replace('_', ' ')}.")
    return value.strip()


def number(payload, field, *, optional=False):
    value = payload.get(field)
    if optional and value in (None, ""):
        return None
    try:
        if isinstance(value, bool):
            raise TypeError
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ClientInput(f"Enter a valid {field.replace('_', ' ')}.") from None
    if not isfinite(value) or value < 0:
        raise ClientInput(f"Enter a non-negative {field.replace('_', ' ')}.")
    return value


def vehicle_write(kind, payload):
    with STATE_LOCK:
        if kind == "tasks":
            record = text_field(payload, "record_type", 40)
            completed = payload.get("completed")
            if record not in {"compliance", "plan"} or not isinstance(completed, bool):
                raise ClientInput("Choose an existing vehicle task.")
            set_todo_completion(record_type=record, record_id=text_field(payload, "record_id", 120),
                                completed=completed, completed_source="Manual")
            return
        try:
            when = pd.Timestamp(date.fromisoformat(text_field(payload, "date", 10)))
        except ValueError:
            raise ClientInput("Enter a valid date.") from None
        odometer = number(payload, "odometer_km")
        notes = text_field(payload, "notes")
        if kind == "fueling":
            append_fueling_entry(event_date=when, odometer_km=odometer, notes=notes,
                                 liters=number(payload, "liters"), total_cost=number(payload, "total_cost"),
                                 station_brand=text_field(payload, "station_brand", 120))
        elif kind == "maintenance":
            append_maintenance_entry(event_date=when, odometer_km=odometer, notes=notes,
                                     subtype=text_field(payload, "subtype", 120), vendor_name=text_field(payload, "vendor_name", 120),
                                     document_ref=text_field(payload, "document_ref", 160),
                                     labor_cost=number(payload, "labor_cost", optional=True),
                                     parts_cost=number(payload, "parts_cost", optional=True),
                                     total_cost=number(payload, "total_cost", optional=True))
        else:
            raise ClientInput("Choose a vehicle entry type.")


async def write_view(request: Request):
    # A cross-origin browser cannot send this header without a CORS grant.
    if request.headers.get("x-utilities-action") != "dashboard":
        return JSONResponse({"error": "Open the dashboard to submit this action."}, status_code=403)
    action = request.path_params["action"]
    try:
        if action == "refresh":
            return JSONResponse(await run_in_threadpool(refresh))
        importers = {"investment-pdf": investments.import_pdf, "investment-nav": investments.import_nav,
                     "pension-pdf": investments.import_pension_pdf,
                     "budget-pdf": budget.import_pdf, "budget-csv": budget.import_csv}
        if action in importers:
            pdf = action.endswith("-pdf")
            limit = MAX_BANK_PDF if action == "budget-pdf" else MAX_PDF if pdf else 2 * 1024 * 1024
            content = await bounded_body(request, limit)
            if pdf and not content.startswith(b"%PDF-"):
                raise ClientInput("Choose a PDF statement or form.")
            try:
                message = await run_in_threadpool(importers[action], content)
            except ValueError as exc:
                raise ClientInput(str(exc)) from None
            return JSONResponse({"message": message})
        if action in {"electricity", "sharing", "gas", "gas-settlement", "gas-advance"}:
            content = await bounded_body(request, MAX_PDF)
            if not content.startswith(b"%PDF-"):
                raise ClientInput("Choose a PDF invoice.")
            filename = Path(request.headers.get("x-utilities-filename", "invoice.pdf")).name
            count = await run_in_threadpool(import_invoice, action, filename[:180], content)
            if not count:
                raise ClientInput("No supported invoice rows were found in this PDF.")
            return JSONResponse({"message": f"Imported {count} invoice rows."})
        if action not in {"tasks", "fueling", "maintenance"}:
            return JSONResponse({"error": "Unknown dashboard action."}, status_code=404)
        payload = json.loads(await bounded_body(request, 16_384))
        if not isinstance(payload, dict):
            raise ClientInput("Submit a form from the dashboard.")
        await run_in_threadpool(vehicle_write, action, payload)
        return JSONResponse({"message": "Saved."})
    except ClientInput as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except (ValueError, KeyError, PDFException, PdfminerException):
        return JSONResponse({"error": "The record could not be processed. Check the input or the local log."}, status_code=422)


def create_app(*, key: str):
    application = Starlette(routes=[
        Route("/", home), Route("/health", health),
        Route("/api/refresh", refresh_status), Route("/api/view/{name}", read_view), Route("/api/export/{kind}.csv", csv_download),
        Route("/api/write/{action}", write_view, methods=["POST"]),
    ])
    application.mount("/static", StaticFiles(directory=STATIC), name="static")
    authorization = f"Bearer {key}".encode()

    async def protect(request, call_next):
        if request.headers.get("host") != f"{HOST}:{PORT}":
            response = PlainTextResponse("Open the dashboard at its local address.", status_code=400)
        elif request.url.path.startswith("/api/") and request.headers.get("origin") not in {None, ORIGIN}:
            response = JSONResponse({"error": "Open the dashboard on this computer to access records."}, status_code=403)
        elif request.url.path.startswith("/api/") and not compare_digest(
            request.headers.get("authorization", "").encode(), authorization
        ):
            response = JSONResponse({"error": "Authorize this browser to access your records."}, status_code=401)
        else:
            response = await call_next(request)
        response.headers.update({
            "Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
        })
        return response

    application.add_middleware(BaseHTTPMiddleware, dispatch=protect)
    return application


def main():
    key = owner_key(load_settings().paths.data_dir)
    uvicorn.run(create_app(key=key), host=HOST, port=PORT,
                proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
