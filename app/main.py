"""FastAPI application for XportPRO — PS 01 MSME Logistics Collaboration Platform."""
from __future__ import annotations

import asyncio
import csv
import html
import io
import json
import logging
import os
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from opentelemetry.trace import get_current_span
from pydantic import BaseModel, Field

from app import assistant, db, rules
from app.matcher import match_providers_for_request
from app.otel_setup import TELEMETRY_EXPORT_CONFIGURED, instrument_fastapi, telemetry, tracer

STATIC = ROOT / "static"
ASSETS = STATIC / "assets"
logger = logging.getLogger("xportpro.logistics")


class ShipmentCreateRequest(BaseModel):
    exporter_name: str = Field(min_length=1, max_length=120)
    origin_port: str = Field(min_length=1, max_length=100)
    destination_port: str = Field(min_length=1, max_length=100)
    cargo_type: str = Field(min_length=1, max_length=100)
    container_count: str = Field(default="1 x 40ft FCL", max_length=80)
    etd_cutoff: str = Field(default="2026-12-20 18:00 IST", max_length=60)
    vgm_cutoff: str = Field(default="2026-12-18 16:00 IST", max_length=60)
    si_cutoff: str = Field(default="2026-12-18 12:00 IST", max_length=60)


class ServiceRequestCreate(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=60)
    origin_port: str = Field(min_length=1, max_length=100)
    destination_port: str = Field(min_length=1, max_length=100)
    cargo_type: str = Field(min_length=1, max_length=100)
    notes: str = Field(default="", max_length=1000)


class QuoteCreateRequest(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    service_request_id: str | None = None
    provider_id: str = Field(min_length=1, max_length=80)
    price: float = Field(gt=0)
    currency: str = Field(default="USD", min_length=3, max_length=8)
    transit_days: int = Field(ge=1, le=120)
    validity_days: int = Field(default=7, ge=1, le=90)
    expires_at: str | None = Field(default=None, max_length=60)
    notes: str = Field(default="", max_length=500)


class RateChangeRequest(BaseModel):
    new_price: float = Field(gt=0)
    notes: str = Field(default="", max_length=500)


class DisruptionPlaybookRequest(BaseModel):
    alert_type: str = Field(
        pattern="^(vessel_delay|port_congestion|customs_hold|route_disruption|container_shortage)$"
    )
    delay_hours: int = Field(default=24, ge=0, le=720)
    message: str = Field(default="", max_length=1000)


class ConfirmCutoffsRequest(BaseModel):
    si_cutoff: str = Field(min_length=1, max_length=80)
    vgm_cutoff: str = Field(min_length=1, max_length=80)
    gate_in_cutoff: str = Field(min_length=1, max_length=80)


class DetentionSettingsRequest(BaseModel):
    origin_free_days: int | None = Field(default=None, ge=0, le=60)
    destination_free_days: int | None = Field(default=None, ge=0, le=60)
    origin_daily_charge_estimate: float | None = Field(default=None, ge=0)
    destination_daily_charge_estimate: float | None = Field(default=None, ge=0)
    dd_currency: str | None = Field(default=None, min_length=3, max_length=8)


class MatchRequest(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    service_request_id: str | None = None
    category: str = Field(default="freight_forwarder", max_length=60)
    origin_port: str | None = None
    destination_port: str | None = None
    cargo_type: str | None = None
    notes: str = Field(default="", max_length=1000)


class TaskCreateRequest(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    provider_id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    owner_role: str = Field(default="partner", max_length=40)
    due_at: str = Field(default="2026-12-18 18:00 IST", max_length=60)


class TaskUpdateRequest(BaseModel):
    status: str = Field(pattern="^(assigned|acknowledged|in_progress|completed)$")


class MilestoneCreateRequest(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    provider_id: str | None = None
    status: str = Field(min_length=1, max_length=60)
    location: str = Field(min_length=1, max_length=120)
    note: str = Field(min_length=1, max_length=500)
    source: str = Field(default="portal", max_length=40)


class MessageCreateRequest(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    sender_role: str = Field(pattern="^(exporter|partner|system)$")
    sender_name: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1, max_length=2000)
    is_query: bool = False


class NotificationCreateRequest(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    trigger_type: str = Field(
        pattern="^(cutoff_approaching|cutoff_missed|customs_hold|vessel_delay|port_congestion|route_disruption|container_shortage|rate_change|missing_doc|unacknowledged_task|detention_alert)$"
    )
    severity: str = Field(default="warning", pattern="^(info|warning|critical)$")
    title: str = Field(min_length=1, max_length=160)
    message: str = Field(min_length=1, max_length=1000)


class ProviderPushRequest(BaseModel):
    provider_id: str = Field(min_length=1, max_length=80)
    shipment_id: str = Field(min_length=1, max_length=80)
    status: str = Field(min_length=1, max_length=60)
    location: str = Field(default="Port Terminal", max_length=120)
    note: str = Field(min_length=1, max_length=500)


class DocumentAccessRequest(BaseModel):
    access_level: str = Field(pattern="^(exporter_only|shared_with_assigned_partners|public_to_shipment)$")


class SimulateTimeRequest(BaseModel):
    hours: int = Field(default=6, ge=1, le=240)


class AssistantChatRequest(BaseModel):
    shipment_id: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=1000)


class ShipmentActionRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=128)


app = FastAPI(title="XportPRO | MSME Logistics Collaboration", version="3.1.0")
instrument_fastapi(app)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.mount("/assets", StaticFiles(directory=ASSETS), name="assets")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _get_actor(request: Request) -> tuple[str, str | None]:
    raw_role = (
        request.headers.get("X-Actor-Role")
        or request.query_params.get("role")
        or "exporter"
    ).strip().lower()
    role = "partner" if raw_role in {"partner", "stakeholder"} else "exporter"
    provider_id = (
        request.headers.get("X-Provider-Id")
        or request.query_params.get("provider_id")
        or None
    )
    return role, (provider_id.strip() if provider_id else None)


def _require_exporter(role: str) -> None:
    if role != "exporter":
        raise HTTPException(status_code=403, detail="Exporter role required for this action.")


def _require_assigned_partner(role: str, provider_id: str | None, shipment_id: str) -> str | None:
    if role == "partner":
        if not provider_id or not db.is_partner_assigned(shipment_id, provider_id):
            raise HTTPException(status_code=403, detail="Stakeholder is not assigned to this shipment.")
        return provider_id
    return provider_id


def _current_trace_id() -> str | None:
    span_context = get_current_span().get_span_context()
    return f"{span_context.trace_id:032x}" if span_context.is_valid else None


def _require_shipment(shipment_id: str) -> dict[str, Any]:
    shipment = db.get_shipment(shipment_id)
    if not shipment:
        raise HTTPException(status_code=404, detail="Shipment was not found.")
    return shipment


def _parse_xlsx_rows(raw_bytes: bytes) -> list[dict[str, str]]:
    """Lightweight stdlib parser for simple tabular .xlsx spreadsheets."""
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("s:si", ns):
                parts = [t.text or "" for t in si.findall(".//s:t", ns)]
                shared_strings.append("".join(parts))

        sheet_name = next((n for n in sorted(zf.namelist()) if n.startswith("xl/worksheets/sheet")), None)
        if not sheet_name:
            return []
        sheet_root = ET.fromstring(zf.read(sheet_name))
        rows: list[list[str]] = []
        for row_el in sheet_root.findall(".//s:sheetData/s:row", ns):
            cells: dict[int, str] = {}
            for cell in row_el.findall("s:c", ns):
                ref = cell.attrib.get("r", "A1")
                col_letters = "".join(ch for ch in ref if ch.isalpha())
                col_idx = 0
                for ch in col_letters:
                    col_idx = col_idx * 26 + (ord(ch.upper()) - ord("A") + 1)
                col_idx = max(0, col_idx - 1)
                c_type = cell.attrib.get("t", "")
                val_el = cell.find("s:v", ns)
                inline_el = cell.find("s:is/s:t", ns)
                text_val = ""
                if inline_el is not None and inline_el.text:
                    text_val = inline_el.text
                elif val_el is not None and val_el.text is not None:
                    if c_type == "s":
                        idx = int(val_el.text)
                        text_val = shared_strings[idx] if idx < len(shared_strings) else ""
                    else:
                        text_val = val_el.text
                cells[col_idx] = text_val.strip()
            if cells:
                width = max(cells) + 1
                rows.append([cells.get(i, "") for i in range(width)])
        if len(rows) < 2:
            return []
        headers = [h.strip().lower().replace(" ", "_") for h in rows[0]]
        return [
            {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers)) if headers[i]}
            for r in rows[1:]
            if any(cell.strip() for cell in r)
        ]


@app.get("/")
async def home():
    """Serve the XportPRO workspace from the FastAPI origin."""
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
async def api_health():
    """Verify live Supabase reachability or report local_fallback cleanly."""
    db_mode = await asyncio.to_thread(db.check_db_connection)
    return {"status": "ok", "db": db_mode}


@app.get("/healthz")
async def healthz():
    """Report service status, Supabase availability, and OpenTelemetry configuration."""
    db_mode = await asyncio.to_thread(db.check_db_connection)
    return {
        "status": "ok",
        "service": "xportpro",
        "db": db_mode,
        "supabase_client_initialized": db_mode == "supabase",
        "telemetry_export_configured": TELEMETRY_EXPORT_CONFIGURED,
        "grafana_dashboard_url": os.getenv("GRAFANA_DASHBOARD_URL", "").strip() or None,
        "llm_mode": "groq" if os.getenv("GROQ_API_KEY", "").strip() else "rule-based-fallback",
    }


# --- 1. Service Provider Discovery ---

@app.get("/api/providers")
async def get_providers(
    category: str | None = None,
    city: str | None = None,
    lane: str | None = None,
    cargo: str | None = None,
    q: str | None = None,
):
    providers = db.list_providers(category=category, city=city, lane=lane, cargo=cargo, query=q)
    return {"providers": providers, "count": len(providers)}


# --- 2. Shipments, Service Requests (RFQs) & Quotes ---

@app.get("/api/shipments")
async def get_shipments(request: Request):
    role, provider_id = _get_actor(request)
    if role == "partner":
        return {"shipments": db.list_shipments_for_partner(provider_id or "")}
    return {"shipments": db.list_shipments()}


@app.get("/api/shipments/{shipment_id}")
async def get_shipment_workspace(shipment_id: str, request: Request):
    shipment = _require_shipment(shipment_id)
    sid = shipment["id"]
    db.reconcile_shipment_alerts(sid)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, sid)
        tasks = db.list_tasks(sid, provider_id=provider_id)
        docs = [d for d in db.list_documents(sid) if d.get("access_level") != "exporter_only"]
        quotes = [q for q in db.list_quotes(sid) if q.get("provider_id") == provider_id]
        matches: list[dict[str, Any]] = []
        audit_logs = db.list_audit_logs(sid, actor_id=provider_id)
    else:
        tasks = db.list_tasks(sid)
        docs = db.list_documents(sid)
        quotes = db.list_quotes(sid)
        matches = db.list_matches(sid)
        audit_logs = db.list_audit_logs(sid)
    return {
        "shipment": shipment,
        "service_requests": db.list_service_requests(sid),
        "quotes": quotes,
        "quote_history": ([] if role == "partner" else db.list_quote_history(sid)),
        "matches": matches,
        "tasks": tasks,
        "documents": docs,
        "milestones": db.list_milestones(sid),
        "messages": db.list_messages(sid),
        "notifications": db.list_notifications(sid),
        "audit_logs": audit_logs,
        "disruptions": db.list_disruptions(sid),
        "reverse_plan": db.get_reverse_plan(sid),
        "detention_demurrage": db.compute_detention_demurrage(sid),
        "milestone_sequence": db.get_milestone_sequence(),
    }


@app.post("/api/shipments")
async def post_shipment(payload: ShipmentCreateRequest, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = db.create_shipment(payload.model_dump())
    return {"shipment": shipment}


@app.get("/api/service-requests")
async def get_service_requests(shipment_id: str | None = None):
    return {"service_requests": db.list_service_requests(shipment_id)}


@app.post("/api/service-requests")
async def post_service_request(payload: ServiceRequestCreate, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(payload.shipment_id)
    req_data = payload.model_dump()
    req_data["shipment_id"] = shipment["id"]
    rfq = db.create_service_request(req_data)
    return {"service_request": rfq}


@app.get("/api/quotes")
async def get_quotes(
    request: Request,
    shipment_id: str | None = None,
    service_request_id: str | None = None,
    provider_id: str | None = None,
):
    role, actor_provider_id = _get_actor(request)
    if role == "partner":
        if provider_id and provider_id != actor_provider_id:
            raise HTTPException(status_code=403, detail="Partners cannot view other providers' quotes.")
        if not provider_id:
            raise HTTPException(status_code=403, detail="Only the exporter can view all quotes.")
        quotes = db.list_quotes(shipment_id=shipment_id, service_request_id=service_request_id)
        return {"quotes": [q for q in quotes if q.get("provider_id") == actor_provider_id]}
    quotes = db.list_quotes(shipment_id=shipment_id, service_request_id=service_request_id)
    if provider_id:
        quotes = [q for q in quotes if q.get("provider_id") == provider_id]
    return {"quotes": quotes}


@app.post("/api/quotes")
async def post_quote(payload: QuoteCreateRequest, request: Request):
    role, actor_provider_id = _get_actor(request)
    shipment = _require_shipment(payload.shipment_id)
    if role == "partner":
        _require_assigned_partner(role, actor_provider_id, shipment["id"])
        if payload.provider_id != actor_provider_id:
            raise HTTPException(status_code=403, detail="Partners can only submit quotes for their own account.")
    if not db.get_provider(payload.provider_id):
        raise HTTPException(status_code=404, detail="Provider was not found.")
    q_data = payload.model_dump()
    q_data["shipment_id"] = shipment["id"]
    quote = db.create_quote(q_data)
    return {"quote": quote}


@app.post("/api/quotes/{quote_id}/select")
async def post_select_quote(quote_id: str, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    started = time.perf_counter()
    with tracer.start_as_current_span("span.quote_select") as span:
        try:
            result = db.select_quote(quote_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not result:
            raise HTTPException(status_code=404, detail="Quote was not found.")
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("quote.id", quote_id)
        span.set_attribute("provider.id", result["quote"]["provider_id"])
        telemetry["latency"].record(latency, {"stage": "span.quote_select"})
        return {**result, "trace_id": _current_trace_id()}


@app.post("/api/quotes/{quote_id}/rate-change")
async def post_quote_rate_change(quote_id: str, payload: RateChangeRequest, request: Request):
    role, actor_provider_id = _get_actor(request)
    existing = next((q for q in db.STORE["quotes"] if q["id"] == quote_id), None)
    if not existing:
        raise HTTPException(status_code=404, detail="Quote was not found.")
    actor_name = "Exporter"
    if role == "partner":
        _require_assigned_partner(role, actor_provider_id, existing["shipment_id"])
        if existing["provider_id"] != actor_provider_id:
            raise HTTPException(status_code=403, detail="Partners can only update rates on their own quotes.")
        prov = db.get_provider(actor_provider_id)
        actor_name = prov["name"] if prov else actor_provider_id

    result = db.apply_quote_rate_change(
        quote_id=quote_id,
        new_price=payload.new_price,
        actor_role=role,
        actor_id=actor_provider_id,
        actor_name=actor_name,
        notes=payload.notes,
    )
    return {**result, "trace_id": _current_trace_id()}


# --- 3. Smart Partner Matching (Groq AI + Rule-Based Fallback + Chaos Toggle) ---

@app.post("/api/match")
async def smart_match(payload: MatchRequest, request: Request, chaos: bool = Query(default=False)):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(payload.shipment_id)
    origin_port = payload.origin_port or shipment["origin_port"]
    destination_port = payload.destination_port or shipment["destination_port"]
    cargo_type = payload.cargo_type or shipment["cargo_type"]
    providers = db.list_providers()
    result = await match_providers_for_request(
        providers=providers,
        category=payload.category,
        origin_port=origin_port,
        destination_port=destination_port,
        cargo_type=cargo_type,
        notes=payload.notes,
        chaos=chaos,
    )
    saved = db.save_matches(
        shipment["id"],
        payload.service_request_id,
        result["matches"],
        result["model"],
    )
    db.save_chat_log(
        shipment["id"],
        f"match:{payload.category}:{origin_port}->{destination_port}",
        f"ranked {len(result['matches'])} providers ({result['model']})",
        result["cost_usd"],
    )
    return {
        "shipment_id": shipment["id"],
        "matches": result["matches"],
        "saved_count": len(saved),
        "model": result["model"],
        "fallback": result["fallback"],
        "latency_ms": result["latency_ms"],
        "tokens": result["tokens"],
        "cost_usd": result["cost_usd"],
        "trace_id": _current_trace_id(),
    }


# --- 4. Collaborative Task Board ---

@app.get("/api/tasks")
async def get_tasks(request: Request, shipment_id: str | None = None, provider_id: str | None = None):
    role, actor_provider_id = _get_actor(request)
    if role == "partner":
        return {"tasks": db.list_tasks(shipment_id=shipment_id, provider_id=actor_provider_id or "__none__")}
    return {"tasks": db.list_tasks(shipment_id=shipment_id, provider_id=provider_id)}


@app.post("/api/tasks")
async def post_task(payload: TaskCreateRequest, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(payload.shipment_id)
    if not db.get_provider(payload.provider_id):
        raise HTTPException(status_code=404, detail="Provider was not found.")
    data = payload.model_dump()
    data["shipment_id"] = shipment["id"]
    task = db.create_task(data)
    return {"task": task}


@app.patch("/api/tasks/{task_id}")
async def patch_task(task_id: str, payload: TaskUpdateRequest, request: Request):
    role, actor_provider_id = _get_actor(request)
    if role != "partner":
        raise HTTPException(status_code=403, detail="Only the assigned logistics partner can update task status.")
    existing = next((t for t in db.STORE["tasks"] if t["id"] == task_id), None)
    if not existing:
        raise HTTPException(status_code=404, detail="Task was not found.")
    if not actor_provider_id or existing["provider_id"] != actor_provider_id:
        raise HTTPException(status_code=403, detail="Partners can only update their own assigned tasks.")
    updated = db.update_task(task_id, payload.status)
    return {"task": updated}


# --- 5. Document Connectivity (Versioned + Access Control + Audit Trail) ---

@app.get("/api/documents")
async def get_documents(request: Request, shipment_id: str | None = None):
    role, actor_provider_id = _get_actor(request)
    docs = db.list_documents(shipment_id)
    if role == "partner":
        if shipment_id:
            _require_assigned_partner(role, actor_provider_id, shipment_id)
        docs = [
            d for d in docs
            if d.get("access_level") != "exporter_only"
            and db.is_partner_assigned(d["shipment_id"], actor_provider_id)
        ]
    return {"documents": docs}


@app.post("/api/documents")
async def post_document(
    request: Request,
    shipment_id: str | None = Form(default=None),
    doc_type: str | None = Form(default=None),
    filename: str | None = Form(default=None),
    uploaded_by_role: str = Form(default="exporter"),
    uploaded_by_name: str | None = Form(default=None),
    access_level: str = Form(default="shared_with_assigned_partners"),
    content_summary: str = Form(default=""),
    file: UploadFile | None = File(default=None),
):
    role, actor_provider_id = _get_actor(request)
    content_type = (request.headers.get("content-type") or "").lower()
    doc_metadata: dict[str, Any] = {}
    if "application/json" in content_type:
        body = await request.json()
        shipment_id = body.get("shipment_id")
        doc_type = body.get("doc_type")
        filename = body.get("filename")
        uploaded_by_role = body.get("uploaded_by_role") or role
        uploaded_by_name = body.get("uploaded_by_name")
        access_level = body.get("access_level") or "shared_with_assigned_partners"
        content_summary = body.get("content_summary") or ""
        if isinstance(body.get("metadata"), dict):
            doc_metadata = body.get("metadata")
    elif file is not None and not filename:
        filename = file.filename

    if not shipment_id or not doc_type or not filename:
        raise HTTPException(status_code=422, detail="shipment_id, doc_type, and filename are required.")
    valid_types = {"invoice", "packing_list", "shipping_instructions", "shipping_bill", "transport_doc"}
    if doc_type not in valid_types:
        raise HTTPException(status_code=422, detail=f"doc_type must be one of {sorted(valid_types)}.")

    shipment = _require_shipment(shipment_id)
    if role == "partner":
        _require_assigned_partner(role, actor_provider_id, shipment["id"])
        if access_level == "exporter_only":
            raise HTTPException(status_code=403, detail="Only exporters can restrict document access to exporter_only.")
        uploaded_by_role = "partner"
        prov = db.get_provider(actor_provider_id or "")
        if not uploaded_by_name and prov:
            uploaded_by_name = prov["name"]

    with tracer.start_as_current_span("span.document_share") as span:
        started = time.perf_counter()
        if file is not None:
            raw = await file.read()
            if not content_summary:
                content_summary = f"Uploaded file ({len(raw)} bytes)"
        doc = db.add_document_version(
            {
                "shipment_id": shipment["id"],
                "doc_type": doc_type,
                "filename": filename,
                "uploaded_by_role": uploaded_by_role,
                "uploaded_by_id": actor_provider_id,
                "uploaded_by_name": uploaded_by_name,
                "access_level": access_level,
                "content_summary": content_summary,
                "metadata": doc_metadata,
            }
        )
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("document.type", doc_type)
        span.set_attribute("document.version", doc["version"])
        telemetry["latency"].record(latency, {"stage": "span.document_share"})
        return {"document": doc, "trace_id": _current_trace_id()}


@app.patch("/api/documents/{doc_id}/access")
async def patch_document_access(doc_id: str, payload: DocumentAccessRequest, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    updated = db.update_document_access(doc_id, payload.access_level)
    if not updated:
        raise HTTPException(status_code=404, detail="Document was not found.")
    return {"document": updated}


# --- 6. Status & 8-Step Milestone Updates + Live Map Reuse ---

@app.get("/api/tracking")
async def tracking(destination: str = Query(min_length=1), shipment_id: str | None = None):
    """Return port coordinates, 8-step milestone progress, and milestone markers for the live route map."""
    started = time.perf_counter()
    with tracer.start_as_current_span("span.tracking_map") as span:
        shipment = db.get_shipment(shipment_id) if shipment_id else None
        if shipment_id and not shipment:
            raise HTTPException(status_code=404, detail="Shipment was not found.")
        origin_name = shipment["origin_port"] if shipment else "Nhava Sheva"
        dest_name = shipment["destination_port"] if shipment else destination
        origin_coords = db.resolve_port_coords(origin_name, [18.9499, 72.9506])
        destination_coords = db.resolve_port_coords(dest_name, [])
        if not destination_coords:
            raise HTTPException(status_code=404, detail="No route coordinates are configured for that destination.")
        status = db.normalize_milestone_status(shipment["status"] if shipment else "Pickup")
        milestones = db.list_milestones(shipment["id"]) if shipment else []
        span.set_attribute("tracking.origin", origin_name)
        span.set_attribute("tracking.destination", dest_name)
        span.set_attribute("tracking.status", status)
        telemetry["latency"].record((time.perf_counter() - started) * 1000, {"stage": "span.tracking_map"})
        return {
            "origin": origin_coords,
            "destination": destination_coords,
            "origin_name": origin_name,
            "destination_name": dest_name,
            "status": status,
            "progress_ratio": db.milestone_progress_ratio(status),
            "milestone_sequence": db.MILESTONE_SEQUENCE,
            "milestones": milestones,
            "shipment_id": shipment["id"] if shipment else shipment_id,
            "position_is_simulated": True,
        }


def _record_milestone_with_span(
    shipment_id: str,
    provider_id: str | None,
    status: str,
    location: str,
    note: str,
    source: str,
) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    with tracer.start_as_current_span("span.milestone_update") as span:
        milestone = db.add_milestone(shipment_id, provider_id, status, location, note, source)
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment_id)
        span.set_attribute("milestone.status", milestone["status"])
        span.set_attribute("milestone.source", source)
        telemetry["latency"].record(latency, {"stage": "span.milestone_update"})
        return milestone, latency


@app.post("/driver/accept")
async def driver_accept(payload: ShipmentActionRequest):
    shipment = _require_shipment(payload.order_id)
    milestone, _ = _record_milestone_with_span(
        shipment["id"], None, "Sailed", shipment["origin_port"], "Vessel departed / shipment sailed.", "portal"
    )
    return {"order_id": shipment["id"], "status": milestone["status"], "milestone": milestone}


@app.post("/recipient/confirm")
async def recipient_confirm(payload: ShipmentActionRequest):
    shipment = _require_shipment(payload.order_id)
    milestone, _ = _record_milestone_with_span(
        shipment["id"], None, "Arrived", shipment["destination_port"], "Cargo arrived at destination port.", "portal"
    )
    return {"order_id": shipment["id"], "status": milestone["status"], "milestone": milestone}


@app.get("/api/milestones")
async def get_milestones(shipment_id: str | None = None):
    return {"milestones": db.list_milestones(shipment_id), "sequence": db.MILESTONE_SEQUENCE}


@app.post("/api/milestones")
async def post_milestone(payload: MilestoneCreateRequest, request: Request):
    role, actor_provider_id = _get_actor(request)
    if role != "partner":
        raise HTTPException(status_code=403, detail="Only assigned logistics partners can update milestones.")
    shipment = _require_shipment(payload.shipment_id)
    pid = _require_assigned_partner(role, actor_provider_id or payload.provider_id, shipment["id"])
    milestone, latency = _record_milestone_with_span(
        shipment["id"],
        pid,
        payload.status,
        payload.location,
        payload.note,
        payload.source,
    )
    return {"milestone": milestone, "latency_ms": latency, "trace_id": _current_trace_id()}


# --- 7. Communication & Exception Notifications ---

@app.get("/api/messages")
async def get_messages(request: Request, shipment_id: str | None = None):
    role, actor_provider_id = _get_actor(request)
    if role == "partner" and shipment_id:
        _require_assigned_partner(role, actor_provider_id, shipment_id)
    return {"messages": db.list_messages(shipment_id)}


@app.post("/api/messages")
async def post_message(payload: MessageCreateRequest, request: Request):
    role, actor_provider_id = _get_actor(request)
    shipment = _require_shipment(payload.shipment_id)
    if role == "partner":
        _require_assigned_partner(role, actor_provider_id, shipment["id"])
    elif payload.is_query:
        raise HTTPException(status_code=403, detail="Only logistics partners raise formal queries.")
    msg = db.add_message(
        shipment["id"],
        role if role == "partner" else payload.sender_role,
        payload.sender_name,
        payload.body,
        payload.is_query,
        sender_id=actor_provider_id if role == "partner" else None,
    )
    db.save_chat_log(shipment["id"], payload.sender_name, payload.body, 0.0)
    return {"message": msg}


@app.get("/api/audit-logs")
async def get_audit_logs(request: Request, shipment_id: str | None = None):
    role, actor_provider_id = _get_actor(request)
    return {
        "audit_logs": db.list_audit_logs(
            shipment_id=shipment_id,
            actor_id=(actor_provider_id if role == "partner" else None),
        )
    }


@app.get("/api/notifications")
async def get_notifications(request: Request, shipment_id: str | None = None):
    role, actor_provider_id = _get_actor(request)
    if shipment_id:
        db.reconcile_shipment_alerts(shipment_id)
    else:
        for s in db.STORE["shipments"]:
            db.reconcile_shipment_alerts(s["id"])
    notifs = db.list_notifications(shipment_id)
    if role == "partner":
        notifs = [n for n in notifs if db.is_partner_assigned(n["shipment_id"], actor_provider_id)]
    return {"notifications": notifs}


@app.post("/api/notifications")
async def post_notification(payload: NotificationCreateRequest, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(payload.shipment_id)
    started = time.perf_counter()
    with tracer.start_as_current_span("span.notification_trigger") as span:
        notif = db.create_notification(
            shipment["id"],
            payload.trigger_type,
            payload.severity,
            payload.title,
            payload.message,
        )
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("notification.trigger_type", payload.trigger_type)
        span.set_attribute("notification.severity", payload.severity)
        telemetry["latency"].record(latency, {"stage": "span.notification_trigger"})
        return {"notification": notif, "latency_ms": latency, "trace_id": _current_trace_id()}


@app.patch("/api/notifications/{notification_id}/ack")
async def ack_notification(notification_id: str, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    updated = db.acknowledge_notification(notification_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Notification was not found.")
    return {"notification": updated}


@app.post("/api/shipments/{shipment_id}/check-exceptions")
async def check_shipment_exceptions(shipment_id: str, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    started = time.perf_counter()
    with tracer.start_as_current_span("span.notification_trigger") as span:
        created = db.evaluate_shipment_exceptions(shipment["id"])
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("notification.auto_created", len(created))
        telemetry["latency"].record(latency, {"stage": "span.notification_trigger"})
        return {"created": created, "notifications": db.list_notifications(shipment["id"]), "trace_id": _current_trace_id()}


# --- Task 2, 4, 5, 6: Health Engine, Auto-Escalation, Impact & Buyer Tracking ---

@app.get("/api/shipments/{shipment_id}/risk")
async def get_shipment_risk(shipment_id: str, request: Request):
    shipment = _require_shipment(shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])
    started = time.perf_counter()
    with tracer.start_as_current_span("span.shipment_risk") as span:
        ctx = assistant.get_shipment_context(shipment["id"])
        risk = assistant.compute_risk(ctx)
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("risk.status", risk["status"])
        span.set_attribute("risk.score", risk["score"])
        telemetry["latency"].record(latency, {"stage": "span.shipment_risk"})
        return {**risk, "trace_id": _current_trace_id()}


@app.post("/api/assistant/chat")
async def post_assistant_chat(payload: AssistantChatRequest, request: Request):
    shipment = _require_shipment(payload.shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])
    res = await assistant.answer_shipment_chat(shipment["id"], payload.message)
    return {**res, "trace_id": _current_trace_id()}


@app.get("/api/shipments/{shipment_id}/documents/check")
async def get_documents_check(shipment_id: str, request: Request):
    shipment = _require_shipment(shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])
    started = time.perf_counter()
    with tracer.start_as_current_span("span.document_check") as span:
        issues = assistant.check_shipment_documents(shipment["id"])
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("doc_check.issues_count", len(issues))
        telemetry["latency"].record(latency, {"stage": "span.document_check"})
        return {
            "shipment_id": shipment["id"],
            "consistent": len(issues) == 0,
            "issues": issues,
            "trace_id": _current_trace_id(),
        }


@app.get("/api/shipments/{shipment_id}/quotes/compare")
async def get_quotes_compare(shipment_id: str, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    result = await assistant.compare_shipment_quotes(shipment["id"])
    return {**result, "trace_id": _current_trace_id()}


@app.get("/api/shipments/{shipment_id}/health")
async def get_shipment_health(shipment_id: str, request: Request):
    shipment = _require_shipment(shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])
    started = time.perf_counter()
    with tracer.start_as_current_span("span.shipment_health") as span:
        health = db.compute_shipment_health(shipment["id"])
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("health.status", health["status"])
        span.set_attribute("health.score", health["score"])
        telemetry["latency"].record(latency, {"stage": "span.shipment_health"})
        return {**health, "trace_id": _current_trace_id()}


@app.post("/api/shipments/{shipment_id}/escalate")
async def post_escalate_shipment(shipment_id: str, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    started = time.perf_counter()
    with tracer.start_as_current_span("span.auto_escalation") as span:
        result = db.escalate_shipment(shipment["id"])
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("escalation.triggered", bool(result and result.get("escalated")))
        telemetry["latency"].record(latency, {"stage": "span.auto_escalation"})
        return {**result, "latency_ms": latency, "trace_id": _current_trace_id()}


@app.post("/api/shipments/{shipment_id}/simulate-time")
async def post_simulate_time(shipment_id: str, payload: SimulateTimeRequest, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    updated = db.advance_shipment_clock(shipment["id"], payload.hours)
    health = db.compute_shipment_health(shipment["id"])
    return {"shipment": updated, "health": health, "advanced_hours": payload.hours}


@app.get("/api/impact")
async def get_impact_metrics():
    return db.compute_impact_metrics()


@app.get("/api/rules")
async def get_configured_rules():
    """Return active rules loaded from rules.json (or defaults if missing/invalid)."""
    return rules.get_active_rules()


# --- Items 1, 2, 4: Disruption Playbook, Reverse-Planned Timeline & D&D Countdown ---

@app.get("/api/shipments/{shipment_id}/disruptions")
async def get_shipment_disruptions(shipment_id: str, request: Request):
    shipment = _require_shipment(shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])
    return {"disruptions": db.list_disruptions(shipment["id"])}


@app.post("/api/shipments/{shipment_id}/disruption-playbook")
async def post_disruption_playbook(shipment_id: str, payload: DisruptionPlaybookRequest, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    started = time.perf_counter()
    with tracer.start_as_current_span("span.disruption_playbook") as span:
        orig_etd = shipment.get("etd_cutoff") or db._cutoff_str(36)
        rev_etd = db._shift_ist_str(orig_etd, payload.delay_hours)
        summary_text, summary_source = await assistant.summarize_disruption(
            shipment["reference_code"],
            payload.alert_type,
            payload.delay_hours,
            payload.message,
            orig_etd,
            rev_etd,
        )
        playbook = db.trigger_disruption_playbook(
            shipment_id=shipment["id"],
            alert_type=payload.alert_type,
            delay_hours=payload.delay_hours,
            message=payload.message,
            summary_text=summary_text,
            summary_source=summary_source,
        )
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("shipment.id", shipment["id"])
        span.set_attribute("disruption.type", payload.alert_type)
        span.set_attribute("disruption.delay_hours", payload.delay_hours)
        telemetry["latency"].record(latency, {"stage": "span.disruption_playbook"})
        return {
            "playbook": playbook,
            "shipment": db.get_shipment(shipment["id"]),
            "reverse_plan": db.get_reverse_plan(shipment["id"]),
            "latency_ms": latency,
            "trace_id": _current_trace_id(),
        }


@app.post("/api/shipments/{shipment_id}/disruption-playbook/{playbook_id}/confirm-cutoffs")
async def post_confirm_disruption_cutoffs(
    shipment_id: str,
    playbook_id: str,
    payload: ConfirmCutoffsRequest,
    request: Request,
):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    res = db.confirm_disruption_cutoffs(
        shipment["id"],
        playbook_id,
        payload.si_cutoff,
        payload.vgm_cutoff,
        payload.gate_in_cutoff,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Disruption playbook was not found.")
    return res


@app.get("/api/shipments/{shipment_id}/reverse-plan")
async def get_shipment_reverse_plan(shipment_id: str, request: Request):
    shipment = _require_shipment(shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])
    return db.get_reverse_plan(shipment["id"])


@app.post("/api/shipments/{shipment_id}/reverse-plan/recalculate")
async def post_recalculate_reverse_plan(shipment_id: str, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    return db.recalculate_reverse_plan(shipment["id"])


@app.post("/api/shipments/{shipment_id}/reverse-plan/create-tasks")
async def post_create_tasks_from_reverse_plan(shipment_id: str, request: Request):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    return db.create_tasks_from_reverse_plan(shipment["id"])


@app.get("/api/shipments/{shipment_id}/detention")
async def get_shipment_detention(shipment_id: str, request: Request):
    shipment = _require_shipment(shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])
    return db.compute_detention_demurrage(shipment["id"])


@app.patch("/api/shipments/{shipment_id}/detention-settings")
async def patch_shipment_detention_settings(
    shipment_id: str,
    payload: DetentionSettingsRequest,
    request: Request,
):
    role, _ = _get_actor(request)
    _require_exporter(role)
    shipment = _require_shipment(shipment_id)
    return db.update_detention_settings(shipment["id"], payload.model_dump(exclude_unset=True))


@app.get("/api/shipments/{shipment_id}/export")
async def export_shipment_summary(
    shipment_id: str,
    request: Request,
    format: str = Query(default="pdf", description="Export format: pdf or csv"),
):
    """Export shipment summary (details, IST milestones, tasks, docs, alerts, risk, audit log)."""
    shipment = _require_shipment(shipment_id)
    role, provider_id = _get_actor(request)
    if role == "partner":
        _require_assigned_partner(role, provider_id, shipment["id"])

    fmt = (format or "pdf").strip().lower()
    if fmt not in {"pdf", "csv"}:
        raise HTTPException(status_code=400, detail="Unsupported export format. Use 'pdf' or 'csv'.")

    ctx = assistant.get_shipment_context(shipment["id"])
    risk = assistant.compute_risk(ctx) if ctx else {"status": "unknown", "score": 0, "causes": []}
    ref_safe = "".join(ch for ch in shipment["reference_code"] if ch.isalnum() or ch in "-_")

    if fmt == "csv":
        csv_body = db.build_shipment_export_csv(shipment["id"], risk)
        return Response(
            content=csv_body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="XportPRO-{ref_safe}.csv"'},
        )

    pdf_bytes = db.build_shipment_export_pdf(shipment["id"], risk)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="XportPRO-{ref_safe}.pdf"'},
    )


@app.get("/track/{token}", response_class=HTMLResponse)
async def public_buyer_tracking_page(token: str):
    """Public read-only buyer tracking view showing ONLY milestones, map, and shipment route."""
    shipment = db.get_shipment_by_tracking_token(token)
    if not shipment:
        raise HTTPException(status_code=404, detail="Tracking link is invalid or expired.")

    origin_coords = db.resolve_port_coords(shipment["origin_port"], [18.9499, 72.9506])
    dest_coords = db.resolve_port_coords(shipment["destination_port"], [25.2048, 55.2708])
    milestones = db.list_milestones(shipment["id"])
    milestone_seq = db.get_milestone_sequence()
    norm_status = db.normalize_milestone_status(shipment["status"])
    current_idx = max(0, milestone_seq.index(norm_status)) if norm_status in milestone_seq else 0
    progress = db.milestone_progress_ratio(shipment["status"])

    steps_html = "".join(
        f'<div class="step {"complete" if idx < current_idx else ("active" if idx == current_idx else "")}">'
        f'{idx + 1}. {html.escape(step)}</div>'
        for idx, step in enumerate(milestone_seq)
    )
    history_html = "".join(
        f'<div class="item"><strong>{html.escape(m["status"])} · {html.escape(m["location"])}</strong>'
        f'<small>{html.escape(m["created_at"][:16].replace("T", " "))} IST</small></div>'
        for m in reversed(milestones)
    ) or '<p class="muted">Awaiting initial milestone update.</p>'
    delay_banner = ""
    if shipment.get("buyer_delay_note"):
        delay_banner = (
            f'<div style="margin:12px 0;padding:10px 12px;border-radius:8px;'
            f'border:1px solid #edac7180;background:#3a2711;color:#ffe2be;font-size:13px">'
            f'<strong>Schedule Advisory:</strong> {html.escape(shipment["buyer_delay_note"])}</div>'
        )

    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>XportPRO Buyer Tracking · {html.escape(shipment["reference_code"])}</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
body{{margin:0;background:#061114;color:#f1f7f4;font-family:system-ui,sans-serif;padding:24px;line-height:1.5}}
.wrap{{max-width:860px;margin:0 auto;display:grid;gap:18px}}
.card{{background:#0a1b1d;border:1px solid rgba(208,240,229,.22);border-radius:14px;padding:20px}}
.head{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}}
h1{{margin:0;font-size:22px}} .muted{{color:#a4b8b3;font-size:13px}}
.pill{{padding:4px 10px;border-radius:999px;border:1px solid #75d9b066;color:#a8f1d4;font-size:12px;font-weight:700}}
.steps{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:14px 0}}
.step{{padding:8px;border-radius:8px;border:1px solid rgba(208,240,229,.18);background:#0d2122;color:#8ea79e;font-size:12px;text-align:center}}
.step.complete{{border-color:#75d9b066;background:#13382c;color:#bdecd6}}
.step.active{{border-color:#a8f1d4;background:#1b4f3d;color:#ebfff5;font-weight:700}}
#buyer-map{{width:100%;height:380px;border-radius:10px;border:1px solid rgba(208,240,229,.2);background:#091718}}
.leaflet-tile-pane{{filter:invert(100%) hue-rotate(180deg) brightness(95%) contrast(90%);}}
.item{{display:flex;justify-content:space-between;gap:12px;padding:10px 0;border-bottom:1px solid rgba(208,240,229,.12);font-size:13px}}
.item:last-child{{border:0}} small{{color:#93aba3}}
@media(max-width:640px){{.steps{{grid-template-columns:repeat(2,1fr)}}}}
</style></head>
<body><div class="wrap">
<div class="card">
  <div class="head">
    <div>
      <span class="pill">Read-Only Buyer Shipment Tracking</span>
      <h1 style="margin-top:8px">{html.escape(shipment["reference_code"])} · {html.escape(shipment["origin_port"])} → {html.escape(shipment["destination_port"])}</h1>
      <p class="muted" style="margin:4px 0 0">{html.escape(shipment["cargo_type"])} · {html.escape(shipment["container_count"])}</p>
    </div>
    <span class="pill">{html.escape(shipment["status"])}</span>
  </div>
  <div class="steps">{steps_html}</div>
  {delay_banner}
  <div id="buyer-map"></div>
</div>
<div class="card">
  <h2 style="margin:0 0 10px;font-size:16px">Milestone Updates</h2>
  {history_html}
</div>
</div>
<script>
(function(){{
  if(!window.L) return;
  const origin = {json.dumps(origin_coords)};
  const dest = {json.dumps(dest_coords)};
  const ratio = {progress};
  const map = L.map("buyer-map", {{scrollWheelZoom:false}}).setView(origin, 4);
  L.tileLayer("https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png", {{maxZoom:19, attribution:"&copy; OpenStreetMap contributors"}}).addTo(map);
  const line = L.polyline([origin, dest], {{color:"#91e7bf", weight:3, dashArray:"8 8"}}).addTo(map);
  L.circleMarker(origin, {{radius:6, color:"#e6fff0", fillColor:"#47ca94", fillOpacity:1}}).addTo(map).bindPopup({json.dumps(shipment["origin_port"])});
  L.circleMarker(dest, {{radius:6, color:"#e6fff0", fillColor:"#f0b67b", fillOpacity:1}}).addTo(map).bindPopup({json.dumps(shipment["destination_port"])});
  L.circleMarker([origin[0]+(dest[0]-origin[0])*ratio, origin[1]+(dest[1]-origin[1])*ratio], {{radius:8, color:"#d9ffe9", fillColor:"#68dda8", fillOpacity:1}}).addTo(map).bindTooltip({json.dumps(shipment["status"])});
  map.fitBounds(line.getBounds(), {{padding:[36,36], maxZoom:4}});
  setTimeout(() => map.invalidateSize(), 200);
}})();
</script></body></html>"""
    return HTMLResponse(content=page)


# --- 8. API & System Connectivity (API Push, CSV/Excel Import, Magic Link) ---

@app.get("/api/integrations")
async def get_integrations():
    return {"integrations": db.list_integrations()}


@app.post("/api/provider/update")
async def provider_api_push(payload: ProviderPushRequest):
    shipment = _require_shipment(payload.shipment_id)
    if not db.get_provider(payload.provider_id):
        raise HTTPException(status_code=404, detail="Provider was not found.")
    started = time.perf_counter()
    with tracer.start_as_current_span("span.provider_import") as span:
        milestone = db.add_milestone(
            shipment["id"],
            payload.provider_id,
            payload.status,
            payload.location,
            payload.note,
            "api_push",
        )
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("integration.mode", "api_push")
        span.set_attribute("milestone.status", milestone["status"])
        span.set_attribute("import.rows_processed", 1)
        telemetry["latency"].record(latency, {"stage": "span.provider_import"})
        return {"status": "ok", "milestone": milestone, "latency_ms": latency, "trace_id": _current_trace_id()}


@app.post("/api/provider/import")
async def provider_csv_excel_import(
    file: UploadFile = File(...),
    provider_id: str = Form(default="prov-ff-02"),
):
    filename = file.filename or "updates.csv"
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    started = time.perf_counter()
    with tracer.start_as_current_span("span.provider_import") as span:
        try:
            if filename.lower().endswith(".xlsx"):
                rows = _parse_xlsx_rows(raw_bytes)
                mode_label = "xlsx_import"
            else:
                text = raw_bytes.decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(text))
                rows = [{(k or "").strip().lower().replace(" ", "_"): (v or "").strip() for k, v in r.items()} for r in reader]
                mode_label = "csv_import"
        except Exception as exc:
            telemetry["errors"].add(1, {"stage": "span.provider_import", "error_type": type(exc).__name__})
            raise HTTPException(status_code=400, detail="Could not parse CSV/Excel file.") from exc

        imported: list[dict[str, Any]] = []
        skipped: list[str] = []
        for idx, row in enumerate(rows, start=1):
            ship_ref = row.get("shipment_id") or row.get("reference_code") or ""
            shipment = db.get_shipment(ship_ref)
            if not shipment:
                skipped.append(f"Row {idx}: unknown shipment '{ship_ref}'")
                continue
            status = row.get("status") or "Gate-In"
            location = row.get("location") or shipment["origin_port"]
            note = row.get("note") or f"Imported update ({filename})"
            pid = row.get("provider_id") or provider_id
            ms = db.add_milestone(shipment["id"], pid, status, location, note, "csv_import")
            imported.append(ms)

        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("integration.mode", mode_label)
        span.set_attribute("import.rows_processed", len(imported))
        telemetry["latency"].record(latency, {"stage": "span.provider_import"})
        return {
            "filename": filename,
            "imported_count": len(imported),
            "skipped": skipped,
            "milestones": imported,
            "latency_ms": latency,
            "trace_id": _current_trace_id(),
        }


def _load_i18n(lang: str) -> tuple[str, dict[str, Any]]:
    chosen = "hi" if (lang or "").strip().lower() == "hi" else "en"
    i18n_path = STATIC / "i18n.json"
    try:
        bundle = json.loads(i18n_path.read_text(encoding="utf-8"))
        return chosen, bundle.get(chosen) or bundle.get("en") or {}
    except Exception:
        return chosen, {}


@app.get("/stakeholder/{token}", response_class=HTMLResponse)
@app.get("/partner/{token}", response_class=HTMLResponse)
async def partner_magic_link_page(token: str, lang: str = Query(default="en")):
    """Serve a zero-login mobile-friendly 8-milestone update portal for non-API stakeholders."""
    integ = db.get_integration_by_token(token)
    if not integ or not integ.get("provider"):
        raise HTTPException(status_code=404, detail="Magic stakeholder link is invalid or expired.")
    chosen_lang, tr = _load_i18n(lang)
    status_tr = tr.get("statuses", {})
    ms_tr = tr.get("milestones", {})
    provider = integ["provider"]
    tasks = db.list_tasks(provider_id=provider["id"])
    shipments = db.list_shipments()
    milestone_seq = db.get_milestone_sequence()

    ship_options = "".join(
        f'<option value="{html.escape(s["id"])}">{html.escape(s["reference_code"])} ({html.escape(s["origin_port"])} -> {html.escape(s["destination_port"])})</option>'
        for s in shipments
    )
    milestone_options = "".join(
        f'<option value="{html.escape(m)}">{html.escape(ms_tr.get(m, m))}</option>'
        for m in milestone_seq
    )
    task_items = "".join(
        f'<li><strong>{html.escape(t["shipment_ref"])}</strong>: {html.escape(t["title"])} <em>[{html.escape(status_tr.get(t["status"], t["status"]))}]</em></li>'
        for t in tasks
    ) or f'<li>{html.escape(tr.get("no_tasks_assigned", "No open tasks assigned yet."))}</li>'

    title_text = tr.get("magic_title", "Submit Milestone Update")
    sub_text = tr.get("magic_subtitle", "Submit a shipment milestone, document note, or query directly to the XportPRO workspace.")
    lbl_ship = tr.get("label_shipment", "Shipment")
    lbl_ms = tr.get("label_milestone_stage", "Milestone Stage")
    lbl_loc = tr.get("label_location", "Current Port / Location")
    lbl_note = tr.get("label_note", "Update / Query Note")
    btn_send = tr.get("btn_send_milestone", "Send Milestone Update")

    page = f"""<!doctype html>
<html lang="{chosen_lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>XportPRO Stakeholder Quick Update | {html.escape(provider["name"])}</title>
<style>
body{{margin:0;background:#061114;color:#f1f7f4;font-family:system-ui,sans-serif;padding:18px;line-height:1.5}}
.card{{max-width:560px;margin:0 auto;background:#0a1b1d;border:1px solid rgba(208,240,229,.22);border-radius:14px;padding:20px}}
.topbar{{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}}
.lang-links{{display:flex;gap:6px}}
.lang-btn{{padding:4px 10px;border-radius:999px;border:1px solid rgba(208,240,229,.25);color:#cde4dc;text-decoration:none;font-size:12px}}
.lang-btn.active{{background:#75d9b0;color:#062018;border-color:#75d9b0;font-weight:700}}
h1{{margin:0 0 6px;font-size:20px}} p,li{{color:#a4b8b3;font-size:13px}}
label{{display:block;margin:12px 0 6px;font-size:12px;color:#cde4dc}}
input,select,textarea{{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid rgba(208,240,229,.22);background:#071416;color:#f1f7f4;font-size:14px}}
button{{margin-top:16px;width:100%;padding:12px;border:0;border-radius:8px;background:#75d9b0;color:#062018;font-weight:700;cursor:pointer;font-size:14px}}
.pill{{display:inline-block;padding:3px 9px;border-radius:999px;border:1px solid #75d9b066;color:#a8f1d4;font-size:11px}}
@media(max-width:480px){{body{{padding:10px}} .card{{padding:14px}}}}
</style></head>
<body><div class="card">
<div class="topbar">
  <span class="pill">{html.escape(title_text)} · {html.escape(provider["category"].replace("_", " ").title())}</span>
  <div class="lang-links">
    <a class="lang-btn {"active" if chosen_lang == "en" else ""}" href="/stakeholder/{html.escape(token)}?lang=en">English</a>
    <a class="lang-btn {"active" if chosen_lang == "hi" else ""}" href="/stakeholder/{html.escape(token)}?lang=hi">हिन्दी</a>
  </div>
</div>
<h1>{html.escape(provider["name"])}</h1>
<p>{html.escape(sub_text)}</p>
<ul>{task_items}</ul>
<form method="post" action="/stakeholder/{html.escape(token)}">
<label>{html.escape(lbl_ship)}</label><select name="shipment_id">{ship_options}</select>
<label>{html.escape(lbl_ms)}</label>
<select name="status">{milestone_options}</select>
<label>{html.escape(lbl_loc)}</label><input name="location" value="{html.escape(provider["city"])}" required>
<label>{html.escape(lbl_note)}</label><textarea name="note" rows="3" placeholder="Gate-in completed, VGM submitted, or raise a query..." required></textarea>
<button type="submit">{html.escape(btn_send)}</button>
</form></div></body></html>"""
    return HTMLResponse(content=page)


@app.post("/stakeholder/{token}")
@app.post("/partner/{token}")
async def partner_magic_link_submit(token: str, request: Request):
    integ = db.get_integration_by_token(token)
    if not integ or not integ.get("provider"):
        raise HTTPException(status_code=404, detail="Magic stakeholder link is invalid or expired.")
    provider = integ["provider"]
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        data = await request.json()
    else:
        form = await request.form()
        data = dict(form)

    shipment_id = str(data.get("shipment_id") or "").strip()
    shipment = _require_shipment(shipment_id)
    status = str(data.get("status") or "Gate-In").strip()
    location = str(data.get("location") or provider["city"]).strip()
    note = str(data.get("note") or "Status updated via magic link").strip()

    milestone, latency = _record_milestone_with_span(
        shipment["id"], provider["id"], status, location, note, "magic_link"
    )
    db.add_message(shipment["id"], "partner", provider["name"], f"[Magic Link Update] {location}: {note}", False)

    if "application/json" in content_type:
        return {"status": "ok", "provider": provider["name"], "milestone": milestone, "latency_ms": latency}
    return HTMLResponse(
        content=f"<html><body style='background:#061114;color:#f1f7f4;font-family:system-ui;padding:32px'>"
        f"<h2>Update recorded for {html.escape(shipment['reference_code'])}</h2>"
        f"<p>{html.escape(provider['name'])} marked milestone as <b>{html.escape(milestone['status'])}</b> at {html.escape(location)}.</p>"
        f"<a href='/stakeholder/{html.escape(token)}' style='color:#a8f1d4'>Submit another update</a></body></html>"
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=True)
