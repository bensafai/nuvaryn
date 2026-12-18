"""Optional, vendor-neutral telemetry: OTLP over HTTP, off by default.

opentelemetry-api comes with pydantic-ai. The SDK and the OTLP exporter are the `telemetry` extra,
imported only when `telemetry.enabled` is true (preflight exits 4 when they are missing).
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Generator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from nuvaryn.routing.ports import TelemetryExporter
from nuvaryn.settings.models import Settings

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider

type Attributes = Mapping[str, str | int | float]

# An attribute whose name has one of these words is dropped, whatever its value.
_SECRET_WORDS = frozenset({"secret", "token", "key", "apikey", "password", "authorization"})
_TRACE_ID = re.compile(r"[0-9a-f]{32}")


def _safe(attributes: Attributes) -> dict[str, str | int | float]:
    return {
        name: value
        for name, value in attributes.items()
        if not _SECRET_WORDS.intersection(re.split(r"[._\-]", name.lower()))
    }


class NoopExporter:
    def span(self, name: str, attributes: Attributes) -> AbstractContextManager[None]:
        return nullcontext()


class OtelExporter:
    """Spans on an SDK `TracerProvider`. A 32-hex `nuvaryn.trace_id` becomes the OTel trace ID."""

    def __init__(self, provider: TracerProvider) -> None:
        self._tracer = provider.get_tracer("nuvaryn")

    @contextmanager
    def _span(self, name: str, attributes: Attributes) -> Generator[None]:
        context = None
        trace_id = str(attributes.get("nuvaryn.trace_id", ""))
        if _TRACE_ID.fullmatch(trace_id):
            parent = SpanContext(
                int(trace_id, 16), secrets.randbits(64) or 1, True, TraceFlags(TraceFlags.SAMPLED)
            )
            context = trace.set_span_in_context(NonRecordingSpan(parent))
        with self._tracer.start_as_current_span(
            name, context=context, attributes=_safe(attributes)
        ):
            yield

    def span(self, name: str, attributes: Attributes) -> AbstractContextManager[None]:
        return self._span(name, attributes)


def exporter_from_settings(settings: Settings) -> TelemetryExporter:
    if not settings.telemetry.enabled:
        return NoopExporter()
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter,
    )
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    # The provider flushes its batch at interpreter exit (shutdown_on_exit defaults to True).
    provider = TracerProvider(resource=Resource.create({"service.name": "nuvaryn"}))
    exporter = OTLPSpanExporter(endpoint=settings.telemetry.otlp_endpoint)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    return OtelExporter(provider)
