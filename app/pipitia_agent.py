"""Pipitia's three-stage order analysis and driver assignment pipeline."""

import asyncio
import json
import os
import time
from typing import Any

from dotenv import load_dotenv
from openai import AsyncOpenAI

from app.db import get_available_drivers
from app.otel_setup import telemetry, tracer

load_dotenv()

MODEL = "gpt-4o-mini"
# Approximate USD per million tokens; these are estimates for telemetry, not billing.
INPUT_USD_PER_MILLION_TOKENS = float(os.getenv("OPENAI_INPUT_USD_PER_MILLION", "0.15"))
OUTPUT_USD_PER_MILLION_TOKENS = float(os.getenv("OPENAI_OUTPUT_USD_PER_MILLION", "0.60"))
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
if any(marker in OPENAI_API_KEY.lower() for marker in ("your-", "replace-", "placeholder", "<")):
    OPENAI_API_KEY = ""
_client = AsyncOpenAI(api_key=OPENAI_API_KEY, timeout=30.0) if OPENAI_API_KEY else None


class PipitiaError(RuntimeError):
    """Raised when Pipitia cannot complete an LLM stage."""


def _token_count(text: str) -> int:
    try:
        import tiktoken

        return len(tiktoken.encoding_for_model(MODEL).encode(text))
    except Exception:
        return max(1, len(text.split()))


async def _ask(system: str, user: str, *, json_mode: bool = True) -> tuple[str, int, int]:
    if _client is None:
        raise PipitiaError("OPENAI_API_KEY is not configured")
    try:
        result = await _client.chat.completions.create(
            model=MODEL,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.2,
            max_tokens=500,
            response_format={"type": "json_object"} if json_mode else None,
        )
    except Exception as exc:
        raise PipitiaError(f"OpenAI request failed ({exc.__class__.__name__})") from exc
    text = result.choices[0].message.content or ""
    if result.usage:
        input_tokens, output_tokens = result.usage.prompt_tokens, result.usage.completion_tokens
    else:
        input_tokens, output_tokens = _token_count(system + "\n" + user), _token_count(text)
    return text, input_tokens, output_tokens


def _record_metrics(step: str, input_tokens: int, output_tokens: int, latency_ms: float, span) -> float:
    cost = (
        input_tokens * INPUT_USD_PER_MILLION_TOKENS
        + output_tokens * OUTPUT_USD_PER_MILLION_TOKENS
    ) / 1_000_000
    attrs = {"step": step, "model": MODEL}
    span.set_attribute("llm.model", MODEL)
    span.set_attribute("llm.input_tokens", input_tokens)
    span.set_attribute("llm.output_tokens", output_tokens)
    span.set_attribute("llm.cost_usd", cost)
    telemetry["latency"].record(latency_ms, attrs)
    telemetry["tokens"].add(input_tokens + output_tokens, attrs)
    telemetry["cost"].add(cost, attrs)
    return cost


def _json_object(raw: str, step_name: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PipitiaError(f"{step_name} returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise PipitiaError(f"{step_name} returned an invalid result")
    return value


async def analyze_order(prompt: str) -> dict[str, Any]:
    """Step one: extract shipment item and destination from the request."""
    started = time.perf_counter()
    with tracer.start_as_current_span("span.analyze_order") as span:
        system = (
            "You are Pipitia, a logistics order analyst. Extract the shipped item and destination. "
            "Return JSON only with item, destination, origin (nullable), and notes. "
            "Do not invent an origin or address; use null when missing."
        )
        raw, in_tokens, out_tokens = await _ask(system, prompt)
        result = _json_object(raw, "analyze_order")
        if not isinstance(result.get("item"), str) or not isinstance(result.get("destination"), str):
            raise PipitiaError("analyze_order must return item and destination strings")
        latency = (time.perf_counter() - started) * 1000
        cost = _record_metrics("analyze_order", in_tokens, out_tokens, latency, span)
    return {"data": result, "input_tokens": in_tokens, "output_tokens": out_tokens,
            "latency_ms": latency, "cost_usd": cost}


async def optimize_route(order: dict[str, Any], *, chaos: bool = False) -> dict[str, Any]:
    """Step two: ask Pipitia for an estimated route and delivery window."""
    started = time.perf_counter()
    with tracer.start_as_current_span("span.optimize_route") as span:
        if chaos:
            await asyncio.sleep(5)
        system = (
            "You are Pipitia, a logistics route planner. Suggest a plausible route summary and "
            "estimated delivery window from the provided order data. Do not claim live traffic, "
            "distance, maps, or route optimization APIs were consulted. Clearly label estimates. "
            "Return JSON with route_summary, estimated_delivery, assumptions."
        )
        raw, in_tokens, out_tokens = await _ask(system, json.dumps(order, ensure_ascii=False))
        result = _json_object(raw, "optimize_route")
        for field in ("route_summary", "estimated_delivery", "assumptions"):
            if not isinstance(result.get(field), str):
                raise PipitiaError(f"optimize_route must return {field}")
        latency = (time.perf_counter() - started) * 1000
        cost = _record_metrics("optimize_route", in_tokens, out_tokens, latency, span)
    return {"data": result, "input_tokens": in_tokens, "output_tokens": out_tokens,
            "latency_ms": latency, "cost_usd": cost}


async def assign_driver(order: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
    """Step three: select an available driver from Supabase's drivers table."""
    started = time.perf_counter()
    with tracer.start_as_current_span("span.assign_driver") as span:
        drivers = await asyncio.to_thread(get_available_drivers)
        system = (
            "You are Pipitia, a dispatch coordinator. Assign only a driver present in the supplied "
            "available-drivers list. Never invent a driver. If the list is empty or no match exists, "
            "return driver_id null and explain why. Return JSON with driver_id, driver_name, rationale."
        )
        context = {"order": order, "route": route, "available_drivers": drivers}
        raw, in_tokens, out_tokens = await _ask(system, json.dumps(context, ensure_ascii=False))
        result = _json_object(raw, "assign_driver")
        driver_id = result.get("driver_id")
        available_ids = {str(d.get("driver_id", d.get("id"))) for d in drivers}
        if driver_id is not None and str(driver_id) not in available_ids:
            result["driver_id"] = None
            result["driver_name"] = None
            result["rationale"] = "Pipitia's selection was not in the available roster; left unassigned."
        result.setdefault("driver_name", None)
        result.setdefault("rationale", "No driver selected")
        latency = (time.perf_counter() - started) * 1000
        cost = _record_metrics("assign_driver", in_tokens, out_tokens, latency, span)
    return {"data": result, "input_tokens": in_tokens, "output_tokens": out_tokens,
            "latency_ms": latency, "cost_usd": cost}


async def dispatch_order(prompt: str, *, chaos: bool = False) -> dict[str, Any]:
    """Run analyze, route optimization, and driver assignment sequentially."""
    analyzed = await analyze_order(prompt)
    optimized = await optimize_route(analyzed["data"], chaos=chaos)
    assigned = await assign_driver(analyzed["data"], optimized["data"])
    stages = [analyzed, optimized, assigned]
    return {
        "order": analyzed["data"],
        "route": optimized["data"],
        "assignment": assigned["data"],
        "stage_timings_ms": {
            "analyze_order": round(analyzed["latency_ms"], 2),
            "optimize_route": round(optimized["latency_ms"], 2),
            "assign_driver": round(assigned["latency_ms"], 2),
        },
        "tokens": {
            "input": sum(stage["input_tokens"] for stage in stages),
            "output": sum(stage["output_tokens"] for stage in stages),
        },
        "ai_cost_usd": sum(stage["cost_usd"] for stage in stages),
    }
