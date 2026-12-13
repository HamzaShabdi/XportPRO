# XportPRO — PS 01: Digital Logistics Service Provider Connectivity & Collaboration Platform

An integrated, shipment-centric digital workspace built for Indian MSME exporters (5–10 containers/month, 1–2 staff, 4–6 logistics stakeholders per shipment) to replace fragmented WhatsApp, phone, and email coordination.

---

## Problem Statement (PS 01)

**Title:** Digital Logistics Service Provider Connectivity & Collaboration Platform  
**Goal:** Connect Indian MSME exporters with verified logistics service providers (freight forwarders, customs brokers, transporters, shipping lines, and warehouses) inside **one shipment-centric workspace** for service discovery, AI stakeholder matching, task collaboration, versioned document sharing, milestone tracking, exception alerts, and multi-channel stakeholder integration.

---

## Tech Stack

- **Backend:** FastAPI, Uvicorn, Pydantic v2 (`app/main.py`)
- **AI Smart Matching:** Groq API via `openai` SDK (`app/matcher.py`, default `llama-3.1-8b-instant`)
- **Database:** Supabase PostgreSQL (`app/db.py`, with seeded in-memory fallback when credentials are omitted)
- **Observability:** OpenTelemetry Traces & Metrics exported over OTLP HTTP to Grafana Cloud (`app/otel_setup.py`)
- **Frontend:** Dark-themed responsive HTML/CSS/Vanilla JS (`static/index.html`, `static/styles.css`, `static/app.js`) with Leaflet live route visualization

---

## The 8 Core Capabilities

1. **Service Provider Discovery:** Searchable, filterable directory of verified Indian logistics stakeholders (category, port/city, trade lanes, cargo types, rating, verified badge, integration readiness).
2. **Digital Service Requests (RFQs):** Raise freight, customs clearance, haulage, shipping line, or warehousing requests tied directly to a `shipment_id`.
3. **Smart Stakeholder Matching (Groq AI):** Filters real/seeded providers by category, trade lane, and cargo type, then uses Groq to rank the top 3 with plain-English reasoning and confidence scores (never invents providers).
4. **Collaborative Shipment Workspace:** Single hub per shipment showing assigned tasks with clear provider ownership, status transitions (`assigned` → `acknowledged` → `in_progress` → `completed`), and due cut-offs.
5. **Document Connectivity:** Versioned per-shipment Document Vault (`v1`, `v2`, ...) for Commercial Invoices, Packing Lists, Shipping Instructions, Shipping Bills, and Transport Docs with access control (`shared_with_assigned_partners` / `exporter_only`) and audit trails.
6. **Status & Milestone Updates:** Stakeholders push milestones (`Pickup`, `Gate-In`, `VGM Done`, `Shipping Bill Filed`, `LEO Granted`, `Loaded`, `Sailed`, `Arrived`) reflected on the live Leaflet port-to-port route map.
7. **Communication & Exception Notifications:** Per-shipment message/query thread plus automated and manual exception triggers (`cutoff_missed`, `customs_hold`, `vessel_delay`, `rate_change`, `missing_doc`, `unacknowledged_task`).
8. **API & System Connectivity:** Supports (a) REST API push (`POST /api/provider/update`), (b) CSV/Excel `.xlsx` batch import (`POST /api/provider/import`), and (c) zero-login Magic Link portal (`GET/POST /stakeholder/{token}` and `/partner/{token}`) for small transporters and warehouses.

---

## Two Roles

- **Exporter:** Creates shipments, raises RFQs, runs Groq AI stakeholder matching, assigns tasks, shares versioned documents, monitors milestones/map, and acknowledges exception alerts.
- **Logistics Stakeholder:** Views assigned tasks, acknowledges/completes work, updates milestones, uploads documents, raises shipment queries, and syncs via API, CSV/Excel, or Magic Link.

---

## Supabase Schema Setup

Run this SQL in your Supabase SQL Editor to create all 10 PS 01 tables:

```sql
CREATE TABLE IF NOT EXISTS public.providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    city TEXT NOT NULL,
    trade_lanes JSONB NOT NULL DEFAULT '[]'::jsonb,
    cargo_types JSONB NOT NULL DEFAULT '[]'::jsonb,
    rating NUMERIC(3,1) NOT NULL DEFAULT 4.5,
    verified BOOLEAN NOT NULL DEFAULT true,
    contact_email TEXT,
    integration_mode TEXT NOT NULL DEFAULT 'magic_link',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.shipments (
    id TEXT PRIMARY KEY,
    reference_code TEXT NOT NULL UNIQUE,
    exporter_name TEXT NOT NULL,
    origin_port TEXT NOT NULL,
    destination_port TEXT NOT NULL,
    cargo_type TEXT NOT NULL,
    container_count TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'dispatched',
    etd_cutoff TEXT,
    vgm_cutoff TEXT,
    si_cutoff TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.service_requests (
    id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES public.shipments(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    origin_port TEXT NOT NULL,
    destination_port TEXT NOT NULL,
    cargo_type TEXT NOT NULL,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.matches (
    id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES public.shipments(id) ON DELETE CASCADE,
    service_request_id TEXT REFERENCES public.service_requests(id) ON DELETE SET NULL,
    provider_id TEXT NOT NULL REFERENCES public.providers(id) ON DELETE CASCADE,
    rank INTEGER NOT NULL,
    score INTEGER NOT NULL,
    reason TEXT NOT NULL,
    confidence TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.tasks (
    id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES public.shipments(id) ON DELETE CASCADE,
    provider_id TEXT NOT NULL REFERENCES public.providers(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    owner_role TEXT NOT NULL DEFAULT 'partner',
    status TEXT NOT NULL DEFAULT 'assigned',
    due_at TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.shipment_documents (
    id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES public.shipments(id) ON DELETE CASCADE,
    doc_type TEXT NOT NULL,
    filename TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    uploaded_by_role TEXT NOT NULL,
    access_level TEXT NOT NULL DEFAULT 'shared_with_assigned_partners',
    content_summary TEXT,
    audit_trail JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.milestones (
    id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES public.shipments(id) ON DELETE CASCADE,
    provider_id TEXT REFERENCES public.providers(id) ON DELETE SET NULL,
    status TEXT NOT NULL,
    location TEXT NOT NULL,
    note TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'portal',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.messages (
    id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES public.shipments(id) ON DELETE CASCADE,
    sender_role TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    body TEXT NOT NULL,
    is_query BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.notifications (
    id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES public.shipments(id) ON DELETE CASCADE,
    trigger_type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'warning',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    acknowledged BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.provider_integrations (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL REFERENCES public.providers(id) ON DELETE CASCADE,
    integration_mode TEXT NOT NULL,
    magic_token TEXT NOT NULL UNIQUE,
    webhook_url TEXT,
    last_sync_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

---

## How to Run Locally

1. Activate your virtual environment and install dependencies:
   ```powershell
   python -m pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and add `GROQ_API_KEY` (Supabase and Grafana Cloud keys are optional).
3. Start the server on port 8000:
   ```powershell
   python -m uvicorn app.main:app --port 8000
   ```
4. Open `http://127.0.0.1:8000` in your browser.
5. Run automated tests:
   ```powershell
   python -m pytest -v
   ```

---

## API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/` | Serves XportPRO workspace UI |
| `GET` | `/healthz` | Service health, Groq key, Supabase & OTel status |
| `GET` | `/api/providers` | Filterable verified provider directory (`category`, `city`, `lane`, `cargo`, `q`) |
| `GET` / `POST` | `/api/shipments` | List or create shipments |
| `GET` | `/api/shipments/{shipment_id}` | Full shipment hub state (tasks, docs, milestones, messages, alerts) |
| `GET` / `POST` | `/api/service-requests` | List or raise digital RFQs |
| `POST` | `/api/match` | Groq Smart Stakeholder Matching (`span.smart_match`) |
| `GET` / `POST` | `/api/tasks` | List or assign tasks to providers |
| `PATCH` | `/api/tasks/{task_id}` | Acknowledge, start, or complete a task |
| `GET` / `POST` | `/api/documents` | List or upload versioned shipment documents (`span.document_share`) |
| `GET` / `POST` | `/api/milestones` | List or post milestone updates (`span.milestone_update`) |
| `GET` | `/api/tracking` | Route coordinates and live status for map (`span.tracking_map`) |
| `POST` | `/driver/accept`, `/recipient/confirm` | Advance shipment to `in_transit` / `delivered` (`span.milestone_update`) |
| `GET` / `POST` | `/api/messages` | Read or post per-shipment messages & queries |
| `GET` / `POST` | `/api/notifications` | Read or trigger exception alerts (`span.notification_trigger`) |
| `PATCH` | `/api/notifications/{id}/ack` | Acknowledge an exception alert |
| `POST` | `/api/shipments/{id}/check-exceptions` | Auto-detect missing required docs & unacknowledged tasks |
| `GET` | `/api/integrations` | Provider integration status & magic links |
| `POST` | `/api/provider/update` | API push webhook for connected stakeholders (`span.provider_import`) |
| `POST` | `/api/provider/import` | CSV / Excel (`.xlsx`) batch milestone import (`span.provider_import`) |
| `GET` / `POST` | `/stakeholder/{token}` | Zero-login magic-link update portal for non-API stakeholders |

---

## How to Demo (3-Minute Hackathon Walkthrough)

1. **Exporter Dashboard:** Show `XPT-2026-104` and the open exception alerts (`Missing Shipping Bill`, `Unacknowledged CHA task`).
2. **New Shipment + Groq AI Match:** Fill the top form (e.g. *Mundra → Rotterdam*, *Ceramics*, *Customs Broker*) and click **Create Shipment & Match AI**. Show the top 3 ranked verified providers with Groq's reasoning and click **Assign Task**.
3. **Shipment Workspace Hub:** Advance the live map (`In Transit` → `Delivered`), upload a new version of a document (`v1` → `v2` + audit trail), post a message, and click **Auto-Check Cut-offs & Docs**.
4. **Stakeholder Role & Connectivity:** Switch the topbar toggle to **Stakeholder**, acknowledge a task, then scroll to **Integrations** and open a **Magic Link** (`/stakeholder/tok-deccan-05`) or send an API Push.
5. **Observability:** Scroll to **Observability** to inspect live OpenTelemetry spans (`span.smart_match`, `span.milestone_update`, `span.notification_trigger`, `span.provider_import`), latency, tokens, and cost.

---

## Observability & Grafana

OpenTelemetry (`app/otel_setup.py`) instruments FastAPI and exports spans and metrics (`logithon.ai.latency.ms`, `logithon.ai.tokens.total`, `logithon.ai.cost.usd`, `logithon.ai.errors.total`) over OTLP HTTP when `GRAFANA_INSTANCE_ID` and `GRAFANA_API_TOKEN` (or `OTEL_EXPORTER_OTLP_ENDPOINT`) are configured:
- `span.smart_match` — Groq ranking latency, candidate count, token counts, estimated USD cost
- `span.milestone_update` — Milestone status & integration source
- `span.notification_trigger` — Exception trigger type & severity
- `span.provider_import` — API push / CSV / Excel import batch metrics
- `span.document_share` — Document type & version tracking
- `span.tracking_map` — Route coordinate resolution
