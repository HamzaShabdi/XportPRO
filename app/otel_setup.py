"""OpenTelemetry SDK setup with non-blocking, fail-safe Grafana Cloud OTLP/HTTP export."""

import base64
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

logger = logging.getLogger("xportpro.otel")
_OTEL_WARNED = {"traces": False, "metrics": False}

# Silence noisy exporter/urllib3 retry logs when OTLP endpoint is offline during demos/tests.
for _noisy in (
    "opentelemetry.exporter.otlp.proto.http.trace_exporter",
    "opentelemetry.exporter.otlp.proto.http.metric_exporter",
    "opentelemetry.sdk.trace.export",
    "opentelemetry.sdk.metrics._internal.export",
    "urllib3.connectionpool",
):
    logging.getLogger(_noisy).setLevel(logging.CRITICAL)


def _is_configured(value: str) -> bool:
    normalized = value.strip().lower()
    return bool(normalized) and not any(
        marker in normalized for marker in ("your-", "replace-", "<", "placeholder")
    )


class _SafeSpanExporter(SpanExporter):
    """Wrap OTLPSpanExporter so export errors log once at debug and never block."""

    def __init__(self, inner: SpanExporter):
        self._inner = inner

    def export(self, spans):
        try:
            return self._inner.export(spans)
        except Exception as exc:
            if not _OTEL_WARNED["traces"]:
                _OTEL_WARNED["traces"] = True
                logger.debug("OTLP trace export unavailable (%s); continuing locally.", type(exc).__name__)
            return SpanExportResult.SUCCESS

    def shutdown(self):
        try:
            self._inner.shutdown()
        except Exception:
            pass

    def force_flush(self, timeout_millis: int = 3000):
        try:
            return self._inner.force_flush(timeout_millis)
        except Exception:
            return True


class _SafeMetricExporter(MetricExporter):
    """Wrap OTLPMetricExporter so export errors log once at debug and never block."""

    def __init__(self, inner: MetricExporter):
        super().__init__(
            preferred_temporality=getattr(inner, "_preferred_temporality", None),
            preferred_aggregation=getattr(inner, "_preferred_aggregation", None),
        )
        self._inner = inner

    def export(self, metrics_data, timeout_millis: float = 2000, **kwargs):
        try:
            return self._inner.export(metrics_data, timeout_millis=timeout_millis, **kwargs)
        except Exception as exc:
            if not _OTEL_WARNED["metrics"]:
                _OTEL_WARNED["metrics"] = True
                logger.debug("OTLP metric export unavailable (%s); continuing locally.", type(exc).__name__)
            return MetricExportResult.SUCCESS

    def shutdown(self, timeout_millis: float = 2000, **kwargs):
        try:
            self._inner.shutdown(timeout_millis=timeout_millis, **kwargs)
        except Exception:
            pass

    def force_flush(self, timeout_millis: float = 2000):
        try:
            return self._inner.force_flush(timeout_millis)
        except Exception:
            return True


GRAFANA_INSTANCE_ID = os.getenv("GRAFANA_INSTANCE_ID", "").strip()
GRAFANA_API_TOKEN = os.getenv("GRAFANA_API_TOKEN", "").strip()
OTLP_ENDPOINT = (
    os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    or os.getenv("GRAFANA_OTLP_ENDPOINT", "").strip()
    or "https://otlp-gateway-prod-ap-south-1.grafana.net/otlp"
).rstrip("/")
_grafana_auth_configured = _is_configured(GRAFANA_INSTANCE_ID) and _is_configured(GRAFANA_API_TOKEN)
_custom_headers = os.getenv("OTEL_EXPORTER_OTLP_HEADERS", "").strip()
_headers: dict[str, str] = {}
if _grafana_auth_configured:
    encoded = base64.b64encode(f"{GRAFANA_INSTANCE_ID}:{GRAFANA_API_TOKEN}".encode("utf-8")).decode("ascii")
    _headers["Authorization"] = f"Basic {encoded}"
elif _custom_headers:
    _headers.update({
        key: value for item in _custom_headers.split(",") if "=" in item
        for key, value in [item.split("=", 1)]
    })

_export_enabled = _grafana_auth_configured or bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip())
TELEMETRY_EXPORT_CONFIGURED = _export_enabled


def _signal_endpoint(signal: str) -> str:
    suffix = f"/v1/{signal}"
    return OTLP_ENDPOINT if OTLP_ENDPOINT.endswith(suffix) else OTLP_ENDPOINT + suffix


resource = Resource.create({
    "service.name": os.getenv("OTEL_SERVICE_NAME", "xportpro-ps01"),
    "service.version": "3.0.0",
})
tracer_provider = TracerProvider(resource=resource)
metric_readers = []

if _export_enabled:
    try:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        tracer_provider.add_span_processor(
            BatchSpanProcessor(
                _SafeSpanExporter(
                    OTLPSpanExporter(endpoint=_signal_endpoint("traces"), headers=_headers or None, timeout=2.0)
                ),
                export_timeout_millis=2000,
            )
        )
        metric_readers.append(
            PeriodicExportingMetricReader(
                _SafeMetricExporter(
                    OTLPMetricExporter(endpoint=_signal_endpoint("metrics"), headers=_headers or None, timeout=2.0)
                ),
                export_interval_millis=15_000,
                export_timeout_millis=2000,
            )
        )
    except Exception as exc:
        logger.debug("OTLP exporter setup skipped (%s).", type(exc).__name__)

trace.set_tracer_provider(tracer_provider)
meter_provider = MeterProvider(resource=resource, metric_readers=metric_readers)
metrics.set_meter_provider(meter_provider)
tracer = trace.get_tracer("xportpro.logistics")
meter = metrics.get_meter("xportpro.logistics")

telemetry = {
    "latency": meter.create_histogram(
        "logithon.ai.latency.ms", unit="ms", description="XportPRO stage latency in milliseconds"
    ),
    "tokens": meter.create_counter(
        "logithon.ai.tokens.total", unit="tokens", description="XportPRO AI input and output tokens"
    ),
    "cost": meter.create_counter(
        "logithon.ai.cost.usd", unit="USD", description="Estimated XportPRO LLM cost"
    ),
    "errors": meter.create_counter("logithon.ai.errors.total", unit="count"),
}


def instrument_fastapi(app) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, tracer_provider=tracer_provider)
