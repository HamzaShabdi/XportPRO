"""Configurable rules loader for destinations, cut-off thresholds, and milestones."""
from __future__ import annotations

import json
import logging
from copy import deepcopy
from pathlib import Path
from typing import Any

logger = logging.getLogger("xportpro.rules")
DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "rules.json"

DEFAULT_RULES: dict[str, Any] = {
    "required_documents": {
        "default": ["invoice", "packing_list", "shipping_instructions", "shipping_bill"],
    },
    "cutoff_thresholds_hours": {
        "amber": 24.0,
        "red": 6.0,
    },
    "milestones": [
        "Pickup",
        "Gate-In",
        "VGM Done",
        "Shipping Bill Filed",
        "LEO Granted",
        "Loaded",
        "Sailed",
        "Arrived",
    ],
    "reverse_timeline_steps": [
        {"key": "documents_ready", "label": "Documents Ready (Invoice / PL)", "hours_before_etd": 42, "owner_role": "exporter", "provider_category": "freight_forwarder"},
        {"key": "factory_pickup", "label": "Factory Pickup & Stuffing", "hours_before_etd": 40, "owner_role": "partner", "provider_category": "transporter"},
        {"key": "si_cutoff", "label": "SI Cut-off Submitted", "hours_before_etd": 28, "owner_role": "exporter", "provider_category": "freight_forwarder"},
        {"key": "gate_in", "label": "Port Gate-In", "hours_before_etd": 24, "owner_role": "partner", "provider_category": "transporter"},
        {"key": "vgm", "label": "VGM Submission", "hours_before_etd": 20, "owner_role": "partner", "provider_category": "warehouse"},
        {"key": "shipping_bill", "label": "Shipping Bill Filing", "hours_before_etd": 14, "owner_role": "partner", "provider_category": "customs_broker"},
        {"key": "leo", "label": "Customs LEO Granted", "hours_before_etd": 8, "owner_role": "partner", "provider_category": "customs_broker"},
    ],
    "detention_demurrage_defaults": {
        "origin_free_days": 5,
        "destination_free_days": 7,
        "amber_threshold_days": 2,
        "currency": "USD",
    },
    "disruption_playbooks": {
        "vessel_delay": {
            "label": "Vessel Delay",
            "backup_category": "freight_forwarder",
            "actions": [
                {"id": "vd-1", "step": "Confirm revised vessel ETA/ETD & new berth window with shipping line", "owner_role": "partner", "provider_category": "shipping_line"},
                {"id": "vd-2", "step": "Check rollover / port storage extension with freight forwarder", "owner_role": "partner", "provider_category": "freight_forwarder"},
                {"id": "vd-3", "step": "Notify buyer with revised ETD/ETA advisory", "owner_role": "exporter", "provider_category": "freight_forwarder"},
            ],
        },
        "port_congestion": {
            "label": "Port Congestion",
            "backup_category": "transporter",
            "actions": [
                {"id": "pc-1", "step": "Verify terminal gate queue & pre-gate slot availability", "owner_role": "partner", "provider_category": "transporter"},
                {"id": "pc-2", "step": "Evaluate alternate CFS staging or feeder sailing option", "owner_role": "partner", "provider_category": "warehouse"},
                {"id": "pc-3", "step": "Confirm extended cut-off window with liner desk", "owner_role": "exporter", "provider_category": "shipping_line"},
            ],
        },
        "customs_hold": {
            "label": "Customs Hold",
            "backup_category": "customs_broker",
            "actions": [
                {"id": "ch-1", "step": "Ask CHA for ICEGATE RMS / customs query details", "owner_role": "partner", "provider_category": "customs_broker"},
                {"id": "ch-2", "step": "Upload missing or corrected supporting document to Document Vault", "owner_role": "exporter", "provider_category": "customs_broker"},
                {"id": "ch-3", "step": "Confirm customs re-inspection & LEO release date", "owner_role": "partner", "provider_category": "customs_broker"},
            ],
        },
        "route_disruption": {
            "label": "Route Disruption",
            "backup_category": "freight_forwarder",
            "actions": [
                {"id": "rd-1", "step": "Check transit diversion impact & transshipment port status", "owner_role": "partner", "provider_category": "shipping_line"},
                {"id": "rd-2", "step": "Request alternate routing quote from backup forwarders", "owner_role": "exporter", "provider_category": "freight_forwarder"},
                {"id": "rd-3", "step": "Inform buyer & marine insurer of route adjustment", "owner_role": "exporter", "provider_category": "freight_forwarder"},
            ],
        },
        "container_shortage": {
            "label": "Container Shortage",
            "backup_category": "transporter",
            "actions": [
                {"id": "cs-1", "step": "Confirm empty container inventory & alternate depot pickup", "owner_role": "partner", "provider_category": "transporter"},
                {"id": "cs-2", "step": "Check CFS stuffing option if empty pickup is delayed", "owner_role": "partner", "provider_category": "warehouse"},
                {"id": "cs-3", "step": "Reconfirm booking release order with shipping line", "owner_role": "exporter", "provider_category": "shipping_line"},
            ],
        },
    },
}


def load_rules(path: Path | None = None) -> dict[str, Any]:
    """Load rules.json at startup; fall back to defaults with a warning if missing or invalid."""
    target = path or DEFAULT_RULES_PATH
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("rules.json root must be a JSON object")

        req_docs = raw.get("required_documents")
        thresholds = raw.get("cutoff_thresholds_hours")
        milestones = raw.get("milestones")

        if not isinstance(req_docs, dict) or not isinstance(req_docs.get("default"), list):
            raise ValueError("required_documents.default must be a list")
        if not isinstance(thresholds, dict):
            raise ValueError("cutoff_thresholds_hours must be an object")
        amber_h = float(thresholds.get("amber"))
        red_h = float(thresholds.get("red"))
        if amber_h <= 0 or red_h <= 0 or red_h > amber_h:
            raise ValueError("Invalid cutoff_thresholds_hours values")
        if not isinstance(milestones, list) or not milestones or not all(isinstance(m, str) and m.strip() for m in milestones):
            raise ValueError("milestones must be a non-empty list of strings")

        return {
            "required_documents": {str(k): [str(d) for d in v] for k, v in req_docs.items() if isinstance(v, list)},
            "cutoff_thresholds_hours": {"amber": amber_h, "red": red_h},
            "milestones": [m.strip() for m in milestones],
            "reverse_timeline_steps": raw.get("reverse_timeline_steps") or deepcopy(DEFAULT_RULES["reverse_timeline_steps"]),
            "detention_demurrage_defaults": raw.get("detention_demurrage_defaults") or deepcopy(DEFAULT_RULES["detention_demurrage_defaults"]),
            "disruption_playbooks": raw.get("disruption_playbooks") or deepcopy(DEFAULT_RULES["disruption_playbooks"]),
            "using_fallback": False,
            "source": "rules.json",
        }
    except Exception as exc:
        logger.warning("Could not load rules from %s (%s); using built-in defaults.", target, exc)
        fallback = deepcopy(DEFAULT_RULES)
        fallback["using_fallback"] = True
        fallback["source"] = "defaults"
        return fallback


ACTIVE_RULES: dict[str, Any] = load_rules()


def reload_rules(path: Path | None = None) -> dict[str, Any]:
    global ACTIVE_RULES
    ACTIVE_RULES = load_rules(path)
    return get_active_rules()


def get_active_rules() -> dict[str, Any]:
    return deepcopy(ACTIVE_RULES)


def get_required_docs_for_destination(destination: str | None) -> list[str]:
    req_map = ACTIVE_RULES.get("required_documents", {})
    if destination:
        dest_l = destination.strip().lower()
        for key, docs in req_map.items():
            if key.lower() == dest_l or (key != "default" and key.lower() in dest_l):
                return list(docs)
    return list(req_map.get("default", DEFAULT_RULES["required_documents"]["default"]))


def get_cutoff_thresholds() -> tuple[float, float]:
    th = ACTIVE_RULES.get("cutoff_thresholds_hours", {})
    return float(th.get("amber", 24.0)), float(th.get("red", 6.0))


def get_milestones() -> list[str]:
    return list(ACTIVE_RULES.get("milestones", DEFAULT_RULES["milestones"]))


def get_reverse_timeline_steps() -> list[dict[str, Any]]:
    steps = ACTIVE_RULES.get("reverse_timeline_steps") or DEFAULT_RULES["reverse_timeline_steps"]
    return deepcopy(steps)


def get_detention_demurrage_defaults() -> dict[str, Any]:
    defaults = ACTIVE_RULES.get("detention_demurrage_defaults") or DEFAULT_RULES["detention_demurrage_defaults"]
    return deepcopy(defaults)


def get_disruption_playbook_template(alert_type: str) -> dict[str, Any]:
    templates = ACTIVE_RULES.get("disruption_playbooks") or DEFAULT_RULES["disruption_playbooks"]
    key = (alert_type or "vessel_delay").strip().lower()
    if key in templates:
        return deepcopy(templates[key])
    return deepcopy(templates.get("vessel_delay", DEFAULT_RULES["disruption_playbooks"]["vessel_delay"]))
