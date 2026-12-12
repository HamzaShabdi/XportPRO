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
