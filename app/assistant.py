"""Shipment context, risk engine, document check, quote comparison, and AI chat assistant."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from typing import Any

from opentelemetry import trace

from app import db, rules
from app.matcher import MODEL as MATCHER_MODEL, _get_client as _get_groq_client
from app.otel_setup import telemetry, tracer

logger = logging.getLogger("xportpro.assistant")

# 60-second in-memory cache to avoid duplicate Groq quota usage for identical prompts.
_AI_CACHE: dict[tuple[str, ...], tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SECONDS = 60.0

CHAT_SYSTEM_PROMPT = (
    "You are a logistics assistant for an exporter. Answer only using the provided shipment data. "
    "If the data does not contain the answer, say you don't know. Be concise: a one-line summary, "
    "then bullet reasons, then suggested actions. Mention which tasks, documents or milestones you used."
)

_SHIPMENT_KEYWORDS = (
    "shipment", "delay", "delayed", "late", "pending", "doc", "docs", "document", "documents",
    "invoice", "packing", "shipping", "bill", "si", "vgm", "gate", "cut-off", "cutoff", "task",
    "tasks", "acknowledge", "acknowledged", "partner", "stakeholder", "stakeholders",
    "milestone", "milestones", "pickup", "loaded", "sailed", "arrived", "leo", "alert",
    "alerts", "risk", "status", "next", "cargo", "etd", "eta", "quote", "quotes", "weight",
    "mismatch", "xpt", "disruption", "playbook", "customs", "hold", "congestion",
    "detention", "demurrage", "free", "plan", "timeline", "rate", "price", "expired", "validity",
)


def clear_ai_cache() -> None:
    _AI_CACHE.clear()


def _cache_get(key: tuple[str, ...]) -> dict[str, Any] | None:
    entry = _AI_CACHE.get(key)
    if not entry:
        return None
    ts, value = entry
    if (time.monotonic() - ts) > _CACHE_TTL_SECONDS:
        _AI_CACHE.pop(key, None)
        return None
    return dict(value)


def _cache_set(key: tuple[str, ...], value: dict[str, Any]) -> None:
    _AI_CACHE[key] = (time.monotonic(), dict(value))


def _milestone_reached(milestones: list[dict[str, Any]], stage: str) -> bool:
    seq = rules.get_milestones()
    if stage not in seq:
        return False
    target_idx = seq.index(stage)
    return any(
        seq.index(m["status"]) >= target_idx
        for m in milestones
        if m.get("status") in seq
    )


def get_shipment_context(shipment_id: str) -> dict[str, Any] | None:
    """Assemble compact, factual shipment context for risk scoring and AI explanation."""
    shipment = db.get_shipment(shipment_id)
    if not shipment:
        return None

    sid = shipment["id"]
    offset_h = int(shipment.get("simulated_offset_hours") or 0)
    effective_now = datetime.now(db.IST) + timedelta(hours=offset_h)

    milestones = db.list_milestones(sid)
    raw_tasks = db.list_tasks(sid)
    raw_docs = db.list_documents(sid)
    open_alerts = [n for n in db.list_notifications(sid) if not n.get("acknowledged")]
    messages = db.list_messages(sid)[-10:]

    tasks: list[dict[str, Any]] = []
    for t in raw_tasks:
        created_dt = db.parse_ist_datetime(t.get("created_at"))
        due_dt = db.parse_ist_datetime(t.get("due_at"))
        unacked_hours = 0.0
        if t.get("status") == "assigned" and created_dt:
            unacked_hours = round(max(0.0, (effective_now - created_dt).total_seconds() / 3600.0), 2)
        overdue = bool(t.get("status") != "completed" and due_dt and effective_now > due_dt)
        tasks.append({
            "id": t["id"],
            "title": t["title"],
            "owner": t.get("provider_name") or t.get("provider_id"),
            "provider_id": t.get("provider_id"),
            "due_date": t.get("due_at"),
            "status": t["status"],
            "overdue": overdue,
            "unacknowledged_for_hours": unacked_hours,
        })

    documents = [
        {
            "id": d["id"],
            "type": d["doc_type"],
            "filename": d["filename"],
            "version": d["version"],
            "access_level": d["access_level"],
            "uploaded_by_role": d.get("uploaded_by_role"),
            "content_summary": d.get("content_summary") or "",
            "metadata": d.get("metadata") or {},
        }
        for d in raw_docs
    ]
    present_doc_types = {d["type"] for d in documents}

    si_dt = db.parse_ist_datetime(shipment.get("si_cutoff"))
    vgm_dt = db.parse_ist_datetime(shipment.get("vgm_cutoff"))
    gate_in_raw = shipment.get("gate_in_cutoff")
    gate_in_dt = db.parse_ist_datetime(gate_in_raw) if gate_in_raw else (
        (vgm_dt - timedelta(hours=4)) if vgm_dt else ((si_dt - timedelta(hours=2)) if si_dt else None)
    )

    def _cutoff_entry(key: str, label: str, dt: datetime | None, raw_str: str | None, pending: bool) -> dict[str, Any]:
        hours_rem = round((dt - effective_now).total_seconds() / 3600.0, 2) if dt else None
        return {
            "key": key,
            "label": label,
            "cutoff_at": raw_str or (dt.strftime("%Y-%m-%d %H:%M IST") if dt else None),
            "hours_remaining": hours_rem,
            "pending": pending,
        }

    cutoffs = {
        "si": _cutoff_entry(
            "si",
            "SI Cut-off",
            si_dt,
            shipment.get("si_cutoff"),
            "shipping_instructions" not in present_doc_types,
        ),
        "vgm": _cutoff_entry(
            "vgm",
            "VGM Cut-off",
            vgm_dt,
            shipment.get("vgm_cutoff"),
            not _milestone_reached(milestones, "VGM Done"),
        ),
        "gate_in": _cutoff_entry(
            "gate_in",
            "Gate-In Cut-off",
            gate_in_dt,
            gate_in_raw,
            not _milestone_reached(milestones, "Gate-In"),
        ),
    }

    return {
        "shipment": {
            "id": sid,
            "number": shipment["reference_code"],
            "exporter_name": shipment["exporter_name"],
            "route": f"{shipment['origin_port']} -> {shipment['destination_port']}",
            "origin_port": shipment["origin_port"],
            "destination_port": shipment["destination_port"],
            "cargo": f"{shipment['cargo_type']} ({shipment['container_count']})",
            "current_stage": shipment["status"],
            "etd": shipment.get("etd_cutoff"),
        },
        "milestones": [
            {
                "status": m["status"],
                "location": m["location"],
                "note": m["note"],
                "vgm_weight_kg": m.get("vgm_weight_kg"),
                "source": m.get("source"),
                "provider_name": m.get("provider_name"),
                "timestamp": m["created_at"],
            }
            for m in milestones
        ],
        "tasks": tasks,
        "documents": documents,
        "cutoffs": cutoffs,
        "open_alerts": [
            {
                "id": a["id"],
                "trigger_type": a["trigger_type"],
                "severity": a["severity"],
                "title": a["title"],
                "message": a["message"],
            }
            for a in open_alerts
        ],
        "last_messages": [
            {
                "sender_role": m["sender_role"],
                "sender_name": m["sender_name"],
                "body": m["body"],
                "is_query": m.get("is_query", False),
                "timestamp": m["created_at"],
            }
            for m in messages
        ],
        "disruptions": db.list_disruptions(sid),
        "reverse_plan": db.get_reverse_plan(sid),
        "detention_demurrage": db.compute_detention_demurrage(sid),
        "effective_now_ist": effective_now.isoformat(),
    }


def _extract_doc_fields(doc: dict[str, Any]) -> dict[str, Any]:
    meta = dict(doc.get("metadata") or {})
    summary = str(doc.get("content_summary") or "")
    if "gross_weight_kg" not in meta:
        w_match = re.search(r"([\d,]+(?:\.\d+)?)\s*kg", summary, flags=re.IGNORECASE)
        if w_match:
            try:
                meta["gross_weight_kg"] = float(w_match.group(1).replace(",", ""))
            except ValueError:
                pass
    if "cartons" not in meta:
        c_match = re.search(r"([\d,]+)\s*carton", summary, flags=re.IGNORECASE)
        if c_match:
            try:
                meta["cartons"] = int(c_match.group(1).replace(",", ""))
            except ValueError:
                pass
    return meta


def check_shipment_documents(shipment_id: str) -> list[dict[str, Any]]:
    """Inspect stored document fields, VGM milestone weight, and versions (no PDF parsing)."""
    raw_docs = db.list_documents(shipment_id)
    milestones = db.list_milestones(shipment_id)
    sb_filed = _milestone_reached(milestones, "Shipping Bill Filed")

    by_type: dict[str, list[dict[str, Any]]] = {}
    for d in raw_docs:
        by_type.setdefault(d["doc_type"], []).append(d)
    for doc_list in by_type.values():
        doc_list.sort(key=lambda item: int(item.get("version") or 1), reverse=True)

    issues: list[dict[str, Any]] = []

    # 1. Missing required documents (loaded per destination from rules.json)
    shipment = db.get_shipment(shipment_id)
    dest = shipment.get("destination_port") if shipment else None
    label_catalog = {
        "invoice": "Commercial Invoice",
        "packing_list": "Packing List",
        "shipping_instructions": "Shipping Instructions",
        "shipping_bill": "Shipping Bill",
        "certificate_of_origin": "Certificate of Origin",
        "eur1_certificate": "EUR.1 Movement Certificate",
        "isf_filing": "Importer Security Filing (ISF)",
    }
    required_keys = rules.get_required_docs_for_destination(dest)
    required_labels = {
        k: label_catalog.get(k, k.replace("_", " ").title())
        for k in required_keys
    }
    for doc_type, label in required_labels.items():
        if doc_type not in by_type:
            if doc_type == "shipping_bill":
                sev = "red" if sb_filed else "amber"
                prob = (
                    "Shipping Bill document is missing even though 'Shipping Bill Filed' milestone is marked complete."
                    if sb_filed
                    else "Shipping Bill document has not been uploaded yet."
                )
            else:
                sev = "amber"
                prob = f"{label} is missing from the Document Vault."
            issues.append({
                "severity": sev,
                "document": label,
                "doc_type": doc_type,
                "is_missing": True,
                "problem": prob,
                "suggested_fix": f"Upload {label} to the Document Vault.",
                "action_type": "upload",
                "owner_role": "partner" if doc_type in {"shipping_bill", "isf_filing"} else "exporter",
            })

    # 2. Invoice vs Packing List mismatches (product, cartons/qty, weight)
    latest_inv = by_type.get("invoice", [None])[0]
    latest_pl = by_type.get("packing_list", [None])[0]
    if latest_inv and latest_pl:
        inv_f = _extract_doc_fields(latest_inv)
        pl_f = _extract_doc_fields(latest_pl)

        inv_prod = str(inv_f.get("product") or "").strip()
        pl_prod = str(pl_f.get("product") or "").strip()
        if inv_prod and pl_prod and inv_prod.lower() != pl_prod.lower():
            issues.append({
                "severity": "red",
                "document": "Commercial Invoice vs Packing List",
                "doc_type": "packing_list",
                "problem": f"Product description differs: Invoice says '{inv_prod}' while Packing List says '{pl_prod}'.",
                "suggested_fix": "Align product description and upload a revised Packing List or Invoice.",
                "action_type": "upload",
                "owner_role": "exporter",
            })

        inv_qty = inv_f.get("cartons") or inv_f.get("quantity")
        pl_qty = pl_f.get("cartons") or pl_f.get("quantity")
        if inv_qty is not None and pl_qty is not None and float(inv_qty) != float(pl_qty):
            issues.append({
                "severity": "red",
                "document": "Commercial Invoice vs Packing List",
                "doc_type": "packing_list",
                "problem": f"Carton/quantity mismatch: Invoice lists {inv_qty} vs Packing List {pl_qty}.",
                "suggested_fix": "Upload corrected Commercial Invoice or Packing List with matching carton count.",
                "action_type": "upload",
                "owner_role": "exporter",
            })

        inv_wt = inv_f.get("gross_weight_kg")
        pl_wt = pl_f.get("gross_weight_kg")
        if inv_wt is not None and pl_wt is not None and float(inv_wt) != float(pl_wt):
            issues.append({
                "severity": "amber",
                "document": "Commercial Invoice vs Packing List",
                "doc_type": "packing_list",
                "problem": f"Gross weight mismatch: Invoice lists {inv_wt:,.0f} kg vs Packing List {pl_wt:,.0f} kg.",
                "suggested_fix": "Reconcile gross weight between Invoice and Packing List.",
                "action_type": "upload",
                "owner_role": "exporter",
            })

    # 3. Packing List gross weight vs VGM milestone weight (>2% diff)
    vgm_weight = None
    for m in reversed(milestones):
        if m.get("status") == "VGM Done":
            if m.get("vgm_weight_kg") is not None:
                vgm_weight = float(m["vgm_weight_kg"])
            else:
                match = re.search(r"([\d,]+(?:\.\d+)?)\s*kg", str(m.get("note") or ""), flags=re.IGNORECASE)
                if match:
                    vgm_weight = float(match.group(1).replace(",", ""))
            break
    if latest_pl and vgm_weight:
        pl_wt = _extract_doc_fields(latest_pl).get("gross_weight_kg")
        if pl_wt is not None and vgm_weight > 0:
            diff_pct = abs(float(pl_wt) - float(vgm_weight)) / float(vgm_weight)
            if diff_pct > 0.02:
                issues.append({
                    "severity": "red",
                    "document": "Packing List vs VGM",
                    "doc_type": "packing_list",
                    "problem": (
                        f"Packing List gross weight ({float(pl_wt):,.0f} kg) differs from VGM weight "
                        f"({float(vgm_weight):,.0f} kg) by {diff_pct * 100:.1f}% (>2%)."
                    ),
                    "suggested_fix": "Upload updated Packing List matching verified VGM weight or notify warehouse/CHA.",
                    "action_type": "upload",
                    "owner_role": "exporter",
                })

    # 4. Outdated version shared with stakeholders while newer version is restricted
    for doc_type, versions in by_type.items():
        if len(versions) > 1:
            latest = versions[0]
            older_shared = [v for v in versions[1:] if v.get("access_level") != "exporter_only"]
            if latest.get("access_level") == "exporter_only" and older_shared:
                label = required_labels.get(doc_type, doc_type.replace("_", " ").title())
                issues.append({
                    "severity": "amber",
                    "document": label,
                    "doc_type": doc_type,
                    "problem": f"Outdated v{older_shared[0]['version']} is shared with stakeholders while newer v{latest['version']} is exporter-only.",
                    "suggested_fix": f"Share {label} v{latest['version']} with assigned stakeholders.",
                    "action_type": "message",
                    "owner_role": "exporter",
                })

    return issues


def compute_risk(context: dict[str, Any]) -> dict[str, Any]:
    """Compute rule-based shipment risk status, 0-100 score, and causes with evidence."""
    causes: list[dict[str, Any]] = []
    cutoffs = context.get("cutoffs", {})
    docs = context.get("documents", [])
    present_docs = {d["type"] for d in docs}
    tasks = context.get("tasks", [])
    milestones = context.get("milestones", [])
    shipment = context.get("shipment", {})
    sid = shipment.get("id")
    effective_now = db.parse_ist_datetime(context.get("effective_now_ist")) or datetime.now(db.IST)

    amber_h, red_h = rules.get_cutoff_thresholds()

    # 1. Cut-off checks (pending and <amber_h = amber; pending and <red_h or passed = red)
    for key in ("si", "vgm", "gate_in"):
        c = cutoffs.get(key)
        if not c or not c.get("pending"):
            continue
        hours_rem = c.get("hours_remaining")
        if hours_rem is None:
            continue
        if hours_rem < red_h:
            status_phrase = (
                f"passed {abs(hours_rem):.1f}h ago"
                if hours_rem <= 0
                else f"due in {hours_rem:.1f}h (<{int(red_h)}h)"
            )
            causes.append({
                "id": f"risk-cutoff-{key}",
                "text": f"{c['label']} {status_phrase} and requirement is still pending.",
                "severity": "red",
                "owner": "exporter" if key == "si" else "partner",
                "suggested_action": "Upload Shipping Instructions immediately" if key == "si" else f"Update {c['label']} milestone immediately",
                "evidence": [f"{c['label']}: {c['cutoff_at']} ({hours_rem:.1f}h remaining)"],
            })
        elif hours_rem < amber_h:
            causes.append({
                "id": f"risk-cutoff-{key}",
                "text": f"{c['label']} due in {hours_rem:.1f}h (<{int(amber_h)}h) while still pending.",
                "severity": "amber",
                "owner": "exporter" if key == "si" else "partner",
                "suggested_action": "Upload Shipping Instructions" if key == "si" else f"Confirm {c['label']} completion",
                "evidence": [f"{c['label']}: {c['cutoff_at']} ({hours_rem:.1f}h remaining)"],
            })

    # 2. Required documents before SI cut-off (driven by rules.json for destination)
    si_hours = (cutoffs.get("si") or {}).get("hours_remaining")
    si_urgent = si_hours is not None and si_hours < red_h
    doc_label_map = {
        "shipping_instructions": "Shipping Instructions",
        "invoice": "Commercial Invoice",
        "packing_list": "Packing List",
        "certificate_of_origin": "Certificate of Origin",
        "eur1_certificate": "EUR.1 Movement Certificate",
        "isf_filing": "Importer Security Filing (ISF)",
    }
    dest_required = rules.get_required_docs_for_destination(shipment.get("destination_port"))
    required_before_si = {
        k: doc_label_map.get(k, k.replace("_", " ").title())
        for k in dest_required
        if k != "shipping_bill"
    }
    if not required_before_si:
        required_before_si = {
            "shipping_instructions": "Shipping Instructions",
            "invoice": "Commercial Invoice",
            "packing_list": "Packing List",
        }
    for doc_type, label in required_before_si.items():
        if doc_type not in present_docs:
            sev = "red" if si_urgent else "amber"
            ev = [f"Missing document: {doc_type}"]
            if si_hours is not None:
                ev.append(f"SI Cut-off: {(cutoffs.get('si') or {}).get('cutoff_at')} ({si_hours:.1f}h remaining)")
            causes.append({
                "id": f"risk-doc-{doc_type}",
                "text": f"Required document missing before SI cut-off: {label}.",
                "severity": sev,
                "owner": "exporter",
                "suggested_action": f"Upload {label} to the Document Vault",
                "evidence": ev,
            })

    # 3. Feed document consistency / VGM mismatch / post-SB missing doc / outdated version issues into risk
    if sid:
        sb_filed = _milestone_reached(milestones, "Shipping Bill Filed")
        for idx, issue in enumerate(check_shipment_documents(sid)):
            dt = issue.get("doc_type")
            # Avoid duplicating missing SI/Invoice/Packing List already evaluated above
            if issue.get("is_missing") and dt in required_before_si:
                continue
            if dt == "shipping_bill" and issue.get("is_missing") and not sb_filed:
                continue
            causes.append({
                "id": f"risk-doccheck-{idx}",
                "text": issue["problem"],
                "severity": issue["severity"],
                "owner": issue.get("owner_role", "exporter"),
                "suggested_action": issue["suggested_fix"],
                "evidence": [f"Document Check ({issue['document']})"],
            })

    # 4. Tasks unacknowledged > 4 hours or overdue (skip completed)
    for t in tasks:
        if t.get("status") == "completed":
            continue
        unacked_h = float(t.get("unacknowledged_for_hours") or 0.0)
        is_overdue = bool(t.get("overdue"))
        if is_overdue or (t.get("status") == "assigned" and unacked_h > 4.0):
            sev = "red" if (is_overdue or unacked_h > 12.0) else "amber"
            reason = "overdue" if is_overdue else f"unacknowledged for {unacked_h:.1f}h (>4h)"
            causes.append({
                "id": f"risk-task-{t['id']}",
                "text": f"Task '{t['title']}' assigned to {t['owner']} is {reason}.",
                "severity": sev,
                "owner": "partner",
                "suggested_action": f"Nudge {t['owner']} or reassign task",
                "evidence": [
                    f"Task: {t['title']} (owner: {t['owner']}, status: {t['status']}, due: {t['due_date']})"
                ],
            })

    # 5. Milestone later than expected for current time (skip if Arrived)
    if shipment.get("current_stage") != "Arrived":
        etd_dt = db.parse_ist_datetime(shipment.get("etd"))
        sailed_done = _milestone_reached(milestones, "Sailed")
        last_ms = milestones[-1] if milestones else None
        last_dt = db.parse_ist_datetime(last_ms.get("timestamp")) if last_ms else None
        stalled_h = ((effective_now - last_dt).total_seconds() / 3600.0) if last_dt else 0.0

        if etd_dt and effective_now > etd_dt and not sailed_done:
            causes.append({
                "id": "risk-milestone-etd",
                "text": f"Milestone 'Sailed' is overdue past ETD ({shipment.get('etd')}).",
                "severity": "red",
                "owner": "partner",
                "suggested_action": "Confirm vessel departure with shipping line / forwarder",
                "evidence": [f"Current stage: {shipment.get('current_stage')}", f"ETD: {shipment.get('etd')}"],
            })
        elif stalled_h > 12.0 and last_ms:
            causes.append({
                "id": "risk-milestone-stalled",
                "text": f"Milestone '{shipment.get('current_stage')}' has not progressed for {stalled_h:.1f}h.",
                "severity": "amber",
                "owner": "partner",
                "suggested_action": "Request milestone update from assigned stakeholder",
                "evidence": [f"Last milestone: {last_ms['status']} at {last_ms['location']} ({stalled_h:.1f}h ago)"],
            })

    # 6. Item 1: Active disruption playbooks feed into risk causes
    for dis in context.get("disruptions", []):
        if dis.get("resolved"):
            continue
        sev = "red" if not dis.get("cutoffs_confirmed") else "amber"
        action = (
            "Confirm revised SI/VGM/Gate-In cut-offs in Disruption Playbook"
            if not dis.get("cutoffs_confirmed")
            else "Complete disruption action checklist or assign a backup stakeholder"
        )
        causes.append({
            "id": f"risk-disruption-{dis['id']}",
            "text": (
                f"Disruption active ({dis['label']}, +{dis['delay_hours']}h): "
                f"ETD shifted {dis['original_etd']} -> {dis['revised_etd']}."
            ),
            "severity": sev,
            "owner": "exporter" if not dis.get("cutoffs_confirmed") else "partner",
            "suggested_action": action,
            "evidence": [f"Disruption {dis['label']}: {dis['message']}"],
        })

    # 7. Item 2: Overdue reverse-planned timeline steps (skip completed steps)
    rev_plan = context.get("reverse_plan") or {}
    if rev_plan.get("out_of_date"):
        causes.append({
            "id": "risk-plan-outdated",
            "text": f"Reverse-planned timeline is out of date after ETD shift to {rev_plan.get('current_etd')}.",
            "severity": "amber",
            "owner": "exporter",
            "suggested_action": "Recalculate reverse timeline from updated ETD",
            "evidence": [f"Planned ETD {rev_plan.get('planned_etd')} != Current ETD {rev_plan.get('current_etd')}"],
        })
    for step in rev_plan.get("steps", []):
        if step.get("overdue") and not step.get("completed"):
            causes.append({
                "id": f"risk-plan-overdue-{step['key']}",
                "text": f"Reverse plan step '{step['label']}' is overdue (was due {step['due_at_ist']}).",
                "severity": "red" if step["key"] in {"si_cutoff", "vgm", "shipping_bill", "leo"} else "amber",
                "owner": step.get("owner_role", "partner"),
                "suggested_action": f"Complete or assign '{step['label']}' immediately",
                "evidence": [f"Reverse Plan: {step['label']} due {step['due_at_ist']}"],
            })

    # 8. Item 4: Detention & Demurrage Amber / Red clocks feed into risk causes
    dd = context.get("detention_demurrage") or {}
    for scope_key in ("origin", "destination"):
        clk = dd.get(scope_key)
        if not clk or not clk.get("started") or clk.get("status") == "green":
            continue
        if clk["status"] == "red":
            causes.append({
                "id": f"risk-dd-{scope_key}",
                "text": f"{clk['label']} free detention/demurrage days used up ({abs(clk['free_days_left']):.1f}d overdue).",
                "severity": "red",
                "owner": "partner",
                "suggested_action": "Expedite vessel departure / container release to stop D&D charges",
                "evidence": [f"D&D {clk['label']}: started at {clk['start_milestone']} ({clk['started_at_ist']})"],
            })
        elif clk["status"] == "amber":
            causes.append({
                "id": f"risk-dd-{scope_key}",
                "text": f"{clk['label']} has only {clk['free_days_left']:.1f} free detention/demurrage day(s) left.",
                "severity": "amber",
                "owner": "partner",
                "suggested_action": "Prioritize container movement before free time expires",
                "evidence": [f"D&D {clk['label']}: {clk['free_days_left']:.1f}d left of {clk['free_days_total']}d"],
            })

    score = 100
    for cause in causes:
        score -= 30 if cause["severity"] == "red" else 15
    score = max(0, min(100, score))

    has_red = any(c["severity"] == "red" for c in causes)
    if score < 40 or has_red:
        status = "red"
    elif score < 70 or causes:
        status = "amber"
    else:
        status = "green"

    return {
        "shipment_id": sid,
        "status": status,
        "score": score,
        "causes": causes,
        "cutoffs": cutoffs,
    }


def _collect_used_facts(context: dict[str, Any], risk: dict[str, Any]) -> list[str]:
    facts: list[str] = []
    ship = context["shipment"]
    facts.append(f"Shipment {ship['number']} ({ship['current_stage']})")
    for c in risk.get("causes", [])[:4]:
        for ev in c.get("evidence", []):
            if ev not in facts:
                facts.append(ev)
    return facts[:6]


def _rule_based_chat_answer(question: str, context: dict[str, Any], risk: dict[str, Any]) -> str:
    q = question.lower()
    ship = context["shipment"]
    causes = risk.get("causes", [])
    tasks = context.get("tasks", [])
    docs = context.get("documents", [])
    cutoffs = context.get("cutoffs", {})

    if "who" in q and ("acknowledge" in q or "task" in q):
        unacked = [t for t in tasks if t["status"] == "assigned"]
        if not unacked:
            return f"All assigned tasks on {ship['number']} have been acknowledged.\n• Current stage: {ship['current_stage']}\n• Suggested action: Monitor upcoming milestones."
        bullets = "\n".join(f"• {t['owner']} has not acknowledged '{t['title']}' ({t['unacknowledged_for_hours']}h pending, due {t['due_date']})." for t in unacked)
        return f"{len(unacked)} stakeholder task(s) are awaiting acknowledgment on {ship['number']}.\n{bullets}\n• Suggested action: Nudge the stakeholder or reassign the task."

    if "document" in q or "doc" in q or "missing" in q or "weight" in q or "mismatch" in q:
        doc_issues = check_shipment_documents(ship["id"])
        if not doc_issues:
            return f"All required documents for {ship['number']} look consistent ({len(docs)} uploaded).\n• Suggested action: No document upload needed."
        bullets = "\n".join(f"• [{d['severity'].upper()}] {d['document']}: {d['problem']}" for d in doc_issues)
        actions = "\n".join(f"• Suggested action: {d['suggested_fix']}" for d in doc_issues[:2])
        return f"Document check found {len(doc_issues)} issue(s) on {ship['number']}.\n{bullets}\n{actions}"

    if "cut-off" in q or "cutoff" in q or "when" in q:
        pending_cutoffs = [c for c in cutoffs.values() if c.get("pending") and c.get("hours_remaining") is not None]
        if not pending_cutoffs:
            return f"All tracked cut-offs (SI, VGM, Gate-In) for {ship['number']} are satisfied.\n• ETD: {ship['etd']}"
        pending_cutoffs.sort(key=lambda c: c["hours_remaining"])
        bullets = "\n".join(f"• {c['label']}: {c['cutoff_at']} ({c['hours_remaining']}h remaining)" for c in pending_cutoffs)
        return f"Next pending cut-off for {ship['number']} is {pending_cutoffs[0]['label']} ({pending_cutoffs[0]['hours_remaining']}h remaining).\n{bullets}\n• Suggested action: Complete {pending_cutoffs[0]['label']} before deadline."

    if not causes:
        return (
            f"{ship['number']} is on track (Risk {risk['status'].upper()} · {risk['score']}/100) at stage {ship['current_stage']}.\n"
            f"• Route: {ship['route']}, ETD: {ship['etd']}\n"
            "• Suggested action: Continue tracking upcoming vessel milestones."
        )

    bullets = "\n".join(f"• [{c['severity'].upper()}] {c['text']}" for c in causes[:4])
    actions = "\n".join(f"• {c['suggested_action']}" for c in causes[:3])
    return (
        f"{ship['number']} is at {risk['status'].upper()} risk (score {risk['score']}/100) at stage '{ship['current_stage']}'.\n"
        f"{bullets}\n"
        f"Suggested actions:\n{actions}"
    )


def _is_shipment_related(message: str) -> bool:
    text = (message or "").lower()
    return any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in _SHIPMENT_KEYWORDS)


async def _call_groq_short(system: str, user_payload: str, span_name: str, model: str | None = None) -> tuple[str, int, int, float]:
    chosen_model = model or os.getenv("GROQ_MODEL", MATCHER_MODEL)
    client = _get_groq_client()
    response = await asyncio.wait_for(
        asyncio.to_thread(
            client.chat.completions.create,
            model=chosen_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_payload},
            ],
            temperature=0.2,
            max_tokens=320,
        ),
        timeout=8.0,
    )
    text = (response.choices[0].message.content or "").strip()
    usage = response.usage
    in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
    out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
    cost = (in_tok * 0.05 + out_tok * 0.08) / 1_000_000
    return text, in_tok, out_tok, round(cost, 8)


async def answer_shipment_chat(shipment_id: str, message: str) -> dict[str, Any] | None:
    """Answer shipment questions using factual context + risk, with 8s Groq timeout and rule fallback."""
    context = get_shipment_context(shipment_id)
    if not context:
        return None
    risk = compute_risk(context)
    used_facts = _collect_used_facts(context, risk)

    if not _is_shipment_related(message):
        return {
            "answer": (
                f"I can only help with shipment {context['shipment']['number']} "
                "(delays, pending tasks, missing documents, cut-offs, milestones, and alerts)."
            ),
            "used_facts": [],
            "source": "rules",
        }

    cache_key = (context["shipment"]["id"], "chat", " ".join(message.strip().lower().split()))
    cached = _cache_get(cache_key)
    if cached:
        return cached

    compact_data = {
        "shipment": context["shipment"],
        "risk": {"status": risk["status"], "score": risk["score"], "causes": risk["causes"]},
        "cutoffs": context["cutoffs"],
        "tasks": context["tasks"],
        "documents": [
            {"type": d["type"], "version": d["version"], "access_level": d["access_level"]}
            for d in context["documents"]
        ],
        "milestones": [{"status": m["status"], "location": m["location"]} for m in context["milestones"]],
        "open_alerts": context["open_alerts"],
        "disruptions": context.get("disruptions", [])[:2],
        "detention_demurrage": context.get("detention_demurrage"),
    }

    started = time.perf_counter()
    with tracer.start_as_current_span("span.assistant_chat") as span:
        source = "rules"
        answer = ""
        in_tok = 0
        out_tok = 0
        cost = 0.0
        try:
            prompt = f"Shipment JSON: {json.dumps(compact_data, ensure_ascii=False)}\nQuestion: {message}"
            answer, in_tok, out_tok, cost = await _call_groq_short(CHAT_SYSTEM_PROMPT, prompt, "span.assistant_chat")
            if answer:
                source = "ai"
        except Exception as exc:
            span.set_attribute("llm.fallback", True)
            span.set_attribute("llm.fallback_reason", type(exc).__name__)
            logger.debug("Assistant chat fell back to rules (%s).", type(exc).__name__)

        if not answer:
            answer = _rule_based_chat_answer(message, context, risk)
            source = "rules"

        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("assistant.source", source)
        span.set_attribute("llm.tokens.input", in_tok)
        span.set_attribute("llm.tokens.output", out_tok)
        telemetry["latency"].record(latency, {"stage": "span.assistant_chat"})
        if in_tok + out_tok:
            telemetry["tokens"].add(in_tok + out_tok, {"stage": "span.assistant_chat"})
        telemetry["cost"].add(cost, {"stage": "span.assistant_chat"})

        result = {"answer": answer, "used_facts": used_facts, "source": source, "latency_ms": latency}
        _cache_set(cache_key, result)
        return result


async def compare_shipment_quotes(shipment_id: str) -> dict[str, Any] | None:
    """Compute cheapest, fastest, top-rated, best-value quote tags and 2-sentence recommendation."""
    context = get_shipment_context(shipment_id)
    if not context:
        return None
    risk = compute_risk(context)
    quotes = db.list_quotes(context["shipment"]["id"])
    if not quotes:
        return {
            "shipment_id": context["shipment"]["id"],
            "risk_status": risk["status"],
            "formula": "0.50*(min_price/price) + 0.30*(min_transit/transit_days) + 0.20*(rating/5.0)",
            "quotes": [],
            "recommendation": "No RFQ quotes have been submitted yet for this shipment.",
            "source": "rules",
        }

    active_pool = [q for q in quotes if q.get("validity_status") != "expired"] or quotes
    min_price = min(float(q["price"]) for q in active_pool)
    min_transit = min(int(q["transit_days"]) for q in active_pool)
    max_rating = max(float(q.get("provider_rating") or 0.0) for q in active_pool)

    scored: list[dict[str, Any]] = []
    for q in quotes:
        price = float(q["price"])
        transit = int(q["transit_days"])
        rating = float(q.get("provider_rating") or 4.5)
        bv_score = round((0.50 * (min_price / price) + 0.30 * (min_transit / transit) + 0.20 * (rating / 5.0)) * 100, 1)
        entry = dict(q)
        entry["best_value_score"] = bv_score if q.get("validity_status") != "expired" else 0.0
        scored.append(entry)

    selectable = [q for q in scored if q.get("validity_status") != "expired"] or scored
    cheapest = min(selectable, key=lambda x: float(x["price"]))
    fastest = min(selectable, key=lambda x: (int(x["transit_days"]), float(x["price"])))
    top_rated = max(selectable, key=lambda x: (float(x.get("provider_rating") or 0), -float(x["price"])))
    best_value = max(selectable, key=lambda x: x["best_value_score"])

    prefer_fast = risk["status"] in {"red", "amber"}
    recommended = fastest if prefer_fast else best_value

    for entry in scored:
        tags: list[str] = []
        if entry.get("validity_status") != "expired" or selectable is scored:
            if float(entry["price"]) == min_price:
                tags.append("Cheapest")
            if int(entry["transit_days"]) == min_transit:
                tags.append("Fastest")
            if float(entry.get("provider_rating") or 0.0) == max_rating:
                tags.append("Top rated")
            if entry["id"] == best_value["id"]:
                tags.append("Best value")
        entry["tags"] = tags
        entry["price_diff_vs_best_value"] = round(float(entry["price"]) - float(best_value["price"]), 2)
        entry["days_diff_vs_best_value"] = int(entry["transit_days"]) - int(best_value["transit_days"])

    price_gap = round(float(fastest["price"]) - float(cheapest["price"]), 0)
    day_gap = int(cheapest["transit_days"]) - int(fastest["transit_days"])
    if prefer_fast:
        rule_rec = (
            f"Shipment risk is {risk['status'].upper()} ({risk['score']}/100), so choose {fastest['provider_name']} "
            f"({fastest['currency']} {fastest['price']:,.0f}, {fastest['transit_days']}d) to protect your cut-off. "
            f"{cheapest['provider_name']} is {cheapest['currency']} {price_gap:,.0f} cheaper but {day_gap} day(s) slower."
        )
    else:
        rule_rec = (
            f"{best_value['provider_name']} offers the Best value ({best_value['best_value_score']}/100 at "
            f"{best_value['currency']} {best_value['price']:,.0f}, {best_value['transit_days']}d transit). "
            f"{cheapest['provider_name']} is cheapest at {cheapest['currency']} {cheapest['price']:,.0f} ({cheapest['transit_days']}d)."
        )

    cache_key = (
        context["shipment"]["id"],
        "quotes",
        risk["status"],
        ",".join(f"{q['id']}:{q['price']}:{q['transit_days']}:{q.get('version', 1)}:{q.get('validity_status', 'valid')}" for q in scored),
    )
    cached = _cache_get(cache_key)
    if cached:
        return cached

    started = time.perf_counter()
    with tracer.start_as_current_span("span.quote_compare") as span:
        source = "rules"
        rec_text = ""
        in_tok = 0
        out_tok = 0
        cost = 0.0
        compact_numbers = {
            "risk_status": risk["status"],
            "risk_score": risk["score"],
            "prefer_faster_because_risk": prefer_fast,
            "recommended_provider": recommended["provider_name"],
            "quotes": [
                {
                    "provider": q["provider_name"],
                    "currency": q["currency"],
                    "price": q["price"],
                    "transit_days": q["transit_days"],
                    "rating": q["provider_rating"],
                    "best_value_score": q["best_value_score"],
                    "tags": q["tags"],
                }
                for q in scored
            ],
        }
        try:
            sys_prompt = (
                "You are a concise export freight advisor. Given computed quote numbers and shipment risk status, "
                "write exactly TWO sentences recommending a quote. Never invent prices or transit days. "
                "If risk_status is red or amber, prefer the fastest quote and say why."
            )
            rec_text, in_tok, out_tok, cost = await _call_groq_short(
                sys_prompt, json.dumps(compact_numbers, ensure_ascii=False), "span.quote_compare"
            )
            if rec_text:
                source = "ai"
        except Exception as exc:
            span.set_attribute("llm.fallback", True)
            logger.debug("Quote recommendation fell back to rules (%s).", type(exc).__name__)

        if not rec_text:
            rec_text = rule_rec
            source = "rules"

        latency = round((time.perf_counter() - started) * 1000, 2)
        telemetry["latency"].record(latency, {"stage": "span.quote_compare"})
        if in_tok + out_tok:
            telemetry["tokens"].add(in_tok + out_tok, {"stage": "span.quote_compare"})
        telemetry["cost"].add(cost, {"stage": "span.quote_compare"})

        result = {
            "shipment_id": context["shipment"]["id"],
            "risk_status": risk["status"],
            "formula": "0.50*(min_price/price) + 0.30*(min_transit/transit_days) + 0.20*(rating/5.0)",
            "cheapest_id": cheapest["id"],
            "fastest_id": fastest["id"],
            "top_rated_id": top_rated["id"],
            "best_value_id": best_value["id"],
            "recommended_id": recommended["id"],
            "quotes": scored,
            "quote_history": db.list_quote_history(context["shipment"]["id"]),
            "recommendation": rec_text,
            "source": source,
            "latency_ms": latency,
        }
        _cache_set(cache_key, result)
        return result


async def summarize_disruption(
    shipment_ref: str,
    alert_type: str,
    delay_hours: int,
    message: str,
    original_etd: str,
    revised_etd: str,
) -> tuple[str, str]:
    """Optional 8s Groq summary of a shipment disruption with deterministic rule fallback."""
    label = alert_type.replace("_", " ").title()
    rule_summary = (
        f"{label} adds +{delay_hours}h delay to {shipment_ref} (ETD {original_etd} -> {revised_etd}). "
        "Review and confirm shifted cut-offs, execute the stakeholder checklist, or assign a backup stakeholder."
    )
    payload = {
        "shipment": shipment_ref,
        "alert_type": label,
        "delay_hours": delay_hours,
        "original_etd": original_etd,
        "revised_etd": revised_etd,
        "note": message,
    }
    try:
        sys_prompt = (
            "You summarize a logistics disruption for an MSME exporter in 2 short plain-English sentences. "
            "Use ONLY the provided JSON fields."
        )
        text, in_tok, out_tok, cost = await _call_groq_short(
            sys_prompt, json.dumps(payload, ensure_ascii=False), "span.disruption_playbook"
        )
        if text:
            if in_tok + out_tok:
                telemetry["tokens"].add(in_tok + out_tok, {"stage": "span.disruption_playbook"})
            telemetry["cost"].add(cost, {"stage": "span.disruption_playbook"})
            return text, "ai"
    except Exception as exc:
        logger.debug("Disruption summary fell back to rules (%s).", type(exc).__name__)
    return rule_summary, "rules"
