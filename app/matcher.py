"""Transparent rule-based + Groq Smart Partner Matching with fail-safe fallback."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any

from dotenv import load_dotenv
from openai import APIError, OpenAI, RateLimitError
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app.otel_setup import telemetry, tracer

load_dotenv()

logger = logging.getLogger("xportpro.matcher")
MODEL = os.getenv("GROQ_MODEL", "llama-3.1-8b-instant")
INPUT_COST_PER_M = float(os.getenv("GROQ_INPUT_COST_PER_M", "0.05"))
OUTPUT_COST_PER_M = float(os.getenv("GROQ_OUTPUT_COST_PER_M", "0.08"))
_client = None


class MatchingError(RuntimeError):
    """Raised internally when Groq cannot be reached; triggers rule-based fallback."""


def _get_client():
    global _client
    if _client is None:
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        if not api_key:
            raise MatchingError("GROQ_API_KEY not configured")
        try:
            _client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1", timeout=8.0)
        except Exception as exc:
            raise MatchingError("Groq client initialization failed") from exc
    return _client


def call_groq_with_retry(messages: list[dict[str, str]], model: str = MODEL, max_retries: int = 1):
    """Call Groq Chat Completions with one fast retry on transient errors."""
    client = _get_client()
    for attempt in range(max_retries + 1):
        try:
            return client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.2,
                max_tokens=500,
            )
        except (RateLimitError, APIError, Exception) as exc:
            if attempt >= max_retries:
                raise MatchingError(f"Groq unavailable ({type(exc).__name__})") from exc
            time.sleep(0.5)


def parse_llm_json(raw_text: str) -> dict[str, Any]:
    """Strip markdown code fences and safely parse JSON returned by Groq."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise MatchingError("Empty Groq response")
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    if not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise MatchingError("Malformed Groq JSON") from exc
    if not isinstance(data, dict):
        raise MatchingError("Non-object Groq JSON")
    return data


def score_candidate(
    provider: dict[str, Any],
    category: str,
    origin_port: str,
    destination_port: str,
    cargo_type: str,
) -> dict[str, Any]:
    """Compute a transparent 0-100 match score from 5 deterministic logistics criteria."""
    cat = (category or "").strip().lower()
    origin = (origin_port or "").strip().lower()
    dest = (destination_port or "").strip().lower()
    cargo = (cargo_type or "").strip().lower()

    lanes = [tl.lower() for tl in provider.get("trade_lanes", [])]
    lanes_blob = " ".join(lanes)
    exact_pair = any((origin in tl and dest in tl) for tl in lanes) if (origin and dest) else False
    lane_pts = 30 if exact_pair else ((15 if origin and origin in lanes_blob else 0) + (12 if dest and dest in lanes_blob else 0))

    cargos = " ".join(provider.get("cargo_types", [])).lower()
    if cargo and cargo in cargos:
        cargo_pts = 25
    elif "general" in cargos:
        cargo_pts = 15
    else:
        cargo_pts = 5

    cat_pts = 20 if (not cat or cat == "all" or provider.get("category", "").lower() == cat) else 5

    rating = float(provider.get("rating") or 4.0)
    rating_pts = min(15, max(0, round((rating / 5.0) * 15)))

    city = provider.get("city", "").lower()
    if origin and (origin in city or ("nhava sheva" in origin and "mumbai" in city)):
        prox_pts = 10
    else:
        prox_pts = 4

    total = min(100, lane_pts + cargo_pts + cat_pts + rating_pts + prox_pts)
    confidence = "High" if total >= 80 else ("Medium" if total >= 65 else "Standard")

    lane_note = f"{origin_port}→{destination_port}" if exact_pair else f"{provider.get('city')} hub"
    reason = (
        f"Score {total}/100: {lane_note}, {cargo_type} capable, "
        f"{rating:.1f}★ verified {provider.get('category', '').replace('_', ' ')}."
    )
    return {
        "provider": provider,
        "score": total,
        "confidence": confidence,
        "reason": reason,
        "score_breakdown": {
            "trade_lane": lane_pts,
            "cargo_type": cargo_pts,
            "service_category": cat_pts,
            "rating": rating_pts,
            "location_proximity": prox_pts,
        },
    }


def filter_candidates(
    providers: list[dict[str, Any]],
    category: str,
    origin_port: str,
    destination_port: str,
    cargo_type: str,
) -> list[dict[str, Any]]:
    """Filter and pre-score real/seeded providers before Groq reason generation."""
    cat = (category or "").strip().lower()
    pool = [p for p in providers if not cat or cat == "all" or p.get("category", "").lower() == cat]
    if not pool:
        pool = list(providers)

    scored = [score_candidate(p, category, origin_port, destination_port, cargo_type) for p in pool]
    scored.sort(key=lambda item: (item["score"], item["provider"].get("rating", 0)), reverse=True)
    return scored[:6]


async def match_providers_for_request(
    providers: list[dict[str, Any]],
    category: str,
    origin_port: str,
    destination_port: str,
    cargo_type: str,
    notes: str = "",
    chaos: bool = False,
) -> dict[str, Any]:
    """Rank top 3 verified providers with transparent scores and Groq one-line reasons (rule-based fallback)."""
    started = time.perf_counter()
    model = os.getenv("GROQ_MODEL", MODEL)
    scored_candidates = filter_candidates(providers, category, origin_port, destination_port, cargo_type)
    candidate_by_id = {item["provider"]["id"]: item for item in scored_candidates}

    span = tracer.start_span("span.smart_match")
    with trace.use_span(span, end_on_exit=True):
        if chaos:
            await asyncio.sleep(5)
            span.set_attribute("demo.delay_seconds", 5)

        input_tokens = 0
        output_tokens = 0
        cost = 0.0
        used_fallback = False
        ranked: list[dict[str, Any]] = []

        system_prompt = (
            "You are XportPRO's stakeholder matching assistant for Indian MSME exporters. "
            "Given pre-scored verified candidates, pick up to 3 provider_ids strictly from the supplied list "
            "and write a crisp ONE-LINE reason referencing their trade lane, cargo fit, rating, or proximity. "
            "NEVER invent a provider_id or quote. Return ONLY valid JSON:\n"
            '{"matches":[{"provider_id":"...","reason":"One concise line."}]}'
        )
        user_payload = {
            "requirement": {
                "category": category,
                "origin_port": origin_port,
                "destination_port": destination_port,
                "cargo_type": cargo_type,
                "notes": notes,
            },
            "candidates": [
                {
                    "provider_id": item["provider"]["id"],
                    "name": item["provider"]["name"],
                    "city": item["provider"]["city"],
                    "trade_lanes": item["provider"]["trade_lanes"],
                    "cargo_types": item["provider"]["cargo_types"],
                    "rating": item["provider"]["rating"],
                    "computed_score": item["score"],
                }
                for item in scored_candidates
            ],
        }

        try:
            response = await asyncio.to_thread(
                call_groq_with_retry,
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
                ],
                model,
                1,
            )
            content = (response.choices[0].message.content or "").strip()
            usage = response.usage
            input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            cost = (input_tokens * INPUT_COST_PER_M + output_tokens * OUTPUT_COST_PER_M) / 1_000_000

            parsed = parse_llm_json(content)
            seen_ids: set[str] = set()
            for entry in parsed.get("matches") or []:
                if not isinstance(entry, dict):
                    continue
                pid = str(entry.get("provider_id") or "").strip()
                if pid not in candidate_by_id or pid in seen_ids:
                    continue
                seen_ids.add(pid)
                base = candidate_by_id[pid]
                one_line_reason = " ".join(str(entry.get("reason") or base["reason"]).split())
                ranked.append(
                    {
                        "provider_id": pid,
                        "provider": base["provider"],
                        "rank": len(ranked) + 1,
                        "score": base["score"],
                        "score_breakdown": base["score_breakdown"],
                        "confidence": base["confidence"],
                        "reason": one_line_reason,
                    }
                )
                if len(ranked) >= 3:
                    break
        except Exception as exc:
            used_fallback = True
            span.set_attribute("llm.fallback", True)
            span.set_attribute("llm.fallback_reason", type(exc).__name__)
            logger.debug("Groq matching fell back to rule-based scoring (%s).", type(exc).__name__)

        if len(ranked) < min(3, len(scored_candidates)):
            if not ranked:
                used_fallback = True
            existing_ids = {item["provider_id"] for item in ranked}
            for base in scored_candidates:
                if base["provider"]["id"] in existing_ids:
                    continue
                ranked.append(
                    {
                        "provider_id": base["provider"]["id"],
                        "provider": base["provider"],
                        "rank": len(ranked) + 1,
                        "score": base["score"],
                        "score_breakdown": base["score_breakdown"],
                        "confidence": base["confidence"],
                        "reason": base["reason"],
                    }
                )
                if len(ranked) >= 3:
                    break

        ranked.sort(key=lambda item: item["score"], reverse=True)
        for idx, item in enumerate(ranked, start=1):
            item["rank"] = idx

        effective_model = "rule-based-fallback" if used_fallback else model
        latency = round((time.perf_counter() - started) * 1000, 2)
        span.set_attribute("llm.model", effective_model)
        span.set_attribute("match.candidates_count", len(scored_candidates))
        span.set_attribute("match.returned_count", len(ranked))
        span.set_attribute("llm.tokens.input", input_tokens)
        span.set_attribute("llm.tokens.output", output_tokens)
        span.set_attribute("llm.cost.estimated_usd", cost)

        telemetry["latency"].record(latency, {"stage": "span.smart_match"})
        if input_tokens + output_tokens:
            telemetry["tokens"].add(input_tokens + output_tokens, {"stage": "span.smart_match"})
        telemetry["cost"].add(cost, {"stage": "span.smart_match"})

        return {
            "matches": ranked,
            "model": effective_model,
            "fallback": used_fallback,
            "latency_ms": latency,
            "tokens": {"input": input_tokens, "output": output_tokens},
            "cost_usd": round(cost, 8),
        }
