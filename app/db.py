"""Optional Supabase persistence with SQLite/in-memory fallback and rich PS 01 seed data."""
from __future__ import annotations

import logging
import os
import sqlite3
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from app import rules

try:
    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = timezone(timedelta(hours=5, minutes=30), "IST")

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

logger = logging.getLogger("xportpro.db")
_SUPABASE_WARNED = {"init": False, "write": False, "health": False}


def _read_supabase_credentials() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip().strip('"').strip("'").rstrip("/")
    key = (
        os.getenv("SUPABASE_KEY", "").strip()
        or os.getenv("SUPABASE_ANON_KEY", "").strip()
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    ).strip('"').strip("'")
    return url, key


SUPABASE_URL, SUPABASE_KEY = _read_supabase_credentials()
supabase = None
SUPABASE_AVAILABLE = False


def _init_supabase_client():
    global supabase, SUPABASE_AVAILABLE, SUPABASE_URL, SUPABASE_KEY
    SUPABASE_URL, SUPABASE_KEY = _read_supabase_credentials()
    if not SUPABASE_URL or not SUPABASE_KEY:
        supabase = None
        SUPABASE_AVAILABLE = False
        return None
    try:
        from supabase import create_client

        supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
        SUPABASE_AVAILABLE = True
        return supabase
    except Exception as exc:
        supabase = None
        SUPABASE_AVAILABLE = False
        if not _SUPABASE_WARNED["init"]:
            _SUPABASE_WARNED["init"] = True
            logger.debug("Supabase initialization skipped (%s); using local fallback.", type(exc).__name__)
        return None


_init_supabase_client()


def check_db_connection() -> str:
    """Verify live Supabase reachability without throwing; return 'supabase' or 'local_fallback'."""
    global SUPABASE_AVAILABLE
    client = supabase
    if client is None:
        client = _init_supabase_client()
    if client is None:
        SUPABASE_AVAILABLE = False
        return "local_fallback"

    try:
        client.table("shipments").select("id").limit(1).execute()
        SUPABASE_AVAILABLE = True
        return "supabase"
    except Exception as exc:
        # Distinguish a real network/auth failure from an empty/missing table (e.g. PGRST205 before SQL setup).
        url, key = _read_supabase_credentials()
        exc_name = type(exc).__name__
        if url and key and exc_name == "APIError":
            try:
                import httpx

                resp = httpx.get(
                    f"{url}/rest/v1/",
                    headers={"apikey": key, "Authorization": f"Bearer {key}"},
                    timeout=5.0,
                )
                if resp.status_code < 400:
                    SUPABASE_AVAILABLE = True
                    return "supabase"
            except Exception:
                pass

        SUPABASE_AVAILABLE = False
        if not _SUPABASE_WARNED["health"]:
            _SUPABASE_WARNED["health"] = True
            logger.debug("Supabase health check failed (%s); using local fallback.", exc_name)
        return "local_fallback"


def _fallback_db_path() -> Path:
    return (
        Path("/tmp/xportpro_local_fallback.db")
        if os.environ.get("VERCEL")
        else Path(__file__).resolve().parent / "local_fallback.db"
    )


FALLBACK_DB_PATH = _fallback_db_path()


def _init_sqlite_fallback() -> None:
    try:
        with sqlite3.connect(_fallback_db_path()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT,
                    prompt TEXT,
                    response TEXT,
                    cost_usd REAL,
                    created_at TEXT
                )
                """
            )
            conn.commit()
    except Exception as exc:
        logger.debug("SQLite fallback init skipped (%s).", type(exc).__name__)


_init_sqlite_fallback()


def _now_iso(offset_hours: int = 0) -> str:
    return (datetime.now(IST) + timedelta(hours=offset_hours)).isoformat()


def _cutoff_str(offset_hours: int) -> str:
    return (datetime.now(IST) + timedelta(hours=offset_hours)).strftime("%Y-%m-%d %H:%M IST")


def parse_ist_datetime(value: str | None) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    if text.endswith(" IST"):
        try:
            return datetime.strptime(text[:-4].strip(), "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(text)
        return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)
    except ValueError:
        return None


MILESTONE_SEQUENCE: list[str] = list(rules.get_milestones())


def get_milestone_sequence() -> list[str]:
    seq = rules.get_milestones()
    return seq if seq else list(MILESTONE_SEQUENCE)

_MILESTONE_ALIASES: dict[str, str] = {
    "pickup": "Pickup",
    "dispatched": "Pickup",
    "gate-in": "Gate-In",
    "gate in": "Gate-In",
    "gate_in": "Gate-In",
    "vgm done": "VGM Done",
    "vgm_done": "VGM Done",
    "shipping bill filed": "Shipping Bill Filed",
    "shipping_bill_filed": "Shipping Bill Filed",
    "leo granted": "LEO Granted",
    "leo_granted": "LEO Granted",
    "loaded": "Loaded",
    "sailed": "Sailed",
    "in_transit": "Sailed",
    "in transit": "Sailed",
    "arrived": "Arrived",
    "delivered": "Arrived",
}


def normalize_milestone_status(status: str) -> str:
    seq = get_milestone_sequence()
    key = (status or "").strip().lower()
    if key in _MILESTONE_ALIASES:
        return _MILESTONE_ALIASES[key]
    for canonical in seq:
        if canonical.lower() == key:
            return canonical
    return seq[0] if seq else "Pickup"


def milestone_progress_ratio(status: str) -> float:
    seq = get_milestone_sequence()
    canonical = normalize_milestone_status(status)
    idx = seq.index(canonical) if canonical in seq else 0
    return round(idx / max(1, len(seq) - 1), 4)


PORT_COORDS: dict[str, list[float]] = {
    "NHAVA SHEVA": [18.9499, 72.9506],
    "MUMBAI": [19.0760, 72.8777],
    "MUNDRA": [22.7429, 69.7010],
    "CHENNAI": [13.0827, 80.2707],
    "ICD TUGHLAKABAD": [28.5045, 77.2747],
    "DUBAI": [25.2048, 55.2708],
    "JEBEL ALI": [24.9857, 55.0273],
    "UAE": [25.2048, 55.2708],
    "ROTTERDAM": [51.9244, 4.4777],
    "EU": [51.9244, 4.4777],
    "NEWARK": [40.6895, -74.1745],
    "USA": [40.6895, -74.1745],
    "SINGAPORE": [1.3521, 103.8198],
    "FELIXSTOWE": [51.9617, 1.3513],
}


def resolve_port_coords(name: str, default: list[float]) -> list[float]:
    key = (name or "").strip().upper()
    aliases = {
        "UNITED ARAB EMIRATES": "UAE",
        "UNITED STATES": "USA",
        "UNITED STATES OF AMERICA": "USA",
        "EUROPEAN UNION": "EU",
        "JNPT": "NHAVA SHEVA",
        "NHAVA SHEVA (JNPT)": "NHAVA SHEVA",
    }
    key = aliases.get(key, key)
    for port_key, coords in PORT_COORDS.items():
        if port_key == key or port_key in key:
            return coords
    return default


def _build_seed_store() -> dict[str, list[dict[str, Any]]]:
    providers = [
        {
            "id": "prov-ff-01",
            "name": "OceanBridge Freight Logistics",
            "category": "freight_forwarder",
            "city": "Navi Mumbai (Nhava Sheva)",
            "trade_lanes": ["Nhava Sheva→Jebel Ali", "Nhava Sheva→Dubai", "Nhava Sheva→Newark"],
            "cargo_types": ["Textiles", "Apparel", "General FCL", "Auto Parts"],
            "rating": 4.9,
            "verified": True,
            "verification": {
                "iec_status": "Verified (IEC 0319048211)",
                "gst_status": "Active (27AABCO4821K1Z9)",
                "licence_number": "FF/MUM/2021/4418",
                "verified_by": "DGFT & FFFAI Registry",
                "verified_date": "2026-10-12",
            },
            "contact_email": "ops@oceanbridge.in",
            "integration_mode": "api_push",
            "created_at": _now_iso(-200),
        },
        {
            "id": "prov-ff-02",
            "name": "SagarLink Global Forwarding",
            "category": "freight_forwarder",
            "city": "Mundra",
            "trade_lanes": ["Mundra→Rotterdam", "Mundra→Felixstowe", "Nhava Sheva→Jebel Ali"],
            "cargo_types": ["Textiles", "Ceramics", "Machinery", "General FCL"],
            "rating": 4.7,
            "verified": True,
            "verification": {
                "iec_status": "Verified (IEC 0817093312)",
                "gst_status": "Active (24AAACS9102D1Z4)",
                "licence_number": "FF/MUN/2020/2190",
                "verified_by": "DGFT & MTO Directorate",
                "verified_date": "2026-09-28",
            },
            "contact_email": "desk@sagarlink.in",
            "integration_mode": "csv_import",
            "created_at": _now_iso(-190),
        },
        {
            "id": "prov-cb-01",
            "name": "Konkan Customs & CHA Services",
            "category": "customs_broker",
            "city": "Mumbai (Nhava Sheva)",
            "trade_lanes": ["Nhava Sheva→Jebel Ali", "Nhava Sheva→Newark", "Nhava Sheva→Singapore"],
            "cargo_types": ["Textiles", "Pharma", "Engineering Goods", "General FCL"],
            "rating": 4.9,
            "verified": True,
            "verification": {
                "iec_status": "Verified (IEC 0314002891)",
                "gst_status": "Active (27AAACK7721B1Z2)",
                "licence_number": "CB/JNPT/11/0842",
                "verified_by": "CBIC Customs Broker Registry",
                "verified_date": "2026-11-04",
            },
            "contact_email": "cha@konkancustoms.in",
            "integration_mode": "api_push",
            "created_at": _now_iso(-180),
        },
        {
            "id": "prov-cb-02",
            "name": "Kutch Port Clearances LLP",
            "category": "customs_broker",
            "city": "Mundra",
            "trade_lanes": ["Mundra→Rotterdam", "Mundra→Jebel Ali", "Mundra→Felixstowe"],
            "cargo_types": ["Ceramics", "Machinery", "Agri Products"],
            "rating": 4.6,
            "verified": True,
            "verification": {
                "iec_status": "Verified (IEC 0821044108)",
                "gst_status": "Active (24AABFK6612R1Z8)",
                "licence_number": "CB/MUN/2022/0319",
                "verified_by": "CBIC Mundra Commissionerate",
                "verified_date": "2026-10-03",
            },
            "contact_email": "filing@kutchcha.in",
            "integration_mode": "magic_link",
            "created_at": _now_iso(-170),
        },
        {
            "id": "prov-tr-01",
            "name": "Deccan Container Movers",
            "category": "transporter",
            "city": "Navi Mumbai / Pune",
            "trade_lanes": ["Nhava Sheva→Jebel Ali", "Nhava Sheva→Newark", "Chennai→Singapore"],
            "cargo_types": ["Textiles", "Auto Parts", "Machinery", "General FCL"],
            "rating": 4.6,
            "verified": True,
            "verification": {
                "iec_status": "Verified (PAN-linked Transport ID)",
                "gst_status": "Active (27AABCD5519L1Z1)",
                "licence_number": "MH-46-CONCOR-904",
                "verified_by": "NHAI Vahan & JNPT RFID Registry",
                "verified_date": "2026-10-19",
            },
            "contact_email": "fleet@deccanmovers.in",
            "integration_mode": "magic_link",
            "created_at": _now_iso(-160),
        },
        {
            "id": "prov-sl-01",
            "name": "Arabian Gulf Line (AGL)",
            "category": "shipping_line",
            "city": "Mumbai / Chennai",
            "trade_lanes": ["Nhava Sheva→Jebel Ali", "Mundra→Jebel Ali", "Chennai→Singapore"],
            "cargo_types": ["Textiles", "General FCL", "Ceramics", "Reefer"],
            "rating": 4.8,
            "verified": True,
            "verification": {
                "iec_status": "Verified (VOCC Bonded Carrier)",
                "gst_status": "Active (27AAACA8820P1Z5)",
                "licence_number": "DG-SHIP/VOCC/1129",
                "verified_by": "Directorate General of Shipping",
                "verified_date": "2026-11-01",
            },
            "contact_email": "booking@aglline.com",
            "integration_mode": "api_push",
            "created_at": _now_iso(-150),
        },
        {
            "id": "prov-wh-01",
            "name": "Bhiwandi Export Consolidation Hub",
            "category": "warehouse",
            "city": "Bhiwandi (Mumbai)",
            "trade_lanes": ["Nhava Sheva→Jebel Ali", "Nhava Sheva→Newark"],
            "cargo_types": ["Textiles", "Apparel", "Consumer Goods"],
            "rating": 4.6,
            "verified": True,
            "verification": {
                "iec_status": "Verified (CFS Bonded Code INNSA1)",
                "gst_status": "Active (27AABCB1294M1Z7)",
                "licence_number": "CFS/JNPT/2019/077",
                "verified_by": "JNPT Customs Bonded Registry",
                "verified_date": "2026-09-14",
            },
            "contact_email": "cfs@bhiwandihub.in",
            "integration_mode": "csv_import",
            "created_at": _now_iso(-140),
        },
        {
            "id": "prov-ff-03",
            "name": "Coromandel Sea & Air Freight",
            "category": "freight_forwarder",
            "city": "Chennai",
            "trade_lanes": ["Chennai→Singapore", "Chennai→Rotterdam", "Nhava Sheva→Jebel Ali"],
            "cargo_types": ["Auto Parts", "Machinery", "Leather", "Textiles"],
            "rating": 4.5,
            "verified": True,
            "verification": {
                "iec_status": "Verified (IEC 0418029144)",
                "gst_status": "Active (33AAACC3910N1Z3)",
                "licence_number": "FF/MAA/2021/1804",
                "verified_by": "DGFT & ACAAI Registry",
                "verified_date": "2026-10-25",
            },
            "contact_email": "quotes@coromandelfreight.in",
            "integration_mode": "magic_link",
            "created_at": _now_iso(-130),
        },
    ]

    integrations = [
        {
            "id": "int-01",
            "provider_id": "prov-ff-01",
            "integration_mode": "api_push",
            "magic_token": "tok-oceanbridge-01",
            "webhook_url": "/api/provider/update",
            "last_sync_at": _now_iso(-2),
            "status": "connected",
            "created_at": _now_iso(-100),
        },
        {
            "id": "int-02",
            "provider_id": "prov-ff-02",
            "integration_mode": "csv_import",
            "magic_token": "tok-sagarlink-02",
            "webhook_url": "/api/provider/import",
            "last_sync_at": _now_iso(-8),
            "status": "active",
            "created_at": _now_iso(-100),
        },
        {
            "id": "int-03",
            "provider_id": "prov-cb-01",
            "integration_mode": "api_push",
            "magic_token": "tok-konkan-03",
            "webhook_url": "/api/provider/update",
            "last_sync_at": _now_iso(-1),
            "status": "connected",
            "created_at": _now_iso(-100),
        },
        {
            "id": "int-04",
            "provider_id": "prov-cb-02",
            "integration_mode": "magic_link",
            "magic_token": "tok-kutch-04",
            "webhook_url": None,
            "last_sync_at": _now_iso(-20),
            "status": "active",
            "created_at": _now_iso(-100),
        },
        {
            "id": "int-05",
            "provider_id": "prov-tr-01",
            "integration_mode": "magic_link",
            "magic_token": "tok-deccan-05",
            "webhook_url": None,
            "last_sync_at": _now_iso(-4),
            "status": "active",
            "created_at": _now_iso(-100),
        },
        {
            "id": "int-06",
            "provider_id": "prov-sl-01",
            "integration_mode": "api_push",
            "magic_token": "tok-agl-06",
            "webhook_url": "/api/provider/update",
            "last_sync_at": _now_iso(-3),
            "status": "connected",
            "created_at": _now_iso(-100),
        },
        {
            "id": "int-07",
            "provider_id": "prov-wh-01",
            "integration_mode": "csv_import",
            "magic_token": "tok-bhiwandi-07",
            "webhook_url": "/api/provider/import",
            "last_sync_at": _now_iso(-12),
            "status": "active",
            "created_at": _now_iso(-100),
        },
        {
            "id": "int-08",
            "provider_id": "prov-ff-03",
            "integration_mode": "magic_link",
            "magic_token": "tok-coromandel-08",
            "webhook_url": None,
            "last_sync_at": None,
            "status": "pending",
            "created_at": _now_iso(-100),
        },
    ]

    shipments = [
        {
            "id": "ship-xpt-104",
            "reference_code": "XPT-2026-104",
            "exporter_name": "Kaveri Weaves MSME",
            "origin_port": "Nhava Sheva",
            "destination_port": "Jebel Ali",
            "cargo_type": "Textiles",
            "container_count": "2 x 40ft FCL",
            "status": "Loaded",
            "etd_cutoff": _cutoff_str(36),
            "eta_cutoff": _cutoff_str(156),
            "vgm_cutoff": _cutoff_str(14),
            "si_cutoff": _cutoff_str(8),
            "gate_in_cutoff": _cutoff_str(10),
            "original_etd_cutoff": None,
            "original_eta_cutoff": None,
            "revised_etd_cutoff": None,
            "revised_eta_cutoff": None,
            "buyer_delay_note": None,
            "origin_free_days": rules.get_detention_demurrage_defaults().get("origin_free_days", 5),
            "destination_free_days": rules.get_detention_demurrage_defaults().get("destination_free_days", 7),
            "origin_daily_charge_estimate": None,
            "destination_daily_charge_estimate": None,
            "dd_currency": rules.get_detention_demurrage_defaults().get("currency", "USD"),
            "tracking_token": "b7e2c1a490f34d88a2e1c9d04f6b1104",
            "simulated_offset_hours": 0,
            "selected_provider_id": None,
            "selected_price": None,
            "selected_currency": None,
            "selected_transit_days": None,
            "created_at": _now_iso(-24),
        }
    ]

    service_requests = [
        {
            "id": "rfq-104-1",
            "shipment_id": "ship-xpt-104",
            "category": "freight_forwarder",
            "origin_port": "Nhava Sheva",
            "destination_port": "Jebel Ali",
            "cargo_type": "Textiles",
            "notes": "Need 2x40ft HC space + port gate-in coordination before Dec 14 VGM cut-off.",
            "status": "quoted",
            "created_at": _now_iso(-22),
        }
    ]

    quotes = [
        {
            "id": "quote-104-1",
            "shipment_id": "ship-xpt-104",
            "service_request_id": "rfq-104-1",
            "provider_id": "prov-ff-01",
            "price": 1480.0,
            "currency": "USD",
            "transit_days": 5,
            "validity_days": 10,
            "version": 1,
            "is_latest": True,
            "superseded_by": None,
            "previous_quote_id": None,
            "price_diff_amount": None,
            "price_diff_percent": None,
            "pending_exporter_approval": False,
            "notes": "Includes Nhava Sheva THC, direct AGL sailing, EDI milestone push.",
            "selected": False,
            "created_at": _now_iso(-20),
        },
        {
            "id": "quote-104-2",
            "shipment_id": "ship-xpt-104",
            "service_request_id": "rfq-104-1",
            "provider_id": "prov-ff-02",
            "price": 1390.0,
            "currency": "USD",
            "transit_days": 7,
            "validity_days": 7,
            "version": 1,
            "is_latest": True,
            "superseded_by": None,
            "previous_quote_id": None,
            "price_diff_amount": None,
            "price_diff_percent": None,
            "pending_exporter_approval": False,
            "notes": "Competitive feeder connection; daily CSV status reporting.",
            "selected": False,
            "created_at": _now_iso(-19),
        },
        {
            "id": "quote-104-3",
            "shipment_id": "ship-xpt-104",
            "service_request_id": "rfq-104-1",
            "provider_id": "prov-ff-03",
            "price": 1560.0,
            "currency": "USD",
            "transit_days": 6,
            "validity_days": 2,
            "version": 1,
            "is_latest": True,
            "superseded_by": None,
            "previous_quote_id": None,
            "price_diff_amount": None,
            "price_diff_percent": None,
            "pending_exporter_approval": False,
            "notes": "Includes 3 days free destination detention at Jebel Ali.",
            "selected": False,
            "created_at": _now_iso(-18),
        },
    ]

    matches = [
        {
            "id": "match-104-1",
            "shipment_id": "ship-xpt-104",
            "service_request_id": "rfq-104-1",
            "provider_id": "prov-ff-01",
            "rank": 1,
            "score": 96,
            "reason": "Direct Nhava Sheva→Jebel Ali textile lane, 4.9★ rating, Navi Mumbai port proximity & API push.",
            "confidence": "High",
            "model": "llama-3.1-8b-instant",
            "created_at": _now_iso(-21),
        },
        {
            "id": "match-104-2",
            "shipment_id": "ship-xpt-104",
            "service_request_id": "rfq-104-1",
            "provider_id": "prov-ff-02",
            "rank": 2,
            "score": 84,
            "reason": "Covers Nhava Sheva→Jebel Ali lane & Textile cargo with 4.7★ rating; Mundra-based hub.",
            "confidence": "High",
            "model": "llama-3.1-8b-instant",
            "created_at": _now_iso(-21),
        },
        {
            "id": "match-104-3",
            "shipment_id": "ship-xpt-104",
            "service_request_id": "rfq-104-1",
            "provider_id": "prov-ff-03",
            "rank": 3,
            "score": 78,
            "reason": "Handles Nhava Sheva→Jebel Ali textiles with 4.5★ rating and magic-link updates.",
            "confidence": "Medium",
            "model": "llama-3.1-8b-instant",
            "created_at": _now_iso(-21),
        },
    ]

    tasks = [
        {
            "id": "task-104-1",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-tr-01",
            "title": "Factory stuffing & container haulage to JNPT Gate-In",
            "owner_role": "partner",
            "status": "completed",
            "due_at": "2026-12-13 18:00 IST",
            "created_at": _now_iso(-17),
            "updated_at": _now_iso(-12),
        },
        {
            "id": "task-104-2",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-cb-01",
            "title": "Confirm final Bill of Lading & post-LEO export manifest",
            "owner_role": "partner",
            "status": "assigned",
            "due_at": "2026-12-15 14:00 IST",
            "created_at": _now_iso(-11),
            "updated_at": _now_iso(-11),
        },
    ]

    shipment_documents = [
        {
            "id": "doc-104-1",
            "shipment_id": "ship-xpt-104",
            "doc_type": "invoice",
            "filename": "Kaveri_Commercial_Invoice_104_v2.pdf",
            "version": 2,
            "uploaded_by_role": "exporter",
            "access_level": "shared_with_assigned_partners",
            "content_summary": "Revised Commercial Invoice INV-104 · USD 48,500 · 2x40ft Cotton Apparel (240 cartons, 18,400 kg)",
            "metadata": {
                "invoice_number": "INV-104",
                "value_usd": 48500,
                "product": "Handwoven Cotton Shirts",
                "cartons": 240,
                "gross_weight_kg": 18400,
            },
            "audit_trail": [
                {"action": "uploaded", "version": 1, "by": "exporter (Kaveri Weaves MSME)", "at": _now_iso(-16)},
                {"action": "updated", "version": 2, "by": "exporter (Kaveri Weaves MSME)", "at": _now_iso(-11)},
            ],
            "created_at": _now_iso(-11),
        },
        {
            "id": "doc-104-2",
            "shipment_id": "ship-xpt-104",
            "doc_type": "packing_list",
            "filename": "Kaveri_Packing_List_104.pdf",
            "version": 1,
            "uploaded_by_role": "exporter",
            "access_level": "shared_with_assigned_partners",
            "content_summary": "240 cartons · Gross weight 18,400 kg · Handwoven Cotton Shirts",
            "metadata": {
                "product": "Handwoven Cotton Shirts",
                "cartons": 240,
                "gross_weight_kg": 18400,
            },
            "audit_trail": [
                {"action": "uploaded", "version": 1, "by": "exporter (Kaveri Weaves MSME)", "at": _now_iso(-15)},
            ],
            "created_at": _now_iso(-15),
        },
    ]

    milestones = [
        {
            "id": "ms-104-1",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-tr-01",
            "status": "Pickup",
            "location": "Bhiwandi Factory / Mumbai",
            "note": "Empty 40ft HC containers picked up and stuffed at factory.",
            "source": "magic_link",
            "created_at": _now_iso(-14),
        },
        {
            "id": "ms-104-2",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-tr-01",
            "status": "Gate-In",
            "location": "Nhava Sheva NSICT Gate",
            "note": "Trailers MH-04-TR-8821 gated into NSICT terminal.",
            "source": "magic_link",
            "created_at": _now_iso(-12),
        },
        {
            "id": "ms-104-3",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-wh-01",
            "status": "VGM Done",
            "location": "NSICT Weighbridge",
            "note": "Verified Gross Mass (18,000 kg) transmitted to carrier.",
            "vgm_weight_kg": 18000,
            "source": "csv_import",
            "created_at": _now_iso(-10),
        },
        {
            "id": "ms-104-4",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-cb-01",
            "status": "Shipping Bill Filed",
            "location": "ICEGATE JNPT",
            "note": "Shipping Bill #SB-8821409 filed under DBK/RoDTEP.",
            "source": "api_push",
            "created_at": _now_iso(-8),
        },
        {
            "id": "ms-104-5",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-cb-01",
            "status": "LEO Granted",
            "location": "JNPT Customs Shed",
            "note": "Let Export Order (LEO) granted by customs.",
            "source": "api_push",
            "created_at": _now_iso(-5),
        },
        {
            "id": "ms-104-6",
            "shipment_id": "ship-xpt-104",
            "provider_id": "prov-sl-01",
            "status": "Loaded",
            "location": "Nhava Sheva Berth 3 · MV Gulf Star",
            "note": "Both containers stowed on deck; awaiting vessel departure.",
            "source": "api_push",
            "created_at": _now_iso(-2),
        },
    ]

    messages = [
        {
            "id": "msg-104-1",
            "shipment_id": "ship-xpt-104",
            "sender_role": "exporter",
            "sender_name": "Kaveri Weaves MSME",
            "body": "Invoice v1 and Packing List v1 uploaded. Please pick up containers by 10:00 IST.",
            "is_query": False,
            "created_at": _now_iso(-15),
        },
        {
            "id": "msg-104-2",
            "shipment_id": "ship-xpt-104",
            "sender_role": "partner",
            "sender_name": "Deccan Container Movers",
            "body": "Trailers MH-04-TR-8821 completed NSICT Gate-In and VGM weighment.",
            "is_query": False,
            "created_at": _now_iso(-11),
        },
        {
            "id": "msg-104-3",
            "shipment_id": "ship-xpt-104",
            "sender_role": "partner",
            "sender_name": "Konkan Customs & CHA Services",
            "body": "Shipping Bill filed and LEO Granted. Please upload revised Invoice v2 with HS 620520.",
            "is_query": True,
            "created_at": _now_iso(-6),
        },
        {
            "id": "msg-104-4",
            "shipment_id": "ship-xpt-104",
            "sender_role": "exporter",
            "sender_name": "Kaveri Weaves MSME",
            "body": "Uploaded Invoice v2 into the Document Vault. Ready for vessel loading.",
            "is_query": False,
            "created_at": _now_iso(-3),
        },
        {
            "id": "msg-104-5",
            "shipment_id": "ship-xpt-104",
            "sender_role": "partner",
            "sender_name": "Arabian Gulf Line (AGL)",
            "body": "Containers loaded onto MV Gulf Star at Nhava Sheva Berth 3. Sailing tonight.",
            "is_query": False,
            "created_at": _now_iso(-1),
        },
    ]

    notifications = [
        {
            "id": "notif-104-1",
            "shipment_id": "ship-xpt-104",
            "trigger_type": "cutoff_approaching",
            "severity": "warning",
            "title": "SI Cut-off Approaching (Shipping Instructions Pending)",
            "message": "Shipping Instructions (SI) document is still pending ahead of SI cut-off.",
            "acknowledged": False,
            "created_at": _now_iso(-4),
        },
        {
            "id": "notif-104-2",
            "shipment_id": "ship-xpt-104",
            "trigger_type": "unacknowledged_task",
            "severity": "critical",
            "title": "Unacknowledged CHA task",
            "message": "Konkan Customs & CHA Services has not acknowledged 'Confirm final Bill of Lading & post-LEO export manifest'.",
            "acknowledged": False,
            "created_at": _now_iso(-1),
        },
    ]

    return {
        "providers": providers,
        "provider_integrations": integrations,
        "shipments": shipments,
        "service_requests": service_requests,
        "quotes": quotes,
        "matches": matches,
        "tasks": tasks,
        "shipment_documents": shipment_documents,
        "milestones": milestones,
        "messages": messages,
        "notifications": notifications,
        "audit_logs": [
            {
                "id": "audit-104-1",
                "shipment_id": "ship-xpt-104",
                "actor_role": "partner",
                "actor_id": "prov-tr-01",
                "actor_name": "Deccan Container Movers",
                "action": "task_completed",
                "detail": "Completed task 'Factory stuffing & container haulage to JNPT Gate-In'",
                "at": _now_iso(-12),
            },
            {
                "id": "audit-104-2",
                "shipment_id": "ship-xpt-104",
                "actor_role": "partner",
                "actor_id": "prov-cb-01",
                "actor_name": "Konkan Customs & CHA Services",
                "action": "milestone_updated",
                "detail": "Updated milestone to LEO Granted at JNPT Customs Shed",
                "at": _now_iso(-5),
            },
        ],
        "disruptions": [],
        "reverse_plans": [
            {
                "shipment_id": "ship-xpt-104",
                "planned_etd": shipments[0]["etd_cutoff"],
                "updated_at": _now_iso(-24),
            }
        ],
        "chat_logs": [],
    }


STORE: dict[str, list[dict[str, Any]]] = _build_seed_store()


def reset_seed_store() -> None:
    """Reset the in-memory store for deterministic testing."""
    global STORE
    STORE = _build_seed_store()


def _sb_insert(table: str, row: dict[str, Any]) -> bool:
    if supabase is None:
        return False
    try:
        supabase.table(table).insert(row).execute()
        return True
    except Exception as exc:
        if not _SUPABASE_WARNED["write"]:
            _SUPABASE_WARNED["write"] = True
            logger.debug("Supabase persistence unavailable (%s); continuing with local store.", type(exc).__name__)
        return False


def _sb_update(table: str, row_id: str, values: dict[str, Any]) -> bool:
    if supabase is None:
        return False
    try:
        supabase.table(table).update(values).eq("id", row_id).execute()
        return True
    except Exception as exc:
        if not _SUPABASE_WARNED["write"]:
            _SUPABASE_WARNED["write"] = True
            logger.debug("Supabase update unavailable (%s); continuing with local store.", type(exc).__name__)
        return False


def save_chat_log(user_id: str | None, prompt: str, response: str, cost_usd: float) -> bool:
    """Persist chat/event log to Supabase when available, always falling back locally."""
    entry = {
        "user_id": user_id or "anonymous",
        "prompt": str(prompt),
        "response": str(response),
        "cost_usd": float(cost_usd or 0),
        "created_at": _now_iso(),
    }
    STORE["chat_logs"].append(entry)
    try:
        with sqlite3.connect(_fallback_db_path()) as conn:
            conn.execute(
                "INSERT INTO chat_logs (user_id, prompt, response, cost_usd, created_at) VALUES (?, ?, ?, ?, ?)",
                (entry["user_id"], entry["prompt"], entry["response"], entry["cost_usd"], entry["created_at"]),
            )
            conn.commit()
    except Exception as exc:
        logger.debug("SQLite chat log write skipped (%s).", type(exc).__name__)

    if _sb_insert("chat_logs", {k: entry[k] for k in ("user_id", "prompt", "response", "cost_usd")}):
        return True
    return True


# --- Providers & Integrations ---

def list_providers(
    category: str | None = None,
    city: str | None = None,
    lane: str | None = None,
    cargo: str | None = None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    integrations_by_pid = {i["provider_id"]: i for i in STORE["provider_integrations"]}
    results: list[dict[str, Any]] = []
    for p in STORE["providers"]:
        if category and category != "all" and p["category"].lower() != category.lower():
            continue
        if city and city.lower() not in p["city"].lower():
            continue
        if lane:
            needle = lane.lower().replace("->", "→").strip()
            if not any(needle in tl.lower() or tl.lower().replace("→", "->") in needle for tl in p["trade_lanes"]):
                parts = [part.strip() for part in needle.split("→") if part.strip()]
                if not all(any(part in tl.lower() for tl in p["trade_lanes"]) for part in parts):
                    continue
        if cargo:
            c_needle = cargo.lower()
            if not any(c_needle in ct.lower() for ct in p["cargo_types"]):
                continue
        if query:
            q = query.lower()
            blob = f"{p['name']} {p['city']} {' '.join(p['trade_lanes'])} {' '.join(p['cargo_types'])}".lower()
            if q not in blob:
                continue
        enriched = deepcopy(p)
        integ = integrations_by_pid.get(p["id"])
        if integ:
            enriched["integration"] = deepcopy(integ)
        results.append(enriched)
    return results


def get_provider(provider_id: str) -> dict[str, Any] | None:
    for p in STORE["providers"]:
        if p["id"] == provider_id:
            return deepcopy(p)
    return None


def list_integrations() -> list[dict[str, Any]]:
    providers_by_id = {p["id"]: p for p in STORE["providers"]}
    out: list[dict[str, Any]] = []
    for integ in STORE["provider_integrations"]:
        item = deepcopy(integ)
        prov = providers_by_id.get(integ["provider_id"])
        item["provider_name"] = prov["name"] if prov else integ["provider_id"]
        item["category"] = prov["category"] if prov else "partner"
        out.append(item)
    return out


def get_integration_by_token(token: str) -> dict[str, Any] | None:
    for integ in STORE["provider_integrations"]:
        if integ.get("magic_token") == token:
            prov = get_provider(integ["provider_id"])
            res = deepcopy(integ)
            res["provider"] = prov
            return res
    return None


def touch_integration_sync(provider_id: str, mode: str | None = None) -> None:
    now = _now_iso()
    for integ in STORE["provider_integrations"]:
        if integ["provider_id"] == provider_id:
            integ["last_sync_at"] = now
            integ["status"] = "connected" if integ["integration_mode"] == "api_push" else "active"
            if mode:
                integ["integration_mode"] = mode
            _sb_update("provider_integrations", integ["id"], {"last_sync_at": now, "status": integ["status"]})
            break


def log_audit_event(
    shipment_id: str,
    actor_role: str,
    actor_id: str | None,
    actor_name: str,
    action: str,
    detail: str,
) -> dict[str, Any]:
    entry = {
        "id": f"audit-{uuid4().hex[:8]}",
        "shipment_id": shipment_id,
        "actor_role": actor_role,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "action": action,
        "detail": detail,
        "at": _now_iso(),
    }
    STORE["audit_logs"].append(entry)
    return deepcopy(entry)


def list_audit_logs(shipment_id: str | None = None, actor_id: str | None = None) -> list[dict[str, Any]]:
    rows = STORE["audit_logs"]
    if shipment_id:
        rows = [a for a in rows if a["shipment_id"] == shipment_id]
    if actor_id:
        rows = [a for a in rows if a.get("actor_id") == actor_id]
    return [deepcopy(a) for a in reversed(rows)]


def is_partner_assigned(shipment_id: str, provider_id: str | None) -> bool:
    """Return True if the partner has an assigned task or awarded quote on this shipment."""
    if not provider_id:
        return False
    ship = get_shipment(shipment_id)
    if ship and ship.get("selected_provider_id") == provider_id:
        return True
    return any(t["shipment_id"] == shipment_id and t["provider_id"] == provider_id for t in STORE["tasks"])


def list_shipments_for_partner(provider_id: str) -> list[dict[str, Any]]:
    return [deepcopy(s) for s in reversed(STORE["shipments"]) if is_partner_assigned(s["id"], provider_id)]


def update_document_access(doc_id: str, access_level: str, actor_name: str = "Exporter") -> dict[str, Any] | None:
    now = _now_iso()
    for d in STORE["shipment_documents"]:
        if d["id"] == doc_id:
            d["access_level"] = access_level
            event = {
                "action": "access_changed",
                "version": d["version"],
                "by": f"exporter ({actor_name})",
                "doc_type": d["doc_type"],
                "access_level": access_level,
                "at": now,
            }
            d.setdefault("audit_trail", []).append(event)
            _sb_update("shipment_documents", doc_id, {"access_level": access_level, "audit_trail": d["audit_trail"]})
            log_audit_event(
                d["shipment_id"],
                "exporter",
                None,
                actor_name,
                "document_access_changed",
                f"Changed {d['filename']} access to {access_level}",
            )
            return deepcopy(d)
    return None


# --- Shipments, RFQs, Quotes & Matches ---

def list_shipments() -> list[dict[str, Any]]:
    return [deepcopy(s) for s in reversed(STORE["shipments"])]


def get_shipment(shipment_id: str) -> dict[str, Any] | None:
    for s in STORE["shipments"]:
        if s["id"] == shipment_id or s["reference_code"] == shipment_id:
            return deepcopy(s)
    return None


def create_shipment(data: dict[str, Any]) -> dict[str, Any]:
    count = len(STORE["shipments"]) + 104
    dd_defaults = rules.get_detention_demurrage_defaults()
    etd_str = data.get("etd_cutoff") or _cutoff_str(48)
    etd_dt = parse_ist_datetime(etd_str) or (datetime.now(IST) + timedelta(hours=48))
    eta_str = data.get("eta_cutoff") or (etd_dt + timedelta(hours=120)).strftime("%Y-%m-%d %H:%M IST")
    vgm_str = data.get("vgm_cutoff") or _cutoff_str(30)
    vgm_dt = parse_ist_datetime(vgm_str) or (etd_dt - timedelta(hours=18))
    gate_in_str = data.get("gate_in_cutoff") or (vgm_dt - timedelta(hours=4)).strftime("%Y-%m-%d %H:%M IST")
    row = {
        "id": f"ship-{uuid4().hex[:8]}",
        "reference_code": data.get("reference_code") or f"XPT-2026-{count}",
        "exporter_name": data["exporter_name"],
        "origin_port": data["origin_port"],
        "destination_port": data["destination_port"],
        "cargo_type": data["cargo_type"],
        "container_count": data.get("container_count") or "1 x 40ft FCL",
        "status": "Pickup",
        "etd_cutoff": etd_str,
        "eta_cutoff": eta_str,
        "vgm_cutoff": vgm_str,
        "si_cutoff": data.get("si_cutoff") or _cutoff_str(24),
        "gate_in_cutoff": gate_in_str,
        "original_etd_cutoff": None,
        "original_eta_cutoff": None,
        "revised_etd_cutoff": None,
        "revised_eta_cutoff": None,
        "buyer_delay_note": None,
        "origin_free_days": int(data.get("origin_free_days") or dd_defaults.get("origin_free_days", 5)),
        "destination_free_days": int(data.get("destination_free_days") or dd_defaults.get("destination_free_days", 7)),
        "origin_daily_charge_estimate": data.get("origin_daily_charge_estimate"),
        "destination_daily_charge_estimate": data.get("destination_daily_charge_estimate"),
        "dd_currency": str(data.get("dd_currency") or dd_defaults.get("currency", "USD")).upper(),
        "tracking_token": uuid4().hex,
        "simulated_offset_hours": 0,
        "selected_provider_id": None,
        "selected_price": None,
        "selected_currency": None,
        "selected_transit_days": None,
        "created_at": _now_iso(),
    }
    STORE["shipments"].append(row)
    STORE.setdefault("reverse_plans", []).append({
        "shipment_id": row["id"],
        "planned_etd": etd_str,
        "updated_at": _now_iso(),
    })
    _sb_insert("shipments", {k: v for k, v in row.items() if k not in {
        "simulated_offset_hours", "eta_cutoff", "gate_in_cutoff",
        "original_etd_cutoff", "original_eta_cutoff", "revised_etd_cutoff", "revised_eta_cutoff",
        "buyer_delay_note", "origin_free_days", "destination_free_days",
        "origin_daily_charge_estimate", "destination_daily_charge_estimate", "dd_currency",
    }})
    add_milestone(
        row["id"],
        None,
        "Pickup",
        row["origin_port"],
        f"Shipment {row['reference_code']} initialized at {row['origin_port']} for {row['destination_port']}.",
        "portal",
    )
    add_message(
        row["id"],
        "system",
        "XportPRO Workspace",
        f"Workspace created for {row['reference_code']} ({row['cargo_type']}, {row['container_count']}).",
        False,
    )
    return deepcopy(row)


def update_shipment_status(shipment_id: str, status: str) -> dict[str, Any] | None:
    canonical = normalize_milestone_status(status)
    for s in STORE["shipments"]:
        if s["id"] == shipment_id:
            s["status"] = canonical
            _sb_update("shipments", s["id"], {"status": canonical})
            return deepcopy(s)
    return None


def list_service_requests(shipment_id: str | None = None) -> list[dict[str, Any]]:
    rows = STORE["service_requests"]
    if shipment_id:
        rows = [r for r in rows if r["shipment_id"] == shipment_id]
    return [deepcopy(r) for r in reversed(rows)]


def create_service_request(data: dict[str, Any]) -> dict[str, Any]:
    row = {
        "id": f"rfq-{uuid4().hex[:8]}",
        "shipment_id": data["shipment_id"],
        "category": data["category"],
        "origin_port": data["origin_port"],
        "destination_port": data["destination_port"],
        "cargo_type": data["cargo_type"],
        "notes": data.get("notes") or "",
        "status": "open",
        "created_at": _now_iso(),
    }
    STORE["service_requests"].append(row)
    _sb_insert("service_requests", row)
    return deepcopy(row)


def _enrich_quote(q: dict[str, Any], providers_by_id: dict[str, dict[str, Any]], shipments_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    item = deepcopy(q)
    prov = providers_by_id.get(q["provider_id"])
    item["provider_name"] = prov["name"] if prov else q["provider_id"]
    item["provider_category"] = prov["category"] if prov else "partner"
    item["provider_rating"] = prov["rating"] if prov else 4.5

    ship = shipments_by_id.get(q["shipment_id"])
    offset_h = int((ship or {}).get("simulated_offset_hours") or 0)
    effective_now = datetime.now(IST) + timedelta(hours=offset_h)

    exp_dt = parse_ist_datetime(q.get("expires_at"))
    if not exp_dt:
        created_dt = parse_ist_datetime(q.get("created_at")) or datetime.now(IST)
        exp_dt = created_dt + timedelta(days=int(q.get("validity_days") or 7))
    hours_rem = round((exp_dt - effective_now).total_seconds() / 3600.0, 2)
    if hours_rem <= 0:
        v_status = "expired"
    elif hours_rem < 48:
        v_status = "expiring_soon"
    else:
        v_status = "valid"

    item["expires_at"] = exp_dt.isoformat()
    item["expires_at_ist"] = exp_dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")
    item["hours_remaining"] = hours_rem
    item["validity_status"] = v_status
    item.setdefault("version", 1)
    item.setdefault("is_latest", True)
    return item


def list_quotes(
    shipment_id: str | None = None,
    service_request_id: str | None = None,
    include_history: bool = False,
) -> list[dict[str, Any]]:
    providers_by_id = {p["id"]: p for p in STORE["providers"]}
    shipments_by_id = {s["id"]: s for s in STORE["shipments"]}
    out: list[dict[str, Any]] = []
    for q in STORE["quotes"]:
        if shipment_id and q["shipment_id"] != shipment_id:
            continue
        if service_request_id and q.get("service_request_id") != service_request_id:
            continue
        if not include_history and q.get("is_latest", True) is False:
            continue
        out.append(_enrich_quote(q, providers_by_id, shipments_by_id))
    return out


def list_quote_history(shipment_id: str) -> list[dict[str, Any]]:
    return [q for q in list_quotes(shipment_id=shipment_id, include_history=True) if q.get("is_latest") is False]


def create_quote(data: dict[str, Any]) -> dict[str, Any]:
    now_iso = _now_iso()
    validity_days = int(data.get("validity_days") or 7)
    exp_iso = data.get("expires_at")
    if not exp_iso:
        exp_iso = (datetime.now(IST) + timedelta(days=validity_days)).isoformat()
    row = {
        "id": f"quote-{uuid4().hex[:8]}",
        "shipment_id": data["shipment_id"],
        "service_request_id": data.get("service_request_id"),
        "provider_id": data["provider_id"],
        "price": float(data["price"]),
        "currency": str(data.get("currency") or "USD").upper(),
        "transit_days": int(data["transit_days"]),
        "validity_days": validity_days,
        "expires_at": exp_iso,
        "version": int(data.get("version") or 1),
        "is_latest": True,
        "superseded_by": None,
        "previous_quote_id": data.get("previous_quote_id"),
        "price_diff_amount": data.get("price_diff_amount"),
        "price_diff_percent": data.get("price_diff_percent"),
        "pending_exporter_approval": bool(data.get("pending_exporter_approval", False)),
        "notes": data.get("notes") or "",
        "selected": False,
        "created_at": now_iso,
    }
    STORE["quotes"].append(row)
    _sb_insert("quotes", {k: v for k, v in row.items() if k in {
        "id", "shipment_id", "service_request_id", "provider_id", "price",
        "currency", "transit_days", "validity_days", "notes", "selected", "created_at",
    }})
    prov = get_provider(row["provider_id"])
    prov_name = prov["name"] if prov else row["provider_id"]
    add_message(
        row["shipment_id"],
        "partner",
        prov_name,
        f"Submitted quote v{row['version']}: {row['currency']} {row['price']:,.0f} · {row['transit_days']} days transit (valid {row['validity_days']}d).",
        False,
        sender_id=row["provider_id"],
    )
    return next(q for q in list_quotes(shipment_id=row["shipment_id"], include_history=True) if q["id"] == row["id"])


def select_quote(quote_id: str) -> dict[str, Any] | None:
    target = None
    for q in STORE["quotes"]:
        if q["id"] == quote_id:
            target = q
            break
    if not target:
        return None

    enriched = next(
        (q for q in list_quotes(shipment_id=target["shipment_id"], include_history=True) if q["id"] == quote_id),
        None,
    )
    if enriched and enriched.get("validity_status") == "expired":
        raise ValueError(
            f"Cannot select expired quote {quote_id} (expired {abs(enriched['hours_remaining']):.1f}h ago)."
        )
    if target.get("is_latest") is False:
        raise ValueError("Cannot select a superseded quote version; select the latest quote version instead.")

    for q in STORE["quotes"]:
        if q["shipment_id"] == target["shipment_id"]:
            q["selected"] = q["id"] == quote_id
            if q["id"] == quote_id:
                q["pending_exporter_approval"] = False
            _sb_update("quotes", q["id"], {"selected": q["selected"]})

    for s in STORE["shipments"]:
        if s["id"] == target["shipment_id"]:
            s["selected_provider_id"] = target["provider_id"]
            s["selected_price"] = target["price"]
            s["selected_currency"] = target["currency"]
            s["selected_transit_days"] = target["transit_days"]
            _sb_update(
                "shipments",
                s["id"],
                {
                    "selected_provider_id": target["provider_id"],
                    "selected_price": target["price"],
                    "selected_currency": target["currency"],
                    "selected_transit_days": target["transit_days"],
                },
            )
            break

    if target.get("service_request_id"):
        for r in STORE["service_requests"]:
            if r["id"] == target["service_request_id"]:
                r["status"] = "awarded"
                _sb_update("service_requests", r["id"], {"status": "awarded"})

    prov = get_provider(target["provider_id"])
    prov_name = prov["name"] if prov else target["provider_id"]
    task = create_task(
        {
            "shipment_id": target["shipment_id"],
            "provider_id": target["provider_id"],
            "title": f"Execute awarded quote ({target['currency']} {target['price']:,.0f} · {target['transit_days']}d transit)",
            "owner_role": "partner",
        }
    )
    add_message(
        target["shipment_id"],
        "system",
        "Quote Awarded",
        f"Selected {prov_name} at {target['currency']} {target['price']:,.0f} ({target['transit_days']} days transit).",
        False,
    )
    log_audit_event(
        target["shipment_id"],
        "exporter",
        None,
        "Exporter",
        "quote_selected",
        f"Awarded quote to {prov_name} ({target['currency']} {target['price']:,.0f}, {target['transit_days']}d)",
    )
    selected_quote = next(q for q in list_quotes(target["shipment_id"]) if q["id"] == quote_id)
    return {
        "quote": selected_quote,
        "task": task,
        "shipment": get_shipment(target["shipment_id"]),
    }


def apply_quote_rate_change(
    quote_id: str,
    new_price: float,
    actor_role: str = "exporter",
    actor_id: str | None = None,
    actor_name: str = "Exporter",
    notes: str = "",
) -> dict[str, Any] | None:
    """Record a rate change by archiving old quote version, creating v(n+1), and alerting exporter."""
    old = next((q for q in STORE["quotes"] if q["id"] == quote_id), None)
    if not old:
        return None

    new_id = f"quote-{uuid4().hex[:8]}"
    old_price = float(old["price"])
    diff_amt = round(float(new_price) - old_price, 2)
    diff_pct = round((diff_amt / old_price) * 100.0, 2) if old_price > 0 else 0.0
    was_selected = bool(old.get("selected"))

    old["is_latest"] = False
    old["superseded_by"] = new_id

    prov = get_provider(old["provider_id"])
    prov_name = prov["name"] if prov else old["provider_id"]
    next_ver = int(old.get("version") or 1) + 1
    diff_sign = "+" if diff_amt >= 0 else ""

    new_row = {
        "id": new_id,
        "shipment_id": old["shipment_id"],
        "service_request_id": old.get("service_request_id"),
        "provider_id": old["provider_id"],
        "price": float(new_price),
        "currency": old["currency"],
        "transit_days": int(old["transit_days"]),
        "validity_days": int(old.get("validity_days") or 7),
        "expires_at": old.get("expires_at"),
        "version": next_ver,
        "is_latest": True,
        "superseded_by": None,
        "previous_quote_id": old["id"],
        "price_diff_amount": diff_amt,
        "price_diff_percent": diff_pct,
        "pending_exporter_approval": was_selected,
        "notes": notes or f"Revised rate v{next_ver} (was {old['currency']} {old_price:,.0f}, {diff_sign}{diff_pct:.1f}%). {old.get('notes', '')}".strip(),
        "selected": False,
        "created_at": _now_iso(),
    }
    STORE["quotes"].append(new_row)

    # Never mutate shipment selected_price silently if old quote was already selected.
    severity = "critical" if was_selected else "warning"
    title = (
        f"Awarded Quote Rate Changed · {prov_name}"
        if was_selected
        else f"Rate Change Alert · {prov_name}"
    )
    alert_msg = (
        f"{prov_name} quote revised from {old['currency']} {old_price:,.0f} to {old['currency']} {new_price:,.0f} "
        f"({diff_sign}{diff_amt:,.0f} / {diff_sign}{diff_pct:.1f}%)."
        + (" Original awarded rate remains locked until Exporter confirms new version." if was_selected else "")
    )
    notif = create_notification(old["shipment_id"], "rate_change", severity, title, alert_msg)
    add_message(old["shipment_id"], actor_role, actor_name, f"[Rate Change v{next_ver}] {alert_msg}", False, sender_id=actor_id)
    log_audit_event(old["shipment_id"], actor_role, actor_id, actor_name, "quote_rate_changed", alert_msg)

    enriched_new = next(q for q in list_quotes(shipment_id=old["shipment_id"], include_history=True) if q["id"] == new_id)
    return {
        "previous_quote": deepcopy(old),
        "new_quote": enriched_new,
        "was_selected": was_selected,
        "notification": notif,
        "price_diff_amount": diff_amt,
        "price_diff_percent": diff_pct,
    }


def save_matches(shipment_id: str, service_request_id: str | None, ranked_matches: list[dict[str, Any]], model: str) -> list[dict[str, Any]]:
    saved: list[dict[str, Any]] = []
    for item in ranked_matches:
        row = {
            "id": f"match-{uuid4().hex[:8]}",
            "shipment_id": shipment_id,
            "service_request_id": service_request_id,
            "provider_id": item["provider_id"],
            "rank": item["rank"],
            "score": item["score"],
            "score_breakdown": item.get("score_breakdown"),
            "reason": item["reason"],
            "confidence": item["confidence"],
            "model": model,
            "created_at": _now_iso(),
        }
        STORE["matches"].append(row)
        _sb_insert("matches", {k: v for k, v in row.items() if k != "score_breakdown"})
        saved.append(deepcopy(row))
    if service_request_id:
        for req in STORE["service_requests"]:
            if req["id"] == service_request_id:
                req["status"] = "matched"
                _sb_update("service_requests", req["id"], {"status": "matched"})
    return saved


def list_matches(shipment_id: str | None = None) -> list[dict[str, Any]]:
    providers_by_id = {p["id"]: p for p in STORE["providers"]}
    rows = STORE["matches"]
    if shipment_id:
        rows = [m for m in rows if m["shipment_id"] == shipment_id]
    out: list[dict[str, Any]] = []
    for m in rows:
        item = deepcopy(m)
        if m["provider_id"] in providers_by_id:
            item["provider"] = deepcopy(providers_by_id[m["provider_id"]])
        out.append(item)
    return out


# --- Tasks ---

def list_tasks(shipment_id: str | None = None, provider_id: str | None = None) -> list[dict[str, Any]]:
    providers_by_id = {p["id"]: p for p in STORE["providers"]}
    shipments_by_id = {s["id"]: s for s in STORE["shipments"]}
    out: list[dict[str, Any]] = []
    for t in STORE["tasks"]:
        if shipment_id and t["shipment_id"] != shipment_id:
            continue
        if provider_id and t["provider_id"] != provider_id:
            continue
        item = deepcopy(t)
        prov = providers_by_id.get(t["provider_id"])
        ship = shipments_by_id.get(t["shipment_id"])
        item["provider_name"] = prov["name"] if prov else t["provider_id"]
        item["provider_category"] = prov["category"] if prov else "partner"
        item["shipment_ref"] = ship["reference_code"] if ship else t["shipment_id"]
        out.append(item)
    return out


def create_task(data: dict[str, Any]) -> dict[str, Any]:
    now = _now_iso()
    row = {
        "id": f"task-{uuid4().hex[:8]}",
        "shipment_id": data["shipment_id"],
        "provider_id": data["provider_id"],
        "title": data["title"],
        "owner_role": data.get("owner_role") or "partner",
        "status": "assigned",
        "due_at": data.get("due_at") or "2026-12-18 18:00 IST",
        "plan_step_key": data.get("plan_step_key"),
        "created_at": now,
        "updated_at": now,
    }
    STORE["tasks"].append(row)
    _sb_insert("tasks", {k: v for k, v in row.items() if k != "plan_step_key"})
    prov = get_provider(row["provider_id"])
    prov_name = prov["name"] if prov else row["provider_id"]
    add_message(
        row["shipment_id"],
        "system",
        "Task Allocation",
        f"Task assigned to {prov_name}: '{row['title']}' (due {row['due_at']}).",
        False,
    )
    return list_tasks(shipment_id=row["shipment_id"])[-1]


def update_task(task_id: str, status: str) -> dict[str, Any] | None:
    now = _now_iso()
    for t in STORE["tasks"]:
        if t["id"] == task_id:
            t["status"] = status
            t["updated_at"] = now
            _sb_update("tasks", task_id, {"status": status, "updated_at": now})
            prov = get_provider(t["provider_id"])
            prov_name = prov["name"] if prov else t["provider_id"]
            add_message(
                t["shipment_id"],
                "partner",
                prov_name,
                f"Task '{t['title']}' marked as {status.replace('_', ' ')}.",
                False,
            )
            log_audit_event(
                t["shipment_id"],
                "partner",
                t["provider_id"],
                prov_name,
                f"task_{status}",
                f"Task '{t['title']}' marked as {status}",
            )
            reconcile_shipment_alerts(t["shipment_id"])
            tasks_for_ship = list_tasks(shipment_id=t["shipment_id"])
            return next(x for x in tasks_for_ship if x["id"] == task_id)
    return None


# --- Documents (versioned + access control + audit trail) ---

def list_documents(shipment_id: str | None = None) -> list[dict[str, Any]]:
    rows = STORE["shipment_documents"]
    if shipment_id:
        rows = [d for d in rows if d["shipment_id"] == shipment_id]
    return [deepcopy(d) for d in reversed(rows)]


def add_document_version(data: dict[str, Any]) -> dict[str, Any]:
    shipment_id = data["shipment_id"]
    doc_type = data["doc_type"]
    existing_docs = [
        d for d in STORE["shipment_documents"]
        if d["shipment_id"] == shipment_id and d["doc_type"] == doc_type
    ]
    next_version = (max(d["version"] for d in existing_docs) + 1) if existing_docs else 1
    prior_trail = deepcopy(existing_docs[-1].get("audit_trail", [])) if existing_docs else []
    now = _now_iso()
    role = data.get("uploaded_by_role") or "exporter"
    actor_label = data.get("uploaded_by_name") or ("Exporter" if role == "exporter" else "Logistics Stakeholder")
    audit_event = {
        "action": "uploaded" if next_version == 1 else "updated",
        "version": next_version,
        "by": f"{role} ({actor_label})",
        "doc_type": doc_type,
        "access_level": data.get("access_level") or "shared_with_assigned_partners",
        "at": now,
    }
    row = {
        "id": f"doc-{uuid4().hex[:8]}",
        "shipment_id": shipment_id,
        "doc_type": doc_type,
        "filename": data["filename"],
        "version": next_version,
        "uploaded_by_role": role,
        "access_level": data.get("access_level") or "shared_with_assigned_partners",
        "content_summary": data.get("content_summary") or "",
        "metadata": data.get("metadata") or {},
        "audit_trail": prior_trail + [audit_event],
        "created_at": now,
    }
    STORE["shipment_documents"].append(row)
    _sb_insert("shipment_documents", {k: v for k, v in row.items() if k != "metadata"})
    add_message(
        shipment_id,
        role if role in {"exporter", "partner"} else "system",
        actor_label,
        f"Uploaded {doc_type.replace('_', ' ')} v{next_version}: {row['filename']}.",
        False,
    )
    if role == "partner":
        log_audit_event(
            shipment_id,
            "partner",
            data.get("uploaded_by_id"),
            actor_label,
            "document_uploaded",
            f"Uploaded {doc_type} v{next_version}: {row['filename']}",
        )
    reconcile_shipment_alerts(shipment_id)
    return deepcopy(row)


# --- Milestones ---

def list_milestones(shipment_id: str | None = None) -> list[dict[str, Any]]:
    providers_by_id = {p["id"]: p for p in STORE["providers"]}
    rows = STORE["milestones"]
    if shipment_id:
        rows = [m for m in rows if m["shipment_id"] == shipment_id]
    out: list[dict[str, Any]] = []
    for m in rows:
        item = deepcopy(m)
        prov = providers_by_id.get(m.get("provider_id") or "")
        item["provider_name"] = prov["name"] if prov else "XportPRO Workspace"
        out.append(item)
    return out


def add_milestone(
    shipment_id: str,
    provider_id: str | None,
    status: str,
    location: str,
    note: str,
    source: str = "portal",
) -> dict[str, Any]:
    canonical_status = normalize_milestone_status(status)
    row = {
        "id": f"ms-{uuid4().hex[:8]}",
        "shipment_id": shipment_id,
        "provider_id": provider_id,
        "status": canonical_status,
        "location": location,
        "note": note,
        "source": source,
        "created_at": _now_iso(),
    }
    STORE["milestones"].append(row)
    _sb_insert("milestones", row)
    update_shipment_status(shipment_id, canonical_status)
    if provider_id:
        touch_integration_sync(provider_id, source if source in {"api_push", "csv_import", "magic_link"} else None)
        prov = get_provider(provider_id)
        prov_name = prov["name"] if prov else provider_id
        log_audit_event(
            shipment_id,
            "partner",
            provider_id,
            prov_name,
            "milestone_updated",
            f"Updated milestone to {canonical_status} at {location} ({source})",
        )
    reconcile_shipment_alerts(shipment_id)
    if canonical_status in {"Gate-In", "Arrived"}:
        evaluate_detention_alerts(shipment_id)
    return list_milestones(shipment_id)[-1]


# --- Messages ---

def list_messages(shipment_id: str | None = None) -> list[dict[str, Any]]:
    rows = STORE["messages"]
    if shipment_id:
        rows = [m for m in rows if m["shipment_id"] == shipment_id]
    ordered = sorted(rows, key=lambda m: m.get("created_at") or "")
    return [deepcopy(m) for m in ordered]


def add_message(
    shipment_id: str,
    sender_role: str,
    sender_name: str,
    body: str,
    is_query: bool = False,
    sender_id: str | None = None,
) -> dict[str, Any]:
    row = {
        "id": f"msg-{uuid4().hex[:8]}",
        "shipment_id": shipment_id,
        "sender_role": sender_role,
        "sender_name": sender_name,
        "body": body,
        "is_query": bool(is_query),
        "created_at": _now_iso(),
    }
    STORE["messages"].append(row)
    _sb_insert("messages", row)
    if sender_role == "partner":
        log_audit_event(
            shipment_id,
            "partner",
            sender_id,
            sender_name,
            "partner_query" if is_query else "partner_message",
            body[:140],
        )
    return deepcopy(row)


# --- Notifications & Exception Triggers ---

def list_notifications(shipment_id: str | None = None) -> list[dict[str, Any]]:
    rows = STORE["notifications"]
    if shipment_id:
        rows = [n for n in rows if n["shipment_id"] == shipment_id]
    return [deepcopy(n) for n in reversed(rows)]


def create_notification(
    shipment_id: str,
    trigger_type: str,
    severity: str,
    title: str,
    message: str,
) -> dict[str, Any]:
    row = {
        "id": f"notif-{uuid4().hex[:8]}",
        "shipment_id": shipment_id,
        "trigger_type": trigger_type,
        "severity": severity,
        "title": title,
        "message": message,
        "acknowledged": False,
        "created_at": _now_iso(),
    }
    STORE["notifications"].append(row)
    _sb_insert("notifications", row)
    return deepcopy(row)


def acknowledge_notification(notification_id: str) -> dict[str, Any] | None:
    for n in STORE["notifications"]:
        if n["id"] == notification_id:
            n["acknowledged"] = True
            _sb_update("notifications", notification_id, {"acknowledged": True})
            return deepcopy(n)
    return None


def reconcile_shipment_alerts(shipment_id: str) -> None:
    """Auto-clear alerts whose underlying cut-off, document, or task cause is resolved."""
    shipment = get_shipment(shipment_id)
    dest = shipment.get("destination_port") if shipment else None
    seq = get_milestone_sequence()
    docs_present = {d["doc_type"] for d in list_documents(shipment_id)}
    required_docs = set(rules.get_required_docs_for_destination(dest))
    milestones_done = {m["status"] for m in list_milestones(shipment_id)}
    vgm_idx = seq.index("VGM Done") if "VGM Done" in seq else -1
    vgm_done = "VGM Done" in milestones_done or (
        vgm_idx >= 0 and any(seq.index(s) >= vgm_idx for s in milestones_done if s in seq)
    )
    has_unacked_tasks = any(t["status"] == "assigned" for t in list_tasks(shipment_id))

    for n in STORE["notifications"]:
        if n["shipment_id"] != shipment_id or n["acknowledged"]:
            continue
        t_type = n["trigger_type"]
        title_l = n["title"].lower()
        resolved = False
        if t_type == "missing_doc" and required_docs.issubset(docs_present):
            resolved = True
        elif t_type in {"cutoff_approaching", "cutoff_missed"}:
            if "si" in title_l and "shipping_instructions" in docs_present:
                resolved = True
            elif "vgm" in title_l and vgm_done and "si" not in title_l:
                resolved = True
        elif t_type == "unacknowledged_task" and not has_unacked_tasks:
            resolved = True

        if resolved:
            n["acknowledged"] = True
            _sb_update("notifications", n["id"], {"acknowledged": True})


def evaluate_shipment_exceptions(shipment_id: str) -> list[dict[str, Any]]:
    """Auto-check future/passed cut-offs with pending requirements, missing docs, and unacked tasks."""
    reconcile_shipment_alerts(shipment_id)
    created: list[dict[str, Any]] = []
    shipment = get_shipment(shipment_id)
    dest = shipment.get("destination_port") if shipment else None
    seq = get_milestone_sequence()
    amber_h, _red_h = rules.get_cutoff_thresholds()
    docs = list_documents(shipment_id)
    present_types = {d["doc_type"] for d in docs}
    required = set(rules.get_required_docs_for_destination(dest))
    missing = sorted(required - present_types)

    milestones_done = {m["status"] for m in list_milestones(shipment_id)}
    vgm_idx = seq.index("VGM Done") if "VGM Done" in seq else -1
    vgm_done = "VGM Done" in milestones_done or (
        vgm_idx >= 0 and any(seq.index(s) >= vgm_idx for s in milestones_done if s in seq)
    )

    existing_active = {
        (n["trigger_type"], n["title"])
        for n in STORE["notifications"]
        if n["shipment_id"] == shipment_id and not n["acknowledged"]
    }

    now = datetime.now(IST)
    if shipment:
        cutoff_checks = [
            ("SI", shipment.get("si_cutoff"), "shipping_instructions" not in present_types, "Shipping Instructions (SI) document is still pending."),
            ("VGM", shipment.get("vgm_cutoff"), not vgm_done, "VGM Done milestone is still pending."),
        ]
        for label, cutoff_raw, is_pending, detail in cutoff_checks:
            if not is_pending:
                continue
            dt = parse_ist_datetime(cutoff_raw)
            if not dt:
                continue
            hours_left = (dt - now).total_seconds() / 3600.0
            if hours_left <= 0:
                trig, sev = "cutoff_missed", "critical"
                title = f"{label} Cut-off Missed"
                msg = f"{label} cut-off ({cutoff_raw}) has passed and {detail.lower()}"
            elif hours_left <= amber_h:
                trig, sev = "cutoff_approaching", "warning"
                title = f"{label} Cut-off Approaching ({int(max(1, round(hours_left)))}h left)"
                msg = f"{detail} Cut-off is {cutoff_raw}."
            else:
                continue
            if (trig, title) not in existing_active:
                created.append(create_notification(shipment_id, trig, sev, title, msg))

    if missing and ("missing_doc", "Missing required export documents") not in existing_active:
        created.append(
            create_notification(
                shipment_id,
                "missing_doc",
                "warning",
                "Missing required export documents",
                f"Missing {', '.join(m.replace('_', ' ') for m in missing)} before customs/SI cut-off.",
            )
        )
    unacked = [t for t in list_tasks(shipment_id) if t["status"] == "assigned"]
    if unacked and ("unacknowledged_task", "Unacknowledged stakeholder task") not in existing_active:
        created.append(
            create_notification(
                shipment_id,
                "unacknowledged_task",
                "critical",
                "Unacknowledged stakeholder task",
                f"{len(unacked)} task(s) still awaiting stakeholder acknowledgment (e.g., {unacked[0]['title']}).",
            )
        )
    return created


# --- Task 2, 4, 5, 6: Health Engine, Auto-Escalation, Buyer Link & Impact ---

def get_shipment_by_tracking_token(token: str) -> dict[str, Any] | None:
    for s in STORE["shipments"]:
        if s.get("tracking_token") == token:
            return deepcopy(s)
    return None


def advance_shipment_clock(shipment_id: str, hours: int) -> dict[str, Any] | None:
    """Demo helper: advance virtual clock for a shipment so cut-offs, D&D & task ages escalate."""
    for s in STORE["shipments"]:
        if s["id"] == shipment_id:
            s["simulated_offset_hours"] = int(s.get("simulated_offset_hours") or 0) + int(hours)
            evaluate_shipment_exceptions(shipment_id)
            evaluate_detention_alerts(shipment_id)
            log_audit_event(
                shipment_id,
                "system",
                None,
                "Demo Clock",
                "simulated_time_passed",
                f"Simulated +{hours}h time advance (total offset +{s['simulated_offset_hours']}h).",
            )
            return deepcopy(s)
    return None


def compute_shipment_health(shipment_id: str) -> dict[str, Any] | None:
    """Compute shipment health score (0-100), status (green/amber/red), causes, and next cut-off."""
    shipment = get_shipment(shipment_id)
    if not shipment:
        return None

    offset_h = int(shipment.get("simulated_offset_hours") or 0)
    effective_now = datetime.now(IST) + timedelta(hours=offset_h)
    docs = list_documents(shipment_id)
    present_docs = {d["doc_type"] for d in docs}
    tasks = list_tasks(shipment_id)
    milestones = list_milestones(shipment_id)
    milestones_done = {m["status"] for m in milestones}

    seq = get_milestone_sequence()
    amber_h, red_h = rules.get_cutoff_thresholds()

    def _reached(stage: str) -> bool:
        if stage not in seq:
            return False
        target_idx = seq.index(stage)
        return any(
            seq.index(ms) >= target_idx
            for ms in milestones_done
            if ms in seq
        )

    causes: list[dict[str, Any]] = []
    next_cutoff: dict[str, Any] | None = None

    # 1. Cut-off time left (configurable <amber_h and <red_h or passed)
    cutoff_defs = [
        ("SI Cut-off", shipment.get("si_cutoff"), "shipping_instructions" not in present_docs, "exporter", "Request document", "shipping_instructions"),
        ("VGM Cut-off", shipment.get("vgm_cutoff"), not _reached("VGM Done"), "partner", "Nudge stakeholder", None),
        ("ETD Sailing", shipment.get("etd_cutoff"), not _reached("Sailed"), "partner", "Nudge stakeholder", None),
    ]
    for label, raw_val, pending, owner, action, doc_type in cutoff_defs:
        dt = parse_ist_datetime(raw_val)
        if not dt:
            continue
        secs_left = (dt - effective_now).total_seconds()
        hours_left = secs_left / 3600.0
        if pending and (next_cutoff is None or secs_left < next_cutoff["seconds_remaining"]):
            next_cutoff = {
                "label": label,
                "cutoff_at": dt.isoformat(),
                "display_cutoff": raw_val,
                "seconds_remaining": int(round(secs_left)),
            }
        if not pending:
            continue
        if hours_left <= 0:
            causes.append({
                "text": f"{label} passed {abs(hours_left):.1f}h ago while requirement is still pending.",
                "severity": "red",
                "owner": owner,
                "suggested_action": action,
                "action_type": "request_doc" if doc_type else "nudge",
                "doc_type": doc_type,
            })
        elif hours_left < red_h:
            causes.append({
                "text": f"{label} in {hours_left:.1f}h (<{int(red_h)}h critical window).",
                "severity": "red",
                "owner": owner,
                "suggested_action": action,
                "action_type": "request_doc" if doc_type else "nudge",
                "doc_type": doc_type,
            })
        elif hours_left < amber_h:
            causes.append({
                "text": f"{label} approaching in {hours_left:.1f}h (<{int(amber_h)}h window).",
                "severity": "amber",
                "owner": owner,
                "suggested_action": action,
                "action_type": "request_doc" if doc_type else "nudge",
                "doc_type": doc_type,
            })

    # 2. Missing required documents before cut-off (driven by rules.json)
    doc_owners_catalog = {
        "shipping_instructions": ("exporter", "Shipping Instructions (SI)"),
        "shipping_bill": ("partner", "Shipping Bill"),
        "invoice": ("exporter", "Commercial Invoice"),
        "packing_list": ("exporter", "Packing List"),
        "certificate_of_origin": ("exporter", "Certificate of Origin"),
        "eur1_certificate": ("exporter", "EUR.1 Movement Certificate"),
        "isf_filing": ("partner", "Importer Security Filing (ISF)"),
    }
    urgent_window = next_cutoff is not None and next_cutoff["seconds_remaining"] < red_h * 3600
    for doc_key in rules.get_required_docs_for_destination(shipment.get("destination_port")):
        owner, label = doc_owners_catalog.get(doc_key, ("exporter", doc_key.replace("_", " ").title()))
        if doc_key not in present_docs:
            causes.append({
                "text": f"Missing required document before cut-off: {label}.",
                "severity": "red" if urgent_window else "amber",
                "owner": owner,
                "suggested_action": "Request document",
                "action_type": "request_doc",
                "doc_type": doc_key,
            })

    # 3. Task unacknowledged > 6 hours
    for t in tasks:
        if t["status"] == "assigned":
            created_dt = parse_ist_datetime(t.get("created_at"))
            age_hours = ((effective_now - created_dt).total_seconds() / 3600.0) if created_dt else 0.0
            if age_hours > 6:
                causes.append({
                    "text": f"Task '{t['title']}' unacknowledged by {t['provider_name']} for {age_hours:.1f}h (>6h).",
                    "severity": "red" if age_hours > 12 else "amber",
                    "owner": "partner",
                    "suggested_action": "Nudge stakeholder",
                    "action_type": "nudge",
                    "task_id": t["id"],
                    "provider_id": t["provider_id"],
                })

    # 4. Milestone overdue against expected time
    if not _reached("Arrived"):
        latest_ms = milestones[-1] if milestones else None
        latest_dt = parse_ist_datetime(latest_ms.get("created_at")) if latest_ms else None
        stage_age_h = ((effective_now - latest_dt).total_seconds() / 3600.0) if latest_dt else 0.0
        etd_dt = parse_ist_datetime(shipment.get("etd_cutoff"))
        if etd_dt and effective_now > etd_dt and not _reached("Sailed"):
            causes.append({
                "text": "Milestone 'Sailed' overdue past ETD cut-off.",
                "severity": "red",
                "owner": "partner",
                "suggested_action": "Nudge stakeholder",
                "action_type": "nudge",
            })
        elif stage_age_h > 12:
            causes.append({
                "text": f"Milestone '{shipment['status']}' overdue (no progression for {stage_age_h:.1f}h).",
                "severity": "amber",
                "owner": "partner",
                "suggested_action": "Nudge stakeholder",
                "action_type": "nudge",
            })

    score = 100
    for c in causes:
        score -= 30 if c["severity"] == "red" else 15
    score = max(0, min(100, score))

    status = "green" if score >= 70 else ("amber" if score >= 40 else "red")
    return {
        "shipment_id": shipment_id,
        "status": status,
        "score": score,
        "causes": causes,
        "next_cutoff": next_cutoff,
        "simulated_offset_hours": offset_h,
    }


def escalate_shipment(shipment_id: str) -> dict[str, Any] | None:
    """Auto-escalate unresolved health causes: notify partner, post in thread, flag exporter, log audit."""
    health = compute_shipment_health(shipment_id)
    if not health:
        return None
    shipment = get_shipment(shipment_id)
    causes = health["causes"]
    if not causes:
        return {"escalated": False, "reason": "No unresolved health causes.", "health": health, "actions": []}

    top_summary = "; ".join(c["text"] for c in causes[:3])
    partner_tasks = [t for t in list_tasks(shipment_id) if t["status"] != "completed"]
    partner_name = partner_tasks[0]["provider_name"] if partner_tasks else "Assigned Logistics Stakeholder"
    partner_id = partner_tasks[0]["provider_id"] if partner_tasks else None

    # 1. Notify responsible stakeholder
    partner_notif = create_notification(
        shipment_id,
        "unacknowledged_task" if any("unacknowledged" in c["text"].lower() for c in causes) else "cutoff_approaching",
        "warning",
        f"Stakeholder Escalation · {partner_name}",
        f"Action required on {shipment['reference_code']}: {top_summary}",
    )
    audit_1 = log_audit_event(
        shipment_id,
        "system",
        partner_id,
        "Auto-Escalation",
        "escalation_partner_notified",
        f"Notified {partner_name} for {len(causes)} unresolved cause(s).",
    )

    # 2. Post escalation notice in shipment message thread
    thread_msg = add_message(
        shipment_id,
        "system",
        "Auto-Escalation Engine",
        f"[ESCALATION · {health['status'].upper()} {health['score']}/100] Unresolved issues flagged to {partner_name}: {top_summary}",
        False,
    )
    audit_2 = log_audit_event(
        shipment_id,
        "system",
        None,
        "Auto-Escalation",
        "escalation_thread_posted",
        f"Posted escalation update in shipment thread ({len(causes)} cause(s)).",
    )

    # 3. Flag exporter with high-severity notification
    exporter_notif = create_notification(
        shipment_id,
        "cutoff_missed" if any(c["severity"] == "red" for c in causes) else "cutoff_approaching",
        "critical",
        f"Exporter Action Required · {shipment['reference_code']} ({health['status'].upper()})",
        f"Health score dropped to {health['score']}/100. Escalated {len(causes)} unresolved cause(s).",
    )
    audit_3 = log_audit_event(
        shipment_id,
        "system",
        None,
        "Auto-Escalation",
        "escalation_exporter_flagged",
        f"Flagged exporter with critical alert (health score {health['score']}/100).",
    )

    return {
        "escalated": True,
        "health": health,
        "partner_notification": partner_notif,
        "exporter_notification": exporter_notif,
        "thread_message": thread_msg,
        "audit_events": [audit_1, audit_2, audit_3],
    }


def compute_impact_metrics() -> dict[str, Any]:
    """Compute demo impact metrics directly from live app state."""
    cutoffs_caught = sum(
        1 for n in STORE["notifications"]
        if n.get("trigger_type") in {"cutoff_approaching", "cutoff_missed"}
    )
    alerts_resolved = sum(1 for n in STORE["notifications"] if n.get("acknowledged"))
    messages_count = len(STORE["messages"])
    structured_updates_count = len(STORE["milestones"])
    documents_versioned = sum(1 for d in STORE["shipment_documents"] if int(d.get("version") or 1) > 1)
    return {
        "demo_data": True,
        "cutoffs_caught": cutoffs_caught,
        "alerts_resolved": alerts_resolved,
        "messages_count": messages_count,
        "structured_updates_count": structured_updates_count,
        "documents_versioned": documents_versioned,
    }


def format_ist_display(value: str | None) -> str:
    """Format an ISO or IST timestamp into clean human-readable IST."""
    if not value:
        return "-"
    dt = parse_ist_datetime(value)
    if not dt:
        return str(value)
    return dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def _build_export_sections(shipment_id: str, risk: dict[str, Any] | None = None) -> dict[str, Any] | None:
    shipment = get_shipment(shipment_id)
    if not shipment:
        return None
    return {
        "shipment": shipment,
        "milestones": list_milestones(shipment["id"]),
        "tasks": list_tasks(shipment["id"]),
        "documents": list_documents(shipment["id"]),
        "open_alerts": [n for n in list_notifications(shipment["id"]) if not n.get("acknowledged")],
        "risk": risk or {"status": "unknown", "score": 0, "causes": []},
        "audit_logs": list_audit_logs(shipment["id"]),
        "exported_at_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
    }


def build_shipment_export_csv(shipment_id: str, risk: dict[str, Any] | None = None) -> str | None:
    """Generate structured CSV summary containing shipment, milestones, tasks, docs, alerts, risk, and audit log."""
    import csv
    import io

    data = _build_export_sections(shipment_id, risk)
    if not data:
        return None
    s = data["shipment"]
    r = data["risk"]
    buf = io.StringIO()
    writer = csv.writer(buf)

    writer.writerow(["Section", "Item / Field", "Status / Role", "Time (IST)", "Details"])
    writer.writerow(["Shipment Details", s["reference_code"], s["status"], format_ist_display(s.get("created_at")), f"{s['exporter_name']} | {s['origin_port']} -> {s['destination_port']} | {s['cargo_type']} ({s['container_count']})"])
    writer.writerow(["Shipment Cut-offs", "SI / VGM / ETD", "Schedule", data["exported_at_ist"], f"SI: {s.get('si_cutoff') or '-'} | VGM: {s.get('vgm_cutoff') or '-'} | ETD: {s.get('etd_cutoff') or '-'}"])
    writer.writerow(["Risk Summary", f"Score {r.get('score', 0)}/100", str(r.get("status", "unknown")).upper(), data["exported_at_ist"], f"{len(r.get('causes') or [])} cause(s)"])
    for c in r.get("causes") or []:
        writer.writerow(["Risk Cause", c.get("id") or "cause", str(c.get("severity", "")).upper(), data["exported_at_ist"], f"{c.get('text')} | Action: {c.get('suggested_action')}"])

    for m in data["milestones"]:
        writer.writerow(["Milestones", m["status"], m.get("source") or "portal", format_ist_display(m.get("created_at")), f"{m.get('location', '')} - {m.get('note', '')}"])
    for t in data["tasks"]:
        writer.writerow(["Tasks", t["title"], t["status"], format_ist_display(t.get("due_at") or t.get("created_at")), f"Owner: {t.get('provider_name', t.get('provider_id'))}"])
    for d in data["documents"]:
        writer.writerow(["Documents", f"{d['filename']} ({d['doc_type']})", f"v{d.get('version', 1)} | {d.get('access_level', 'shared')}", format_ist_display(d.get("created_at")), d.get("content_summary") or ""])
    for a in data["open_alerts"]:
        writer.writerow(["Open Alerts", a["title"], str(a.get("severity", "")).upper(), format_ist_display(a.get("created_at")), a.get("message") or ""])
    for ev in data["audit_logs"]:
        writer.writerow(["Audit Log", ev.get("action") or "", f"{ev.get('actor_name', '')} ({ev.get('actor_role', '')})", format_ist_display(ev.get("at")), ev.get("detail") or ""])

    return buf.getvalue()


def _pdf_escape(text: str) -> str:
    ascii_text = text.encode("latin-1", "replace").decode("latin-1")
    return ascii_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_shipment_export_pdf(shipment_id: str, risk: dict[str, Any] | None = None) -> bytes | None:
    """Build a valid multi-page uncompressed PDF summary with plain searchable text."""
    data = _build_export_sections(shipment_id, risk)
    if not data:
        return None
    s = data["shipment"]
    r = data["risk"]

    lines: list[tuple[str, bool]] = [
        (f"XportPRO Shipment Summary - {s['reference_code']}", True),
        (f"Generated (IST): {data['exported_at_ist']}", False),
        ("", False),
        ("1. SHIPMENT DETAILS", True),
        (f"Exporter: {s['exporter_name']} | Route: {s['origin_port']} -> {s['destination_port']}", False),
        (f"Cargo: {s['cargo_type']} ({s['container_count']}) | Current Stage: {s['status']}", False),
        (f"Cut-offs (IST): SI={s.get('si_cutoff') or '-'} | VGM={s.get('vgm_cutoff') or '-'} | ETD={s.get('etd_cutoff') or '-'}", False),
        ("", False),
        ("2. RISK STATUS & CAUSES", True),
        (f"Risk Status: {str(r.get('status', 'unknown')).upper()} | Score: {r.get('score', 0)}/100", False),
    ]
    for c in r.get("causes") or []:
        lines.append((f"- [{str(c.get('severity', '')).upper()}] {c.get('text', '')}", False))
    if not (r.get("causes") or []):
        lines.append(("- No active risk causes detected.", False))

    lines.extend([("", False), ("3. MILESTONES (IST)", True)])
    for m in data["milestones"]:
        lines.append((f"- {m['status']} | {m.get('location', '')} | {format_ist_display(m.get('created_at'))} | {m.get('note', '')}", False))
    if not data["milestones"]:
        lines.append(("- No milestones recorded.", False))

    lines.extend([("", False), ("4. TASKS & STATUS", True)])
    for t in data["tasks"]:
        lines.append((f"- {t['title']} | {t['provider_name']} | Status: {t['status']} | Due: {format_ist_display(t.get('due_at'))}", False))
    if not data["tasks"]:
        lines.append(("- No tasks assigned.", False))

    lines.extend([("", False), ("5. DOCUMENTS (VERSION & ACCESS)", True)])
    for d in data["documents"]:
        lines.append((f"- {d['filename']} ({d['doc_type']}) | v{d.get('version', 1)} | Access: {d.get('access_level', 'shared')}", False))
    if not data["documents"]:
        lines.append(("- No documents uploaded.", False))

    lines.extend([("", False), ("6. OPEN ALERTS", True)])
    for a in data["open_alerts"]:
        lines.append((f"- [{str(a.get('severity', '')).upper()}] {a['title']}: {a.get('message', '')}", False))
    if not data["open_alerts"]:
        lines.append(("- No open alerts.", False))

    lines.extend([("", False), ("7. AUDIT LOG (IST)", True)])
    for ev in data["audit_logs"][-25:]:
        lines.append((f"- {format_ist_display(ev.get('at'))} | {ev.get('actor_name', '')} ({ev.get('action', '')}): {ev.get('detail', '')}", False))
    if not data["audit_logs"]:
        lines.append(("- No audit entries.", False))

    wrapped: list[tuple[str, bool]] = []
    for raw, bold in lines:
        if len(raw) <= 92:
            wrapped.append((raw, bold))
        else:
            cur = raw
            while len(cur) > 92:
                wrapped.append((cur[:92], bold))
                cur = "  " + cur[92:]
            wrapped.append((cur, bold))

    per_page = 46
    pages = [wrapped[i : i + per_page] for i in range(0, max(1, len(wrapped)), per_page)]

    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    }
    page_ids: list[int] = []
    next_id = 5
    for page_lines in pages:
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_ids.append(page_id)

        stream_cmds = ["BT", "/F2 12 Tf", "48 756 Td"]
        y_step = 15
        for idx, (text_line, is_bold) in enumerate(page_lines):
            font_ref = "/F2 10 Tf" if is_bold else "/F1 9 Tf"
            if idx > 0:
                stream_cmds.append(f"0 -{y_step} Td")
            stream_cmds.append(font_ref)
            stream_cmds.append(f"({_pdf_escape(text_line)}) Tj")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1", "replace")
        objects[content_id] = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    max_id = max(objects)
    for obj_id in range(1, max_id + 1):
        offsets[obj_id] = len(out)
        out.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        out.extend(objects[obj_id])
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {max_id + 1}\n0000000000 65535 f \n".encode("ascii"))
    for obj_id in range(1, max_id + 1):
        out.extend(f"{offsets[obj_id]:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {max_id + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


# --- Item 1: Disruption Playbook ---

def _shift_ist_str(raw_value: str | None, delay_hours: int, fallback_base: datetime | None = None) -> str:
    dt = parse_ist_datetime(raw_value)
    if not dt:
        dt = fallback_base or datetime.now(IST)
    shifted = dt.astimezone(IST) + timedelta(hours=int(delay_hours))
    return shifted.strftime("%Y-%m-%d %H:%M IST")


def _assigned_provider_ids(shipment_id: str) -> list[str]:
    pids: list[str] = []
    ship = get_shipment(shipment_id)
    if ship and ship.get("selected_provider_id"):
        pids.append(ship["selected_provider_id"])
    for t in STORE["tasks"]:
        if t["shipment_id"] == shipment_id and t.get("provider_id") and t["provider_id"] not in pids:
            pids.append(t["provider_id"])
    return pids


def list_disruptions(shipment_id: str) -> list[dict[str, Any]]:
    return [deepcopy(d) for d in reversed(STORE.get("disruptions", [])) if d["shipment_id"] == shipment_id]


def trigger_disruption_playbook(
    shipment_id: str,
    alert_type: str,
    delay_hours: int = 24,
    message: str = "",
    summary_text: str = "",
    summary_source: str = "rules",
) -> dict[str, Any] | None:
    """Execute rule-driven disruption playbook: shift schedule, notify partners, suggest backups."""
    from app.matcher import score_candidate

    target_ship = next((s for s in STORE["shipments"] if s["id"] == shipment_id), None)
    if not target_ship:
        return None

    template = rules.get_disruption_playbook_template(alert_type)
    label = template.get("label") or alert_type.replace("_", " ").title()
    delay_h = max(0, int(delay_hours))

    orig_etd = target_ship.get("original_etd_cutoff") or target_ship.get("etd_cutoff") or _cutoff_str(36)
    orig_etd_dt = parse_ist_datetime(orig_etd) or (datetime.now(IST) + timedelta(hours=36))
    orig_eta = target_ship.get("original_eta_cutoff") or target_ship.get("eta_cutoff") or (orig_etd_dt + timedelta(hours=120)).strftime("%Y-%m-%d %H:%M IST")
    orig_eta_dt = parse_ist_datetime(orig_eta) or (orig_etd_dt + timedelta(hours=120))

    rev_etd = _shift_ist_str(target_ship.get("etd_cutoff") or orig_etd, delay_h, orig_etd_dt)
    rev_eta = _shift_ist_str(target_ship.get("eta_cutoff") or orig_eta, delay_h, orig_eta_dt)

    orig_si = target_ship.get("si_cutoff") or _cutoff_str(8)
    orig_vgm = target_ship.get("vgm_cutoff") or _cutoff_str(14)
    orig_gate_in = target_ship.get("gate_in_cutoff") or _shift_ist_str(orig_vgm, -4)

    proposed_cutoffs = {
        "original_si": orig_si,
        "proposed_si": _shift_ist_str(orig_si, delay_h),
        "original_vgm": orig_vgm,
        "proposed_vgm": _shift_ist_str(orig_vgm, delay_h),
        "original_gate_in": orig_gate_in,
        "proposed_gate_in": _shift_ist_str(orig_gate_in, delay_h),
    }

    target_ship["original_etd_cutoff"] = orig_etd
    target_ship["original_eta_cutoff"] = orig_eta
    target_ship["revised_etd_cutoff"] = rev_etd
    target_ship["revised_eta_cutoff"] = rev_eta
    target_ship["etd_cutoff"] = rev_etd
    target_ship["eta_cutoff"] = rev_eta
    target_ship["buyer_delay_note"] = (
        f"Schedule advisory ({label}): +{delay_h}h delay. Revised ETD {rev_etd}, Revised ETA {rev_eta}."
    )

    actions = []
    for idx, act in enumerate(template.get("actions", []), start=1):
        actions.append({
            "id": act.get("id") or f"act-{idx}",
            "step": act["step"],
            "owner_role": act.get("owner_role", "partner"),
            "provider_category": act.get("provider_category", template.get("backup_category", "freight_forwarder")),
            "task_created": False,
        })

    # Rank up to 3 backup providers from directory using existing deterministic match scorer.
    assigned_ids = set(_assigned_provider_ids(shipment_id))
    backup_cat = template.get("backup_category", "freight_forwarder")
    all_provs = list_providers()
    pool = [p for p in all_provs if p["id"] not in assigned_ids] or all_provs
    cat_pool = [p for p in pool if p["category"] == backup_cat]
    candidates = cat_pool if len(cat_pool) >= 2 else pool
    scored_backups = [
        score_candidate(
            p,
            backup_cat,
            target_ship["origin_port"],
            target_ship["destination_port"],
            target_ship["cargo_type"],
        )
        for p in candidates
    ]
    scored_backups.sort(key=lambda item: (item["score"], item["provider"].get("rating", 0)), reverse=True)
    backup_suggestions = [
        {
            "provider_id": item["provider"]["id"],
            "provider_name": item["provider"]["name"],
            "category": item["provider"]["category"],
            "city": item["provider"]["city"],
            "score": item["score"],
            "rating": item["provider"]["rating"],
            "reason": item["reason"],
            "directory_suggestion": True,
        }
        for item in scored_backups[:3]
    ]

    detail_note = message.strip() or f"{label} reported (+{delay_h}h). Revised ETD {rev_etd}."
    plain_summary = summary_text or (
        f"{label} adds +{delay_h}h delay (ETD {orig_etd} -> {rev_etd}). "
        f"Proposed SI/VGM/Gate-In cut-offs shifted by +{delay_h}h for confirmation; assigned stakeholders notified."
    )

    pb_id = f"pb-{uuid4().hex[:8]}"
    playbook = {
        "id": pb_id,
        "shipment_id": shipment_id,
        "alert_type": alert_type,
        "label": label,
        "delay_hours": delay_h,
        "message": detail_note,
        "summary": plain_summary,
        "summary_source": summary_source,
        "original_etd": orig_etd,
        "revised_etd": rev_etd,
        "original_eta": orig_eta,
        "revised_eta": rev_eta,
        "proposed_cutoffs": proposed_cutoffs,
        "cutoffs_confirmed": False,
        "actions": actions,
        "backup_suggestions": backup_suggestions,
        "resolved": False,
        "created_at": _now_iso(),
    }
    STORE.setdefault("disruptions", []).append(playbook)

    # Create primary shipment alert + partner notifications + thread message + audit event.
    trig_mapped = alert_type if alert_type in {"vessel_delay", "customs_hold"} else "vessel_delay"
    create_notification(
        shipment_id,
        trig_mapped,
        "critical",
        f"Disruption Playbook: {label} (+{delay_h}h)",
        f"{detail_note} Proposed SI/VGM/Gate-In shifted +{delay_h}h.",
    )
    notified_names: list[str] = []
    for pid in assigned_ids:
        prov = get_provider(pid)
        pname = prov["name"] if prov else pid
        notified_names.append(pname)
        create_notification(
            shipment_id,
            trig_mapped,
            "warning",
            f"Stakeholder Advisory · {pname}",
            f"{label} (+{delay_h}h) on {target_ship['reference_code']}: Revised ETD {rev_etd}. {detail_note}",
        )
    playbook["notified_partners"] = notified_names

    add_message(
        shipment_id,
        "system",
        "Disruption Playbook",
        f"[{label.upper()} · +{delay_h}h] ETD shifted {orig_etd} -> {rev_etd}. Notified {len(notified_names)} assigned stakeholder(s). {detail_note}",
        False,
    )
    log_audit_event(
        shipment_id,
        "exporter",
        None,
        "Exporter",
        "disruption_playbook_triggered",
        f"{label} (+{delay_h}h): ETD {orig_etd} -> {rev_etd}; notified {', '.join(notified_names) or 'all parties'}.",
    )
    return deepcopy(playbook)


def confirm_disruption_cutoffs(
    shipment_id: str,
    playbook_id: str,
    si_cutoff: str,
    vgm_cutoff: str,
    gate_in_cutoff: str,
) -> dict[str, Any] | None:
    ship = next((s for s in STORE["shipments"] if s["id"] == shipment_id), None)
    pb = next((d for d in STORE.get("disruptions", []) if d["id"] == playbook_id and d["shipment_id"] == shipment_id), None)
    if not ship or not pb:
        return None
    ship["si_cutoff"] = si_cutoff
    ship["vgm_cutoff"] = vgm_cutoff
    ship["gate_in_cutoff"] = gate_in_cutoff
    pb["cutoffs_confirmed"] = True
    pb["proposed_cutoffs"]["confirmed_si"] = si_cutoff
    pb["proposed_cutoffs"]["confirmed_vgm"] = vgm_cutoff
    pb["proposed_cutoffs"]["confirmed_gate_in"] = gate_in_cutoff
    add_message(
        shipment_id,
        "exporter",
        ship["exporter_name"],
        f"Confirmed revised cut-offs — SI: {si_cutoff} | VGM: {vgm_cutoff} | Gate-In: {gate_in_cutoff}.",
        False,
    )
    log_audit_event(
        shipment_id,
        "exporter",
        None,
        ship["exporter_name"],
        "disruption_cutoffs_confirmed",
        f"Updated SI ({si_cutoff}), VGM ({vgm_cutoff}), Gate-In ({gate_in_cutoff}).",
    )
    reconcile_shipment_alerts(shipment_id)
    return {"playbook": deepcopy(pb), "shipment": deepcopy(ship)}


# --- Item 2: Reverse-Planned Timeline ---

def _is_reverse_step_done(step_key: str, docs_present: set[str], milestones_done: set[str]) -> bool:
    seq = get_milestone_sequence()

    def _ms_reached(stage: str) -> bool:
        if stage not in seq:
            return False
        t_idx = seq.index(stage)
        return any(seq.index(m) >= t_idx for m in milestones_done if m in seq)

    if step_key == "documents_ready":
        return {"invoice", "packing_list"}.issubset(docs_present)
    if step_key == "factory_pickup":
        return _ms_reached("Pickup")
    if step_key == "si_cutoff":
        return "shipping_instructions" in docs_present
    if step_key == "gate_in":
        return _ms_reached("Gate-In")
    if step_key == "vgm":
        return _ms_reached("VGM Done")
    if step_key == "shipping_bill":
        return _ms_reached("Shipping Bill Filed") or "shipping_bill" in docs_present
    if step_key == "leo":
        return _ms_reached("LEO Granted")
    return False


def _task_covers_step(step: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    key = step["key"]
    keywords = {
        "documents_ready": ("invoice", "packing list", "documents ready"),
        "factory_pickup": ("pickup", "stuffing", "haulage"),
        "si_cutoff": ("shipping instructions", "si cut-off", "si submit"),
        "gate_in": ("gate-in", "gate in"),
        "vgm": ("vgm", "weighment"),
        "shipping_bill": ("shipping bill", "icegate"),
        "leo": ("leo", "let export", "customs"),
    }.get(key, (step["label"].lower(),))
    for t in tasks:
        if t.get("plan_step_key") == key:
            return t
        title_l = t["title"].lower()
        if any(kw in title_l for kw in keywords):
            return t
    return None


def get_reverse_plan(shipment_id: str) -> dict[str, Any] | None:
    shipment = get_shipment(shipment_id)
    if not shipment:
        return None
    plan_rec = next((p for p in STORE.get("reverse_plans", []) if p["shipment_id"] == shipment_id), None)
    if not plan_rec:
        plan_rec = {
            "shipment_id": shipment_id,
            "planned_etd": shipment.get("etd_cutoff"),
            "updated_at": _now_iso(),
        }
        STORE.setdefault("reverse_plans", []).append(plan_rec)

    current_etd = shipment.get("etd_cutoff")
    planned_etd = plan_rec.get("planned_etd") or current_etd
    out_of_date = bool(current_etd and planned_etd and current_etd != planned_etd)

    anchor_dt = parse_ist_datetime(planned_etd) or (datetime.now(IST) + timedelta(hours=36))
    offset_h = int(shipment.get("simulated_offset_hours") or 0)
    effective_now = datetime.now(IST) + timedelta(hours=offset_h)

    docs_present = {d["doc_type"] for d in list_documents(shipment_id)}
    milestones_done = {m["status"] for m in list_milestones(shipment_id)}
    tasks = list_tasks(shipment_id)

    steps_out: list[dict[str, Any]] = []
    for cfg in rules.get_reverse_timeline_steps():
        hrs = float(cfg.get("hours_before_etd") or 12)
        due_dt = anchor_dt.astimezone(IST) - timedelta(hours=hrs)
        done = _is_reverse_step_done(cfg["key"], docs_present, milestones_done)
        existing_task = _task_covers_step(cfg, tasks)
        overdue = (not done) and (effective_now > due_dt)
        steps_out.append({
            "key": cfg["key"],
            "label": cfg["label"],
            "hours_before_etd": hrs,
            "due_at_iso": due_dt.isoformat(),
            "due_at_ist": due_dt.strftime("%Y-%m-%d %H:%M IST"),
            "owner_role": cfg.get("owner_role", "partner"),
            "provider_category": cfg.get("provider_category", "freight_forwarder"),
            "completed": done,
            "has_task": existing_task is not None,
            "task_id": existing_task["id"] if existing_task else None,
            "task_owner": existing_task["provider_name"] if existing_task else None,
            "overdue": overdue,
        })

    return {
        "shipment_id": shipment_id,
        "planned_etd": planned_etd,
        "current_etd": current_etd,
        "out_of_date": out_of_date,
        "steps": steps_out,
    }


def recalculate_reverse_plan(shipment_id: str) -> dict[str, Any] | None:
    shipment = get_shipment(shipment_id)
    if not shipment:
        return None
    plan_rec = next((p for p in STORE.get("reverse_plans", []) if p["shipment_id"] == shipment_id), None)
    new_etd = shipment.get("etd_cutoff")
    if plan_rec:
        plan_rec["planned_etd"] = new_etd
        plan_rec["updated_at"] = _now_iso()
    else:
        STORE.setdefault("reverse_plans", []).append({
            "shipment_id": shipment_id,
            "planned_etd": new_etd,
            "updated_at": _now_iso(),
        })
    log_audit_event(
        shipment_id,
        "exporter",
        None,
        shipment["exporter_name"],
        "reverse_plan_recalculated",
        f"Recalculated reverse timeline from revised ETD ({new_etd}).",
    )
    return get_reverse_plan(shipment_id)


def create_tasks_from_reverse_plan(shipment_id: str) -> dict[str, Any] | None:
    from app.matcher import score_candidate

    plan = get_reverse_plan(shipment_id)
    shipment = get_shipment(shipment_id)
    if not plan or not shipment:
        return None

    assigned_tasks = list_tasks(shipment_id)
    providers = list_providers()
    created: list[dict[str, Any]] = []
    skipped: list[str] = []

    for step in plan["steps"]:
        if step["completed"] or step["has_task"]:
            reason = "already completed" if step["completed"] else "task already exists"
            skipped.append(f"{step['label']} ({reason})")
            continue

        cat = step["provider_category"]
        # Prefer already-assigned partner in matching category, else highest-scoring directory partner.
        existing_match = next(
            (t["provider_id"] for t in assigned_tasks if t.get("provider_category") == cat),
            None,
        )
        if existing_match:
            chosen_pid = existing_match
        else:
            pool = [p for p in providers if p["category"] == cat] or providers
            ranked = sorted(
                (score_candidate(p, cat, shipment["origin_port"], shipment["destination_port"], shipment["cargo_type"]) for p in pool),
                key=lambda x: x["score"],
                reverse=True,
            )
            chosen_pid = ranked[0]["provider"]["id"]

        task = create_task({
            "shipment_id": shipment_id,
            "provider_id": chosen_pid,
            "title": step["label"],
            "owner_role": step["owner_role"],
            "due_at": step["due_at_ist"],
            "plan_step_key": step["key"],
        })
        created.append(task)

    if created:
        log_audit_event(
            shipment_id,
            "exporter",
            None,
            shipment["exporter_name"],
            "reverse_plan_tasks_created",
            f"Created {len(created)} task(s) from reverse plan; skipped {len(skipped)} step(s).",
        )
    return {"created_tasks": created, "skipped_steps": skipped, "plan": get_reverse_plan(shipment_id)}


# --- Item 4: Detention & Demurrage Countdown ---

def update_detention_settings(shipment_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    target = next((s for s in STORE["shipments"] if s["id"] == shipment_id), None)
    if not target:
        return None
    if data.get("origin_free_days") is not None:
        target["origin_free_days"] = max(0, int(data["origin_free_days"]))
    if data.get("destination_free_days") is not None:
        target["destination_free_days"] = max(0, int(data["destination_free_days"]))
    if "origin_daily_charge_estimate" in data:
        val = data["origin_daily_charge_estimate"]
        target["origin_daily_charge_estimate"] = float(val) if val not in (None, "") else None
    if "destination_daily_charge_estimate" in data:
        val = data["destination_daily_charge_estimate"]
        target["destination_daily_charge_estimate"] = float(val) if val not in (None, "") else None
    if data.get("dd_currency"):
        target["dd_currency"] = str(data["dd_currency"]).upper()
    log_audit_event(
        shipment_id,
        "exporter",
        None,
        target["exporter_name"],
        "detention_settings_updated",
        f"Updated D&D free days (Origin {target['origin_free_days']}d / Destination {target['destination_free_days']}d).",
    )
    evaluate_detention_alerts(shipment_id)
    return compute_detention_demurrage(shipment_id)


def compute_detention_demurrage(shipment_id: str) -> dict[str, Any] | None:
    shipment = get_shipment(shipment_id)
    if not shipment:
        return None
    defaults = rules.get_detention_demurrage_defaults()
    amber_days = float(defaults.get("amber_threshold_days", 2))
    origin_free = int(shipment.get("origin_free_days") if shipment.get("origin_free_days") is not None else defaults.get("origin_free_days", 5))
    dest_free = int(shipment.get("destination_free_days") if shipment.get("destination_free_days") is not None else defaults.get("destination_free_days", 7))
    currency = shipment.get("dd_currency") or defaults.get("currency", "USD")

    offset_h = int(shipment.get("simulated_offset_hours") or 0)
    effective_now = datetime.now(IST) + timedelta(hours=offset_h)
    milestones = list_milestones(shipment_id)

    def _clock(label: str, start_stage: str, free_days: int, daily_est: float | None) -> dict[str, Any]:
        ms = next((m for m in milestones if m["status"] == start_stage), None)
        if not ms:
            return {
                "label": label,
                "started": False,
                "start_milestone": start_stage,
                "started_at_ist": None,
                "free_days_total": free_days,
                "elapsed_days": 0.0,
                "free_days_left": float(free_days),
                "status": "green",
                "daily_charge_estimate": daily_est,
                "estimated_accrued": 0.0,
                "currency": currency,
                "is_estimate": True,
            }
        start_dt = parse_ist_datetime(ms["created_at"]) or effective_now
        elapsed_d = max(0.0, (effective_now - start_dt).total_seconds() / 86400.0)
        left_d = round(free_days - elapsed_d, 2)
        if left_d <= 0:
            st = "red"
        elif left_d <= amber_days:
            st = "amber"
        else:
            st = "green"
        overdue_days = max(0.0, -left_d)
        accrued = round(overdue_days * float(daily_est), 2) if (daily_est is not None and overdue_days > 0) else 0.0
        return {
            "label": label,
            "started": True,
            "start_milestone": start_stage,
            "started_at_ist": start_dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST"),
            "free_days_total": free_days,
            "elapsed_days": round(elapsed_d, 2),
            "free_days_left": left_d,
            "status": st,
            "daily_charge_estimate": daily_est,
            "estimated_accrued": accrued,
            "currency": currency,
            "is_estimate": True,
        }

    origin_clock = _clock(
        f"Origin Port ({shipment['origin_port']})",
        "Gate-In",
        origin_free,
        shipment.get("origin_daily_charge_estimate"),
    )
    dest_clock = _clock(
        f"Destination Port ({shipment['destination_port']})",
        "Arrived",
        dest_free,
        shipment.get("destination_daily_charge_estimate"),
    )
    overall = "red" if ("red" in {origin_clock["status"], dest_clock["status"]}) else (
        "amber" if ("amber" in {origin_clock["status"], dest_clock["status"]}) else "green"
    )
    return {
        "shipment_id": shipment_id,
        "overall_status": overall,
        "amber_threshold_days": amber_days,
        "currency": currency,
        "origin": origin_clock,
        "destination": dest_clock,
    }


def evaluate_detention_alerts(shipment_id: str) -> list[dict[str, Any]]:
    dd = compute_detention_demurrage(shipment_id)
    if not dd:
        return []
    existing_active = {
        (n["trigger_type"], n["title"])
        for n in STORE["notifications"]
        if n["shipment_id"] == shipment_id and not n["acknowledged"]
    }
    created: list[dict[str, Any]] = []
    for scope_key in ("origin", "destination"):
        clk = dd[scope_key]
        if not clk["started"] or clk["status"] == "green":
            continue
        if clk["status"] == "red":
            sev = "critical"
            title = f"Detention/Demurrage Free Time Exhausted · {clk['label']}"
            est_note = (
                f" Est. charge accrued: {clk['currency']} {clk['estimated_accrued']:,.0f} (estimate)."
                if clk.get("daily_charge_estimate")
                else ""
            )
            msg = f"Free time ({clk['free_days_total']}d) used up ({abs(clk['free_days_left']):.1f}d overdue since {clk['start_milestone']}).{est_note}"
        else:
            sev = "warning"
            title = f"Detention/Demurrage Warning · {clk['label']}"
            msg = f"Only {clk['free_days_left']:.1f} free day(s) left (<= {int(dd['amber_threshold_days'])}d threshold since {clk['start_milestone']})."
        if ("detention_alert", title) not in existing_active:
            created.append(create_notification(shipment_id, "detention_alert", sev, title, msg))
    return created
