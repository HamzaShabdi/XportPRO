import html
import io
import zipfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import assistant, db, main, matcher, otel_setup

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def clean_seed_store(monkeypatch):
    monkeypatch.setattr(db, "supabase", None)
    db.reset_seed_store()
    assistant.clear_ai_cache()
    yield
    db.reset_seed_store()
    assistant.clear_ai_cache()


class FakeCompletions:
    def __init__(self, messages):
        self.messages = iter(messages)

    def create(self, **kwargs):
        content = next(self.messages)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=42, completion_tokens=28),
        )


def fake_groq_client(monkeypatch, messages):
    client_obj = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions(messages)))
    monkeypatch.setattr(matcher, "_client", client_obj)
    monkeypatch.setattr(matcher, "_get_client", lambda: client_obj)


def _make_sample_xlsx(rows: list[list[str]]) -> bytes:
    buf = io.BytesIO()
    row_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            col = chr(ord("A") + c_idx)
            cells.append(f'<c r="{col}{r_idx}" t="inlineStr"><is><t>{html.escape(str(val))}</t></is></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def test_seed_data_verified_badges_and_chronological_messages():
    providers = client.get("/api/providers").json()["providers"]
    assert len(providers) >= 8
    for p in providers:
        assert p["verified"] is True
        v = p["verification"]
        assert {"iec_status", "gst_status", "licence_number", "verified_by", "verified_date"} <= set(v)

    ws = client.get("/api/shipments/ship-xpt-104").json()
    assert ws["shipment"]["status"] == "Loaded"
    assert len(ws["service_requests"]) >= 1
    assert len(ws["quotes"]) == 3
    assert len(ws["matches"]) == 3
    assert len({t["provider_id"] for t in ws["tasks"]}) >= 2
    assert len(ws["documents"]) == 2
    assert len(ws["notifications"]) >= 1
    assert [m["status"] for m in ws["milestones"]] == [
        "Pickup", "Gate-In", "VGM Done", "Shipping Bill Filed", "LEO Granted", "Loaded"
    ]
    timestamps = [m["created_at"] for m in ws["messages"]]
    assert timestamps == sorted(timestamps)

    page = client.get("/")
    assert page.status_code == 200
    assert "Recommended Stakeholders" in page.text
    assert 'id="chaosToggle"' in page.text
    assert 'id="verifiedDetailPanel"' in page.text
    assert "unpkg.com/leaflet@1.9.4/dist/leaflet.css" in page.text
    assert "unpkg.com/leaflet@1.9.4/dist/leaflet.js" in page.text
    css_text = client.get("/static/styles.css").text
    assert "height:400px !important" in css_text
    assert "invert(100%) hue-rotate(180deg) brightness(95%) contrast(90%)" in css_text
    app_js = client.get("/static/app.js").text
    assert "tile.openstreetmap.org" in app_js
    assert "Asia/Kolkata" in app_js
    assert "Cheapest" in app_js and "Fastest" in app_js and "Top rated" in app_js and "Best value" in app_js
    assert "invalidateSize()" in app_js
    assert "+05:30" in ws["messages"][0]["created_at"]
    assert all(
        not ("approaching" in n["title"].lower() and n["trigger_type"] == "cutoff_missed")
        for n in ws["notifications"]
    )


def test_matching_endpoint_groq_and_rule_based_fallback(monkeypatch):
    fake_groq_client(monkeypatch, [
        '```json\n{"matches":[{"provider_id":"prov-ff-01","reason":"Direct Nhava Sheva to Jebel Ali textile lane with API push."},{"provider_id":"invented-id","reason":"Must be ignored."}]}\n```'
    ])
    res = client.post("/api/match", headers={"X-Actor-Role": "exporter"}, json={
        "shipment_id": "ship-xpt-104",
        "category": "freight_forwarder",
        "origin_port": "Nhava Sheva",
        "destination_port": "Jebel Ali",
        "cargo_type": "Textiles",
    })
    assert res.status_code == 200
    body = res.json()
    assert body["fallback"] is False
    assert body["matches"][0]["provider_id"] == "prov-ff-01"
    assert 0 <= body["matches"][0]["score"] <= 100
    assert set(body["matches"][0]["score_breakdown"]) == {
        "trade_lane", "cargo_type", "service_category", "rating", "location_proximity"
    }
    assert len(body["matches"]) == 3  # Backfilled with rule-based candidates after filtering invented-id

    # Clicking Assign creates task and logs system message in thread.
    assign_res = client.post("/api/tasks", headers={"X-Actor-Role": "exporter"}, json={
        "shipment_id": "ship-xpt-104",
        "provider_id": body["matches"][0]["provider_id"],
        "title": "Execute matched freight service",
    })
    assert assign_res.status_code == 200
    msgs = client.get("/api/messages", params={"shipment_id": "ship-xpt-104"}).json()["messages"]
    assert any("Task assigned to OceanBridge Freight Logistics" in m["body"] for m in msgs)

    # Rule-based fallback when Groq times out or key is missing: returns 200 and never crashes.
    def timeout_groq(*args, **kwargs):
        raise TimeoutError("Simulated Groq timeout")

    monkeypatch.setattr(matcher, "call_groq_with_retry", timeout_groq)
    fb_res = client.post("/api/match", headers={"X-Actor-Role": "exporter"}, json={
        "shipment_id": "ship-xpt-104",
        "category": "freight_forwarder",
    })
    assert fb_res.status_code == 200
    fb_body = fb_res.json()
    assert fb_body["fallback"] is True
    assert fb_body["model"] == "rule-based-fallback"
    assert len(fb_body["matches"]) == 3
    assert all(m["reason"] for m in fb_body["matches"])

    # Partner view cannot see Recommended Partners / RFQ form or call /api/match.
    assert client.post("/api/match", headers={"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}, json={
        "shipment_id": "ship-xpt-104",
    }).status_code == 403
    page = client.get("/")
    assert 'id="matchResultsSection" class="results-section" data-role-scope="exporter"' in page.text
    assert 'id="dashboard" data-role-scope="exporter"' in page.text


def test_quote_selection_creates_task_and_updates_shipment():
    exp_headers = {"X-Actor-Role": "exporter"}
    cb_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}
    unassigned_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-02"}

    # 3 seeded quotes exist for XPT-2026-104 from 3 different providers; only Exporter sees all.
    all_quotes = client.get("/api/quotes", headers=exp_headers, params={"shipment_id": "ship-xpt-104"}).json()["quotes"]
    assert len(all_quotes) == 3
    assert len({q["provider_id"] for q in all_quotes}) == 3

    # Partner cannot view all quotes or other providers' quotes (403).
    assert client.get("/api/quotes", headers=cb_headers, params={"shipment_id": "ship-xpt-104"}).status_code == 403
    assert client.get("/api/quotes", headers=cb_headers, params={"provider_id": "prov-ff-01"}).status_code == 403

    # Unassigned partner cannot submit quote (403); assigned partner cannot submit for another provider (403).
    assert client.post("/api/quotes", headers=unassigned_headers, json={
        "shipment_id": "ship-xpt-104", "provider_id": "prov-cb-02",
        "price": 1200, "currency": "USD", "transit_days": 5, "validity_days": 7,
    }).status_code == 403
    assert client.post("/api/quotes", headers=cb_headers, json={
        "shipment_id": "ship-xpt-104", "provider_id": "prov-ff-01",
        "price": 1200, "currency": "USD", "transit_days": 5, "validity_days": 7,
    }).status_code == 403

    # Assigned partner submits a quote for their own account and views only their own.
    q_create = client.post("/api/quotes", headers=cb_headers, json={
        "shipment_id": "ship-xpt-104",
        "provider_id": "prov-cb-01",
        "price": 420,
        "currency": "USD",
        "transit_days": 2,
        "validity_days": 10,
        "notes": "Priority CHA & LEO clearance",
    })
    assert q_create.status_code == 200
    quote_id = q_create.json()["quote"]["id"]
    own_quotes = client.get("/api/quotes", headers=cb_headers, params={"provider_id": "prov-cb-01"}).json()["quotes"]
    assert len(own_quotes) == 1 and own_quotes[0]["id"] == quote_id

    # Partner cannot select a quote (403); Exporter selects it, awarding shipment & creating task.
    assert client.post(f"/api/quotes/{quote_id}/select", headers=cb_headers).status_code == 403
    sel = client.post(f"/api/quotes/{quote_id}/select", headers=exp_headers)
    assert sel.status_code == 200
    sel_body = sel.json()
    assert sel_body["quote"]["selected"] is True
    assert sel_body["shipment"]["selected_provider_id"] == "prov-cb-01"
    assert sel_body["shipment"]["selected_price"] == 420.0
    assert sel_body["shipment"]["selected_transit_days"] == 2
    assert sel_body["task"]["provider_id"] == "prov-cb-01"
    assert "Execute awarded quote" in sel_body["task"]["title"]


def test_eight_milestone_flow_api_csv_xlsx_and_magic_link():
    # API push to Sailed
    push = client.post("/api/provider/update", json={
        "provider_id": "prov-sl-01",
        "shipment_id": "ship-xpt-104",
        "status": "Sailed",
        "location": "Arabian Sea · MV Gulf Star",
        "note": "Vessel departed JNPT Berth 3",
    })
    assert push.status_code == 200
    assert push.json()["milestone"]["status"] == "Sailed"

    # CSV import to Gate-In (validates normalization + batch import)
    csv_bytes = b"shipment_id,status,location,note\nXPT-2026-104,Loaded,Berth 3,Confirmed load\n"
    csv_res = client.post(
        "/api/provider/import",
        files={"file": ("updates.csv", csv_bytes, "text/csv")},
        data={"provider_id": "prov-ff-02"},
    )
    assert csv_res.status_code == 200
    assert csv_res.json()["imported_count"] == 1

    # Excel .xlsx import to Sailed
    xlsx_bytes = _make_sample_xlsx([
        ["shipment_id", "status", "location", "note"],
        ["XPT-2026-104", "Sailed", "Arabian Sea", "En route to Jebel Ali"],
    ])
    xlsx_res = client.post(
        "/api/provider/import",
        files={"file": ("updates.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"provider_id": "prov-ff-02"},
    )
    assert xlsx_res.status_code == 200
    assert xlsx_res.json()["imported_count"] == 1

    # Magic Link to Arrived
    magic_get = client.get("/partner/tok-deccan-05")
    assert magic_get.status_code == 200
    assert "Shipping Bill Filed" in magic_get.text
    magic_post = client.post("/partner/tok-deccan-05", json={
        "shipment_id": "ship-xpt-104",
        "status": "Arrived",
        "location": "Jebel Ali Terminal 2",
        "note": "Arrived and discharged at destination",
    })
    assert magic_post.status_code == 200
    assert magic_post.json()["milestone"]["status"] == "Arrived"

    tracking = client.get("/api/tracking", params={"destination": "Jebel Ali", "shipment_id": "ship-xpt-104"})
    assert tracking.status_code == 200
    assert tracking.json()["status"] == "Arrived"
    assert tracking.json()["progress_ratio"] == 1.0
    assert tracking.json()["milestone_sequence"] == db.MILESTONE_SEQUENCE


def test_partner_document_upload_increments_version_and_audit_trail():
    res = client.post(
        "/api/documents",
        files={"file": ("Final_Invoice_v3.pdf", b"%PDF-1.4 test", "application/pdf")},
        data={
            "shipment_id": "ship-xpt-104",
            "doc_type": "invoice",
            "uploaded_by_role": "partner",
            "uploaded_by_name": "Konkan Customs & CHA Services",
            "access_level": "shared_with_assigned_partners",
        },
    )
    assert res.status_code == 200
    doc = res.json()["document"]
    assert doc["version"] == 3
    assert doc["uploaded_by_role"] == "partner"
    assert len(doc["audit_trail"]) == 3
    assert "Konkan Customs" in doc["audit_trail"][-1]["by"]


def test_supabase_and_otel_failures_never_crash_requests(monkeypatch):
    class BrokenTable:
        def insert(self, *args, **kwargs):
            raise ConnectionError("Simulated Supabase ConnectError")

        def update(self, *args, **kwargs):
            raise ConnectionError("Simulated Supabase ConnectError")

    class BrokenSupabase:
        def table(self, name):
            return BrokenTable()

    class BrokenExporter:
        def export(self, *args, **kwargs):
            raise TimeoutError("Simulated OTLP timeout")

        def shutdown(self, *args, **kwargs):
            pass

        def force_flush(self, *args, **kwargs):
            return True

    monkeypatch.setattr(db, "supabase", BrokenSupabase())
    safe_span_exp = otel_setup._SafeSpanExporter(BrokenExporter())
    safe_metric_exp = otel_setup._SafeMetricExporter(BrokenExporter())
    assert safe_span_exp.export([]) == otel_setup.SpanExportResult.SUCCESS
    assert safe_metric_exp.export(None) == otel_setup.MetricExportResult.SUCCESS

    # Request path still returns 200 and falls back locally.
    health_down = client.get("/api/health")
    assert health_down.status_code == 200
    assert health_down.json() == {"status": "ok", "db": "local_fallback"}

    msg_res = client.post("/api/messages", json={
        "shipment_id": "ship-xpt-104",
        "sender_role": "exporter",
        "sender_name": "Kaveri Weaves MSME",
        "body": "Testing resilience when Supabase is down.",
        "is_query": False,
    })
    assert msg_res.status_code == 200
    assert len(db.STORE["chat_logs"]) >= 1

    class WorkingQuery:
        def select(self, *args): return self
        def limit(self, *args): return self
        def execute(self): return SimpleNamespace(data=[{"id": "ship-xpt-104"}])

    class WorkingSupabase:
        def table(self, name): return WorkingQuery()

    monkeypatch.setattr(db, "supabase", WorkingSupabase())
    health_up = client.get("/api/health")
    assert health_up.status_code == 200
    assert health_up.json() == {"status": "ok", "db": "supabase"}


def test_role_permissions_exporter_only_403_for_partner():
    partner_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}

    assert client.post("/api/shipments", headers=partner_headers, json={
        "exporter_name": "Unauthorized", "origin_port": "Nhava Sheva",
        "destination_port": "Dubai", "cargo_type": "Textiles",
    }).status_code == 403

    assert client.post("/api/service-requests", headers=partner_headers, json={
        "shipment_id": "ship-xpt-104", "category": "freight_forwarder",
        "origin_port": "Nhava Sheva", "destination_port": "Jebel Ali", "cargo_type": "Textiles",
    }).status_code == 403

    assert client.post("/api/quotes/quote-104-1/select", headers=partner_headers).status_code == 403
    assert client.post("/api/match", headers=partner_headers, json={"shipment_id": "ship-xpt-104"}).status_code == 403
    assert client.post("/api/tasks", headers=partner_headers, json={
        "shipment_id": "ship-xpt-104", "provider_id": "prov-cb-01", "title": "Unauthorized task",
    }).status_code == 403
    assert client.patch("/api/documents/doc-104-1/access", headers=partner_headers, json={
        "access_level": "exporter_only",
    }).status_code == 403
    assert client.post("/api/notifications", headers=partner_headers, json={
        "shipment_id": "ship-xpt-104", "trigger_type": "customs_hold",
        "severity": "critical", "title": "Hold", "message": "Blocked",
    }).status_code == 403
    assert client.post("/api/shipments/ship-xpt-104/check-exceptions", headers=partner_headers).status_code == 403
    assert client.patch("/api/notifications/notif-104-1/ack", headers=partner_headers).status_code == 403


def test_partner_only_tasks_milestones_queries_and_scoping():
    exp_headers = {"X-Actor-Role": "exporter"}
    cb_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}
    tr_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-tr-01"}
    unassigned_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-02"}

    # Task status transitions: exporter=403, wrong partner=403, assigned partner=200 + audit log
    assert client.patch("/api/tasks/task-104-2", headers=exp_headers, json={"status": "acknowledged"}).status_code == 403
    assert client.patch("/api/tasks/task-104-2", headers=tr_headers, json={"status": "acknowledged"}).status_code == 403
    ok_task = client.patch("/api/tasks/task-104-2", headers=cb_headers, json={"status": "acknowledged"})
    assert ok_task.status_code == 200 and ok_task.json()["task"]["status"] == "acknowledged"

    # Milestones via /api/milestones: exporter=403, unassigned partner=403, assigned partner=200
    assert client.post("/api/milestones", headers=exp_headers, json={
        "shipment_id": "ship-xpt-104", "status": "Sailed", "location": "JNPT", "note": "Blocked",
    }).status_code == 403
    assert client.post("/api/milestones", headers=unassigned_headers, json={
        "shipment_id": "ship-xpt-104", "status": "Sailed", "location": "JNPT", "note": "Blocked",
    }).status_code == 403
    ok_ms = client.post("/api/milestones", headers=cb_headers, json={
        "shipment_id": "ship-xpt-104", "status": "Sailed", "location": "JNPT Berth 3", "note": "Vessel sailed",
    })
    assert ok_ms.status_code == 200 and ok_ms.json()["milestone"]["status"] == "Sailed"

    # Partner queries: exporter cannot flag is_query=True; assigned partner can
    assert client.post("/api/messages", headers=exp_headers, json={
        "shipment_id": "ship-xpt-104", "sender_role": "exporter",
        "sender_name": "Kaveri", "body": "Query?", "is_query": True,
    }).status_code == 403
    ok_q = client.post("/api/messages", headers=cb_headers, json={
        "shipment_id": "ship-xpt-104", "sender_role": "partner",
        "sender_name": "Konkan Customs", "body": "Confirm container seal #?", "is_query": True,
    })
    assert ok_q.status_code == 200 and ok_q.json()["message"]["is_query"] is True

    # Shipment, task, quote, and private-document scoping
    assert len(client.get("/api/shipments", headers=unassigned_headers).json()["shipments"]) == 0
    assert client.get("/api/shipments/ship-xpt-104", headers=unassigned_headers).status_code == 403

    # Exporter hides doc-104-1 as exporter_only
    acc_res = client.patch("/api/documents/doc-104-1/access", headers=exp_headers, json={"access_level": "exporter_only"})
    assert acc_res.status_code == 200

    ws_cb = client.get("/api/shipments/ship-xpt-104", headers=cb_headers).json()
    assert all(t["provider_id"] == "prov-cb-01" for t in ws_cb["tasks"])
    assert ws_cb["matches"] == []
    assert ws_cb["quotes"] == []  # Quotes belong to forwarders, hidden from prov-cb-01
    assert all(d["id"] != "doc-104-1" for d in ws_cb["documents"])
    assert len(ws_cb["audit_logs"]) >= 3  # task_acknowledged, milestone_updated, partner_query

    # Unassigned partner cannot upload doc; assigned partner cannot set exporter_only
    assert client.post("/api/documents", headers=unassigned_headers, json={
        "shipment_id": "ship-xpt-104", "doc_type": "shipping_bill", "filename": "x.pdf",
    }).status_code == 403
    assert client.post("/api/documents", headers=cb_headers, json={
        "shipment_id": "ship-xpt-104", "doc_type": "shipping_bill", "filename": "x.pdf", "access_level": "exporter_only",
    }).status_code == 403

    # Stakeholder banner present in UI
    page = client.get("/")
    assert "Stakeholder view of shipment XPT-2026-104 (simulated)" in page.text
    assert "Stakeholder View" in page.text
    assert client.get("/stakeholder/tok-deccan-05").status_code == 200


def test_alert_logic_approaching_missed_and_autoclear():
    exp_headers = {"X-Actor-Role": "exporter"}
    cb_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}

    # Approaching SI cut-off triggers cutoff_approaching (never cutoff_missed)
    notifs = client.get("/api/notifications", headers=exp_headers, params={"shipment_id": "ship-xpt-104"}).json()["notifications"]
    si_notif = next(n for n in notifs if "SI" in n["title"])
    assert si_notif["trigger_type"] == "cutoff_approaching"

    # Uploading Shipping Instructions auto-clears the SI cut-off alert
    up_si = client.post("/api/documents", headers=exp_headers, json={
        "shipment_id": "ship-xpt-104",
        "doc_type": "shipping_instructions",
        "filename": "SI_Final.pdf",
    })
    assert up_si.status_code == 200
    after_si = client.get("/api/notifications", headers=exp_headers, params={"shipment_id": "ship-xpt-104"}).json()["notifications"]
    assert all(n["acknowledged"] for n in after_si if "SI" in n["title"])

    # Acknowledging the pending CHA task auto-clears unacknowledged_task alert
    assert client.patch("/api/tasks/task-104-2", headers=cb_headers, json={"status": "acknowledged"}).status_code == 200
    after_ack = client.get("/api/notifications", headers=exp_headers, params={"shipment_id": "ship-xpt-104"}).json()["notifications"]
    assert all(n["acknowledged"] for n in after_ack if n["trigger_type"] == "unacknowledged_task")


def test_shipment_health_engine_green_amber_red():
    exp_headers = {"X-Actor-Role": "exporter"}

    # Fresh shipment with all 4 required docs uploaded -> green (>= 70)
    ship = client.post("/api/shipments", headers=exp_headers, json={
        "exporter_name": "Healthy Exports",
        "origin_port": "Mundra",
        "destination_port": "Rotterdam",
        "cargo_type": "Ceramics",
    }).json()["shipment"]
    for doc_type in ("invoice", "packing_list", "shipping_instructions", "shipping_bill"):
        client.post("/api/documents", headers=exp_headers, json={
            "shipment_id": ship["id"], "doc_type": doc_type, "filename": f"{doc_type}.pdf",
        })
    green_health = client.get(f"/api/shipments/{ship['id']}/health", headers=exp_headers).json()
    assert green_health["status"] == "green"
    assert green_health["score"] >= 70

    # Demo shipment XPT-2026-104 starts in amber/red with clear causes
    demo_health = client.get("/api/shipments/ship-xpt-104/health", headers=exp_headers).json()
    assert demo_health["status"] in {"amber", "red"}
    assert 0 <= demo_health["score"] <= 100
    assert len(demo_health["causes"]) >= 2
    for cause in demo_health["causes"]:
        assert {"text", "severity", "owner", "suggested_action"} <= set(cause)

    # Simulating +12h forces cut-off passed -> red (< 40)
    sim = client.post("/api/shipments/ship-xpt-104/simulate-time", headers=exp_headers, json={"hours": 12})
    assert sim.status_code == 200
    red_health = sim.json()["health"]
    assert red_health["status"] == "red"
    assert red_health["score"] < 40


def test_auto_escalation_notifies_posts_and_audits():
    exp_headers = {"X-Actor-Role": "exporter"}
    partner_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}

    assert client.post("/api/shipments/ship-xpt-104/escalate", headers=partner_headers).status_code == 403

    res = client.post("/api/shipments/ship-xpt-104/escalate", headers=exp_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["escalated"] is True
    assert "Stakeholder Escalation" in body["partner_notification"]["title"]
    assert body["exporter_notification"]["severity"] == "critical"
    assert "[ESCALATION" in body["thread_message"]["body"]
    actions = {a["action"] for a in body["audit_events"]}
    assert actions == {"escalation_partner_notified", "escalation_thread_posted", "escalation_exporter_flagged"}


def test_buyer_tracking_link_public_and_hides_private_data():
    exp_headers = {"X-Actor-Role": "exporter"}
    created = client.post("/api/shipments", headers=exp_headers, json={
        "exporter_name": "Buyer Visible Co",
        "origin_port": "Nhava Sheva",
        "destination_port": "Dubai",
        "cargo_type": "Textiles",
    }).json()["shipment"]
    assert len(created["tracking_token"]) >= 16

    # Public route works without role headers for demo shipment
    ws = client.get("/api/shipments/ship-xpt-104", headers=exp_headers).json()
    token = ws["shipment"]["tracking_token"]
    page = client.get(f"/track/{token}")
    assert page.status_code == 200
    assert "XPT-2026-104" in page.text
    assert "Nhava Sheva" in page.text and "Jebel Ali" in page.text
    assert "tile.openstreetmap.org" in page.text
    # Private data must not appear
    for secret_word in ("1480", "1,480", "Kaveri_Commercial_Invoice", "Konkan Customs", "Shipping Bill #SB"):
        assert secret_word not in page.text

    assert client.get("/track/nonexistent-token-xyz").status_code == 404


def test_impact_metrics_match_state():
    exp_headers = {"X-Actor-Role": "exporter"}
    impact = client.get("/api/impact").json()
    assert impact["demo_data"] is True
    assert impact["cutoffs_caught"] == 1
    assert impact["alerts_resolved"] == 0
    assert impact["messages_count"] == 5
    assert impact["structured_updates_count"] == 6
    assert impact["documents_versioned"] == 1

    # Resolving an alert increments alerts_resolved
    client.patch("/api/notifications/notif-104-1/ack", headers=exp_headers)
    updated = client.get("/api/impact").json()
    assert updated["alerts_resolved"] == 1


def test_risk_engine_missing_si_4h_before_cutoff_is_red_and_clears_after_upload():
    exp_headers = {"X-Actor-Role": "exporter"}

    ship = client.post("/api/shipments", headers=exp_headers, json={
        "exporter_name": "Risk Test Exports",
        "origin_port": "Nhava Sheva",
        "destination_port": "Jebel Ali",
        "cargo_type": "Textiles",
        "si_cutoff": db._cutoff_str(4),
        "vgm_cutoff": db._cutoff_str(30),
        "etd_cutoff": db._cutoff_str(48),
    }).json()["shipment"]

    for doc_type in ("invoice", "packing_list"):
        client.post("/api/documents", headers=exp_headers, json={
            "shipment_id": ship["id"], "doc_type": doc_type, "filename": f"{doc_type}.pdf",
        })

    ctx = assistant.get_shipment_context(ship["id"])
    assert {"shipment", "milestones", "tasks", "documents", "cutoffs", "open_alerts", "last_messages"} <= set(ctx)
    assert 3.5 <= ctx["cutoffs"]["si"]["hours_remaining"] <= 4.1

    risk_before = client.get(f"/api/shipments/{ship['id']}/risk", headers=exp_headers)
    assert risk_before.status_code == 200
    body_before = risk_before.json()
    assert body_before["status"] == "red"
    assert any("shipping instructions" in c["text"].lower() or "si cut-off" in c["text"].lower() for c in body_before["causes"])
    assert all(isinstance(c.get("evidence"), list) and len(c["evidence"]) >= 1 for c in body_before["causes"])

    # Upload Shipping Instructions: SI causes must disappear and risk clears to green.
    up_si = client.post("/api/documents", headers=exp_headers, json={
        "shipment_id": ship["id"], "doc_type": "shipping_instructions", "filename": "SI_Final.pdf",
    })
    assert up_si.status_code == 200

    risk_after = client.get(f"/api/shipments/{ship['id']}/risk", headers=exp_headers)
    assert risk_after.status_code == 200
    body_after = risk_after.json()
    assert not any("shipping instructions" in c["text"].lower() or "si cut-off" in c["text"].lower() for c in body_after["causes"])
    assert body_after["status"] == "green"
    assert body_after["score"] == 100


def test_assistant_chat_rule_fallback_and_unrelated_reply(monkeypatch):
    exp_headers = {"X-Actor-Role": "exporter"}

    def fail_groq(*args, **kwargs):
        raise TimeoutError("Simulated Groq timeout")

    monkeypatch.setattr(assistant, "_get_groq_client", fail_groq)

    # Delay explanation falls back to rules and names real causes
    res = client.post("/api/assistant/chat", headers=exp_headers, json={
        "shipment_id": "ship-xpt-104",
        "message": "Why is my shipment delayed?",
    })
    assert res.status_code == 200
    body = res.json()
    assert body["source"] == "rules"
    assert len(body["used_facts"]) >= 1
    assert "Shipping Instructions" in body["answer"] or "18,400 kg" in body["answer"] or "Konkan" in body["answer"]

    # Unrelated question is politely declined
    unrel = client.post("/api/assistant/chat", headers=exp_headers, json={
        "shipment_id": "ship-xpt-104",
        "message": "What is the capital of France?",
    })
    assert unrel.status_code == 200
    assert unrel.json()["source"] == "rules"
    assert unrel.json()["used_facts"] == []
    assert "only help with shipment" in unrel.json()["answer"].lower()


def test_document_check_missing_mismatch_and_clean_case():
    exp_headers = {"X-Actor-Role": "exporter"}

    # Demo shipment has missing SI, missing Shipping Bill, and 18,400 kg vs VGM 18,000 kg (>2% diff)
    res = client.get("/api/shipments/ship-xpt-104/documents/check", headers=exp_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["consistent"] is False
    problems = " | ".join(i["problem"] for i in body["issues"])
    assert "Shipping Instructions" in problems
    assert "Shipping Bill" in problems
    assert "18,400 kg" in problems and "18,000 kg" in problems

    # Resolve all missing docs and fix weight on both Invoice and Packing List to 18,000 kg
    for doc_type, fn, meta in (
        ("shipping_instructions", "SI_104.pdf", {}),
        ("shipping_bill", "SB_104.pdf", {}),
        ("invoice", "Inv_104_v3.pdf", {"product": "Handwoven Cotton Shirts", "cartons": 240, "gross_weight_kg": 18000}),
        ("packing_list", "PL_104_v2.pdf", {"product": "Handwoven Cotton Shirts", "cartons": 240, "gross_weight_kg": 18000}),
    ):
        assert client.post("/api/documents", headers=exp_headers, json={
            "shipment_id": "ship-xpt-104",
            "doc_type": doc_type,
            "filename": fn,
            "metadata": meta,
        }).status_code == 200

    clean = client.get("/api/shipments/ship-xpt-104/documents/check", headers=exp_headers).json()
    assert clean["consistent"] is True
    assert clean["issues"] == []


def test_quotes_compare_tags_best_value_and_risk_preference(monkeypatch):
    exp_headers = {"X-Actor-Role": "exporter"}
    partner_headers = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}

    assert client.get("/api/shipments/ship-xpt-104/quotes/compare", headers=partner_headers).status_code == 403

    monkeypatch.setattr(assistant, "_get_groq_client", lambda: (_ for _ in ()).throw(TimeoutError("Simulated timeout")))
    res = client.get("/api/shipments/ship-xpt-104/quotes/compare", headers=exp_headers)
    assert res.status_code == 200
    body = res.json()
    assert "0.50" in body["formula"]
    assert body["cheapest_id"] == "quote-104-2"
    assert body["fastest_id"] == "quote-104-1"
    assert body["top_rated_id"] == "quote-104-1"
    assert body["best_value_id"] == "quote-104-1"
    assert body["recommended_id"] == body["fastest_id"]
    assert body["source"] == "rules"
    assert "OceanBridge" in body["recommendation"]

    by_id = {q["id"]: q for q in body["quotes"]}
    assert "Cheapest" in by_id["quote-104-2"]["tags"]
    assert {"Fastest", "Top rated", "Best value"} <= set(by_id["quote-104-1"]["tags"])
    assert by_id["quote-104-2"]["price_diff_vs_best_value"] == -90.0
    assert by_id["quote-104-2"]["days_diff_vs_best_value"] == 2


def test_configurable_rules_endpoint_fallback_and_destination_docs(tmp_path, caplog):
    from app import rules as rules_mod

    exp_headers = {"X-Actor-Role": "exporter"}
    res = client.get("/api/rules", headers=exp_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["source"] == "rules.json"
    assert body["cutoff_thresholds_hours"] == {"amber": 24, "red": 6}
    assert body["milestones"][0] == "Pickup" and body["milestones"][-1] == "Arrived"
    assert "certificate_of_origin" in body["required_documents"]["Rotterdam"]

    # Country/port-specific doc rule applies in document check
    eu_ship = client.post("/api/shipments", headers=exp_headers, json={
        "exporter_name": "Kaveri Weaves MSME",
        "origin_port": "Mundra",
        "destination_port": "Rotterdam",
        "cargo_type": "Cotton Garments",
        "container_count": "1 x 20ft FCL",
        "etd_cutoff": db._cutoff_str(72),
        "vgm_cutoff": db._cutoff_str(48),
        "si_cutoff": db._cutoff_str(36),
    }).json()["shipment"]
    chk = client.get(f"/api/shipments/{eu_ship['id']}/documents/check", headers=exp_headers).json()
    assert any(i["doc_type"] == "certificate_of_origin" for i in chk["issues"])

    # Missing file falls back safely with warning logged
    with caplog.at_level("WARNING", logger="xportpro.rules"):
        missing_loaded = rules_mod.reload_rules(tmp_path / "does_not_exist.json")
    assert missing_loaded["source"] == "defaults"
    assert any("using built-in defaults" in rec.message.lower() for rec in caplog.records)

    # Invalid JSON file falls back safely with warning logged
    bad_file = tmp_path / "bad_rules.json"
    bad_file.write_text("{not valid json", encoding="utf-8")
    caplog.clear()
    with caplog.at_level("WARNING", logger="xportpro.rules"):
        invalid_loaded = rules_mod.reload_rules(bad_file)
    assert invalid_loaded["source"] == "defaults"
    assert any("could not load rules" in rec.message.lower() for rec in caplog.records)

    # Restore workspace rules.json
    restored = rules_mod.reload_rules()
    assert restored["source"] == "rules.json"


def test_shipment_summary_export_csv_and_pdf():
    exp_headers = {"X-Actor-Role": "exporter"}
    unassigned_partner = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-ff-02"}

    # Unassigned partner cannot export shipment summary
    assert client.get("/api/shipments/ship-xpt-104/export?format=csv", headers=unassigned_partner).status_code == 403
    assert client.get("/api/shipments/ship-xpt-104/export?format=xml", headers=exp_headers).status_code == 400

    # CSV export includes all required sections and IST timestamps
    csv_resp = client.get("/api/shipments/ship-xpt-104/export?format=csv", headers=exp_headers)
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    csv_text = csv_resp.text
    for expected in ("Shipment Details", "XPT-2026-104", "Risk Summary", "Milestones", "Tasks", "Documents", "Open Alerts", "Audit Log", "IST"):
        assert expected in csv_text

    # PDF export generates valid PDF bytes containing key sections
    pdf_resp = client.get("/api/shipments/ship-xpt-104/export?format=pdf", headers=exp_headers)
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"].startswith("application/pdf")
    raw_pdf = pdf_resp.content
    assert raw_pdf.startswith(b"%PDF-1.4")
    assert b"%%EOF" in raw_pdf
    for marker in (b"XPT-2026-104", b"RISK STATUS", b"MILESTONES \\(IST\\)", b"TASKS & STATUS", b"DOCUMENTS", b"OPEN ALERTS", b"AUDIT LOG \\(IST\\)"):
        assert marker in raw_pdf


def test_i18n_hindi_partner_page_and_first_run_guide():
    # Single i18n dictionary contains EN + HI partner statuses, milestones, and actions
    i18n_resp = client.get("/static/i18n.json")
    assert i18n_resp.status_code == 200
    i18n = i18n_resp.json()
    assert "en" in i18n and "hi" in i18n
    assert "Acknowledge" in i18n["en"]["btn_acknowledge"]
    assert i18n["hi"]["statuses"]["completed"] == "पूर्ण"
    assert i18n["hi"]["milestones"]["Sailed"] == "रवाना (जहाज़)"

    # Magic-link partner page supports ?lang=hi
    integrations = client.get("/api/integrations").json()["integrations"]
    token = next(i["magic_token"] for i in integrations if i.get("magic_token"))
    hi_page = client.get(f"/partner/{token}?lang=hi")
    assert hi_page.status_code == 200
    assert 'lang="hi"' in hi_page.text
    assert "माइलस्टोन अपडेट भेजें" in hi_page.text
    assert "रवाना (जहाज़)" in hi_page.text

    # Index HTML renders first-run guide, export button, rules panel, and Hindi toggle
    index_html = client.get("/").text
    assert 'id="firstRunGuide"' in index_html
    assert 'id="exportSummaryBtn"' in index_html
    assert 'id="rulesPanel"' in index_html
    assert 'id="partnerLangToggle"' in index_html
    assert 'id="workspace-reverse-plan"' in index_html
    assert 'id="workspace-detention"' in index_html


def test_disruption_playbook_workflow_with_ai_fallback(monkeypatch):
    exp_headers = {"X-Actor-Role": "exporter"}
    monkeypatch.setattr(assistant, "_get_groq_client", lambda: (_ for _ in ()).throw(TimeoutError("Groq offline")))

    # Non-exporter cannot trigger playbook
    assert client.post("/api/shipments/ship-xpt-104/disruption-playbook", headers={"X-Actor-Role": "partner", "X-Provider-Id": "prov-cb-01"}, json={
        "alert_type": "vessel_delay", "delay_hours": 24, "message": "Feeder vessel delayed",
    }).status_code == 403

    ship_before = client.get("/api/shipments/ship-xpt-104", headers=exp_headers).json()["shipment"]
    orig_si = ship_before["si_cutoff"]

    res = client.post("/api/shipments/ship-xpt-104/disruption-playbook", headers=exp_headers, json={
        "alert_type": "vessel_delay",
        "delay_hours": 24,
        "message": "MV Gulf Star berth congestion at JNPT (+24h)",
    })
    assert res.status_code == 200
    body = res.json()
    pb = body["playbook"]
    assert pb["summary_source"] == "rules"
    assert pb["original_etd"] != pb["revised_etd"]
    assert pb["original_eta"] != pb["revised_eta"]
    assert len(pb["actions"]) >= 3
    assert 1 <= len(pb["backup_suggestions"]) <= 3
    assert all(b["directory_suggestion"] is True for b in pb["backup_suggestions"])
    assert pb["cutoffs_confirmed"] is False

    # Reverse plan detects ETD shift immediately
    assert body["reverse_plan"]["out_of_date"] is True

    # Cut-offs are proposed before saving — SI unchanged until confirmed
    assert body["shipment"]["si_cutoff"] == orig_si
    confirm = client.post(
        f"/api/shipments/ship-xpt-104/disruption-playbook/{pb['id']}/confirm-cutoffs",
        headers=exp_headers,
        json={
            "si_cutoff": pb["proposed_cutoffs"]["proposed_si"],
            "vgm_cutoff": pb["proposed_cutoffs"]["proposed_vgm"],
            "gate_in_cutoff": pb["proposed_cutoffs"]["proposed_gate_in"],
        },
    )
    assert confirm.status_code == 200
    assert confirm.json()["playbook"]["cutoffs_confirmed"] is True
    assert confirm.json()["shipment"]["si_cutoff"] == pb["proposed_cutoffs"]["proposed_si"]

    # Assigned partners notified, audit & thread updated, buyer tracking link shows delay note only
    msgs = client.get("/api/messages", params={"shipment_id": "ship-xpt-104"}).json()["messages"]
    assert any("Disruption Playbook" in m["sender_name"] for m in msgs)
    audits = client.get("/api/audit-logs", params={"shipment_id": "ship-xpt-104"}).json()["audit_logs"]
    assert any(a["action"] == "disruption_playbook_triggered" for a in audits)

    track_html = client.get(f"/track/{ship_before['tracking_token']}").text
    assert "Schedule Advisory" in track_html
    assert "1480" not in track_html

    # Risk causes include the active disruption
    risk = client.get("/api/shipments/ship-xpt-104/risk", headers=exp_headers).json()
    assert any("Disruption active" in c["text"] for c in risk["causes"])

    # Customs Hold playbook uses rule-based ICEGATE / CHA steps
    hold = client.post("/api/shipments/ship-xpt-104/disruption-playbook", headers=exp_headers, json={
        "alert_type": "customs_hold", "delay_hours": 12, "message": "RMS query raised",
    }).json()["playbook"]
    assert any("cha" in a["step"].lower() for a in hold["actions"])


def test_reverse_planned_timeline_task_creation_and_recalculate():
    exp_headers = {"X-Actor-Role": "exporter"}

    # Shipment departing in 30h -> steps >30h before ETD (documents_ready -42h, etc.) are overdue!
    ship = client.post("/api/shipments", headers=exp_headers, json={
        "exporter_name": "Reverse Plan MSME",
        "origin_port": "Nhava Sheva",
        "destination_port": "Jebel Ali",
        "cargo_type": "Textiles",
        "etd_cutoff": db._cutoff_str(30),
        "vgm_cutoff": db._cutoff_str(12),
        "si_cutoff": db._cutoff_str(6),
    }).json()["shipment"]

    plan_res = client.get(f"/api/shipments/{ship['id']}/reverse-plan", headers=exp_headers)
    assert plan_res.status_code == 200
    plan = plan_res.json()
    assert plan["out_of_date"] is False
    steps_by_key = {s["key"]: s for s in plan["steps"]}
    assert steps_by_key["factory_pickup"]["completed"] is True  # Pickup milestone seeded by create_shipment
    assert steps_by_key["documents_ready"]["overdue"] is True
    assert all("IST" in s["due_at_ist"] and s["owner_role"] in {"exporter", "partner"} for s in plan["steps"])

    # Overdue reverse plan steps feed compute_risk
    risk = client.get(f"/api/shipments/{ship['id']}/risk", headers=exp_headers).json()
    assert any("Reverse plan step" in c["text"] for c in risk["causes"])

    # Create tasks from plan skips completed steps (factory_pickup) and skips existing tasks on repeat call
    created = client.post(f"/api/shipments/{ship['id']}/reverse-plan/create-tasks", headers=exp_headers).json()
    assert len(created["created_tasks"]) == 6
    assert any("Factory Pickup" in s for s in created["skipped_steps"])

    repeat = client.post(f"/api/shipments/{ship['id']}/reverse-plan/create-tasks", headers=exp_headers).json()
    assert len(repeat["created_tasks"]) == 0
    assert len(repeat["skipped_steps"]) == 7

    # Shifting ETD triggers out_of_date; Recalculate brings plan back in sync
    client.post(f"/api/shipments/{ship['id']}/disruption-playbook", headers=exp_headers, json={
        "alert_type": "vessel_delay", "delay_hours": 24, "message": "ETD shifted +24h",
    })
    stale = client.get(f"/api/shipments/{ship['id']}/reverse-plan", headers=exp_headers).json()
    assert stale["out_of_date"] is True

    recalc = client.post(f"/api/shipments/{ship['id']}/reverse-plan/recalculate", headers=exp_headers).json()
    assert recalc["out_of_date"] is False


def test_quote_validity_expired_blocking_and_rate_change():
    exp_headers = {"X-Actor-Role": "exporter"}

    # Check seeded quote validity statuses on ship-xpt-104
    quotes = client.get("/api/quotes", headers=exp_headers, params={"shipment_id": "ship-xpt-104"}).json()["quotes"]
    by_id = {q["id"]: q for q in quotes}
    assert by_id["quote-104-1"]["validity_status"] == "valid"
    assert by_id["quote-104-3"]["validity_status"] == "expiring_soon"

    # Expired quote cannot be selected (returns 400)
    past_iso = (db.datetime.now(db.IST) - db.timedelta(hours=5)).isoformat()
    exp_q = client.post("/api/quotes", headers=exp_headers, json={
        "shipment_id": "ship-xpt-104",
        "provider_id": "prov-sl-01",
        "price": 1250,
        "currency": "USD",
        "transit_days": 5,
        "validity_days": 1,
        "expires_at": past_iso,
    }).json()["quote"]
    assert exp_q["validity_status"] == "expired"
    blocked = client.post(f"/api/quotes/{exp_q['id']}/select", headers=exp_headers)
    assert blocked.status_code == 400
    assert "expired" in blocked.json()["detail"].lower()

    # Rate change on unselected quote archives v1, creates v2 with price diff, triggers alert, and re-runs comparison tags
    rc = client.post("/api/quotes/quote-104-1/rate-change", headers=exp_headers, json={"new_price": 1320})
    assert rc.status_code == 200
    rc_body = rc.json()
    assert rc_body["previous_quote"]["is_latest"] is False
    assert rc_body["new_quote"]["version"] == 2
    assert rc_body["price_diff_amount"] == -160.0
    assert rc_body["notification"]["trigger_type"] == "rate_change"

    cmp = client.get("/api/shipments/ship-xpt-104/quotes/compare", headers=exp_headers).json()
    assert cmp["cheapest_id"] == rc_body["new_quote"]["id"]
    assert len(cmp["quote_history"]) >= 1

    # Select v2 quote, then simulate partner changing rate -> selected shipment price must NOT change silently!
    assert client.post(f"/api/quotes/{rc_body['new_quote']['id']}/select", headers=exp_headers).status_code == 200
    partner_hdrs = {"X-Actor-Role": "partner", "X-Provider-Id": "prov-ff-01"}
    rc_sel = client.post(f"/api/quotes/{rc_body['new_quote']['id']}/rate-change", headers=partner_hdrs, json={"new_price": 1490})
    assert rc_sel.status_code == 200
    rc_sel_body = rc_sel.json()
    assert rc_sel_body["was_selected"] is True
    assert rc_sel_body["new_quote"]["pending_exporter_approval"] is True
    assert rc_sel_body["notification"]["severity"] == "critical"
    ship_now = client.get("/api/shipments/ship-xpt-104", headers=exp_headers).json()["shipment"]
    assert ship_now["selected_price"] == 1320.0  # Unchanged until exporter confirms


def test_detention_demurrage_countdown_and_simulated_time():
    exp_headers = {"X-Actor-Role": "exporter"}

    # Origin Gate-In already happened -12h on ship-xpt-104; default 5 free days -> ~4.5d left (green)
    dd_init = client.get("/api/shipments/ship-xpt-104/detention", headers=exp_headers).json()
    assert dd_init["origin"]["started"] is True
    assert dd_init["origin"]["status"] == "green"
    assert dd_init["destination"]["started"] is False

    # Lower origin_free_days to 2 + set optional daily charge estimate -> triggers Amber (<=2 days) + alert + risk cause
    dd_amber = client.patch("/api/shipments/ship-xpt-104/detention-settings", headers=exp_headers, json={
        "origin_free_days": 2,
        "origin_daily_charge_estimate": 150,
    }).json()
    assert dd_amber["origin"]["status"] == "amber"
    assert dd_amber["origin"]["free_days_left"] <= 2.0

    notifs = client.get("/api/notifications", headers=exp_headers, params={"shipment_id": "ship-xpt-104"}).json()["notifications"]
    assert any(n["trigger_type"] == "detention_alert" for n in notifs)
    risk_amber = client.get("/api/shipments/ship-xpt-104/risk", headers=exp_headers).json()
    assert any("detention/demurrage" in c["text"].lower() for c in risk_amber["causes"])

    # Simulate +48h passing -> free time used up -> Red + accrued estimate computed
    client.post("/api/shipments/ship-xpt-104/simulate-time", headers=exp_headers, json={"hours": 48})
    dd_red = client.get("/api/shipments/ship-xpt-104/detention", headers=exp_headers).json()
    assert dd_red["origin"]["status"] == "red"
    assert dd_red["origin"]["free_days_left"] < 0
    assert dd_red["origin"]["estimated_accrued"] > 0


def test_supabase_empty_table_health_and_vercel_config(monkeypatch):
    import json
    from pathlib import Path

    # 1. Empty table result (data=[]) still reports 'supabase'
    class EmptyQuery:
        def select(self, *args): return self
        def limit(self, *args): return self
        def execute(self): return SimpleNamespace(data=[])

    class EmptyTableSupabase:
        def table(self, name): return EmptyQuery()

    monkeypatch.setattr(db, "supabase", EmptyTableSupabase())
    assert client.get("/api/health").json() == {"status": "ok", "db": "supabase"}

    # 2. Missing table (APIError PGRST205) still reports 'supabase' if REST root responds < 400
    class APIError(Exception):
        pass

    class MissingTableQuery:
        def select(self, *args): return self
        def limit(self, *args): return self
        def execute(self): raise APIError("Could not find the table")

    class MissingTableSupabase:
        def table(self, name): return MissingTableQuery()

    import httpx
    monkeypatch.setattr(db, "supabase", MissingTableSupabase())
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "test-anon-key")
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: SimpleNamespace(status_code=200))
    assert client.get("/api/health").json() == {"status": "ok", "db": "supabase"}

    # 3. Missing credentials + no initialized client -> 'local_fallback'
    monkeypatch.setattr(db, "supabase", None)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    assert client.get("/api/health").json() == {"status": "ok", "db": "local_fallback"}

    # 4. Vercel root config & git tracking check
    root = Path(__file__).resolve().parent.parent
    assert not (root / "Dockerfile").exists()
    gitignore_lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "*.txt" not in [ln.strip() for ln in gitignore_lines]

    vercel_cfg = json.loads((root / "vercel.json").read_text(encoding="utf-8"))
    assert vercel_cfg["version"] == 2
    assert {"src": "api/index.py", "use": "@vercel/python"} in vercel_cfg["builds"]
    assert {"src": "static/**", "use": "@vercel/static"} in vercel_cfg["builds"]
    assert (root / "api" / "index.py").exists()
    from api.index import app as vercel_app
    assert vercel_app is main.app

    # 5. Vercel read-only filesystem fallback uses /tmp SQLite path
    monkeypatch.setenv("VERCEL", "1")
    assert db._fallback_db_path().as_posix() == "/tmp/xportpro_local_fallback.db"
