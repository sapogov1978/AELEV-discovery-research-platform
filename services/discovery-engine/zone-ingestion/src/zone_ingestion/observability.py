"""Service-owned structured logging and OTLP/HTTP tracing."""

from __future__ import annotations

import json
import logging
import socket
import stat
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import extract
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind
from starlette.requests import Request
from starlette.responses import Response

_SAFE_FIELDS = (
    "operation",
    "outcome",
    "reason_code",
    "event_id",
    "event_count",
    "topic",
    "partition",
    "offset",
    "attempt",
    "retry_count",
    "duration_ms",
    "role",
    "kind",
    "zone_name",
    "revision_id",
    "state",
    "published",
    "zone_count",
    "delegation_count",
    "canonical_artifacts",
)


class JsonFormatter(logging.Formatter):
    """Emit bounded JSON without credentials, URLs, or zone-file payloads."""

    def format(self, record: logging.LogRecord) -> str:
        document: dict[str, object] = {
            "recorded_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in _SAFE_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                document[field] = value
        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            document["trace_id"] = format(context.trace_id, "032x")
            document["span_id"] = format(context.span_id, "016x")
        if record.exc_info is not None and record.exc_info[0] is not None:
            document["exception_type"] = record.exc_info[0].__name__
        return json.dumps(document, ensure_ascii=False, separators=(",", ":"))


class ApplicationLogFilter(logging.Filter):
    """Export only controlled Zone Ingestion records to telemetry."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name == "__main__" or record.name.startswith("zone_ingestion")


def configure_logging(level: str) -> None:
    """Install the single deterministic console representation."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _credential(path: str) -> str | None:
    normalized = path.strip()
    return normalized or None


def configure_telemetry(
    role: str,
    endpoint: str,
    *,
    ca_file: str = "",
    client_cert_file: str = "",
    client_key_file: str = "",
) -> TracerProvider | None:
    """Send controlled logs and spans to the co-located durable sender."""
    normalized_endpoint = endpoint.strip().rstrip("/")
    if not normalized_endpoint:
        return None
    resource = Resource.create(
        {
            "service.name": "zone-ingestion",
            "service.namespace": "aelev",
            "service.version": "0.1.0",
            "service.instance.id": socket.gethostname(),
            "aelev.service.role": role,
        }
    )
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(
                endpoint=f"{normalized_endpoint}/v1/traces",
                certificate_file=_credential(ca_file),
                client_certificate_file=_credential(client_cert_file),
                client_key_file=_credential(client_key_file),
            )
        )
    )
    trace.set_tracer_provider(tracer_provider)
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(
            OTLPLogExporter(
                endpoint=f"{normalized_endpoint}/v1/logs",
                certificate_file=_credential(ca_file),
                client_certificate_file=_credential(client_cert_file),
                client_key_file=_credential(client_key_file),
            )
        )
    )
    set_logger_provider(logger_provider)
    telemetry_handler = LoggingHandler(
        level=logging.NOTSET, logger_provider=logger_provider
    )
    telemetry_handler.addFilter(ApplicationLogFilter())
    logging.getLogger().addHandler(telemetry_handler)
    return tracer_provider


@contextmanager
def measured_stage(stage: str, **attributes: str | int) -> Generator[None]:
    """Trace and log a bounded stage without recording payloads."""
    started = time.perf_counter()
    outcome = "SUCCEEDED"
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span(
        f"zone-ingestion.{stage}",
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        for key, value in attributes.items():
            span.set_attribute(f"aelev.{key}", value)
        try:
            yield
        except Exception as error:
            outcome = "FAILED"
            span.set_attribute("error.type", type(error).__name__)
            raise
        finally:
            duration = round((time.perf_counter() - started) * 1000, 3)
            span.set_attribute("aelev.duration_ms", duration)
            span.set_attribute("aelev.outcome", outcome)
            logging.getLogger(__name__).info(
                "zone_ingestion_stage_completed",
                extra={
                    "operation": stage,
                    "outcome": outcome,
                    "duration_ms": duration,
                    **attributes,
                },
            )


def instrument_api(api: FastAPI, provider: TracerProvider | None) -> None:
    """Trace bounded HTTP metadata without URL, query, token, or client address."""
    if provider is None:
        return
    tracer = provider.get_tracer(__name__)

    @api.middleware("http")
    async def traced_request(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        parent: Context = extract(request.headers)
        method = request.method.upper()
        started = time.perf_counter()
        with tracer.start_as_current_span(
            f"HTTP {method}",
            context=parent,
            kind=SpanKind.SERVER,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            span.set_attribute("http.request.method", method)
            try:
                response = await call_next(request)
            except Exception as error:
                span.set_attribute("http.response.status_code", 500)
                span.set_attribute("error.type", type(error).__name__)
                raise
            route = request.scope.get("route")
            route_path = getattr(route, "path", None)
            if isinstance(route_path, str):
                span.set_attribute("http.route", route_path)
            span.set_attribute("http.response.status_code", response.status_code)
            span.set_attribute(
                "aelev.duration_ms",
                round((time.perf_counter() - started) * 1000, 3),
            )
            return response


def validate_telemetry_credentials(
    endpoint: str, ca_file: str, client_cert_file: str, client_key_file: str
) -> None:
    """Fail closed when an HTTPS sender lacks one part of its mTLS identity."""
    if not endpoint.strip():
        return
    if not endpoint.startswith("https://"):
        raise RuntimeError("ZIS_TELEMETRY_HTTPS_REQUIRED")
    for value in (ca_file, client_cert_file, client_key_file):
        path = Path(value)
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("ZIS_TELEMETRY_CREDENTIAL_MISSING")
    if stat.S_IMODE(Path(client_key_file).stat().st_mode) & 0o007:
        raise RuntimeError("ZIS_TELEMETRY_PRIVATE_KEY_EXPOSED")
