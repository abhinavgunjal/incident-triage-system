"""OpenTelemetry GenAI span instrumentation without requiring an external collector."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import Span, Status, StatusCode, Tracer
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

logger = logging.getLogger(__name__)

_PROPAGATOR = TraceContextTextMapPropagator()
_RESOURCE = Resource.create(
    {
        "service.name": "incident-triage-system",
        "service.version": "0.1.0",
    }
)

# Isolated SDK TracerProvider avoids global override lock issues in tests while capturing
# full parent->child GenAI spans cleanly when an exporter is attached.
_PROVIDER: TracerProvider | None = None
_ACTIVE_TEST_PROCESSOR: SimpleSpanProcessor | None = None


def configure_tracing(exporter: SpanExporter | None = None) -> TracerProvider:
    """Return configured SDK TracerProvider (optionally attaching an in-memory exporter)."""
    global _PROVIDER, _ACTIVE_TEST_PROCESSOR

    if exporter is not None:
        # Fresh provider ensures deterministic isolated spans per unit test.
        _PROVIDER = TracerProvider(resource=_RESOURCE)
        _ACTIVE_TEST_PROCESSOR = SimpleSpanProcessor(exporter)
        _PROVIDER.add_span_processor(_ACTIVE_TEST_PROCESSOR)
        return _PROVIDER

    if _PROVIDER is None:
        _PROVIDER = TracerProvider(resource=_RESOURCE)
        otlp_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        if otlp_endpoint:
            logger.info(
                "OTEL_EXPORTER_OTLP_ENDPOINT configured; SDK tracer active "
                "(no network exporter bundled to keep free-tier deploys lightweight)."
            )
    return _PROVIDER


def get_tracer() -> Tracer:
    """Return OpenTelemetry tracer bound to the active SDK TracerProvider."""
    provider = configure_tracing()
    return provider.get_tracer("incident_triage.agent", "0.1.0")


def get_current_trace_id_hex() -> str | None:
    """Return 32-char lowercase hex trace_id of the active span, if valid."""
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if ctx is not None and ctx.is_valid:
        return format(ctx.trace_id, "032x")
    return None


def inject_traceparent() -> str | None:
    """Inject current W3C `traceparent` header from active OTel context."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier.get("traceparent")


@contextmanager
def start_invoke_agent_span(
    incident_id: str,
    *,
    agent_version: str = "0.1.0",
) -> Iterator[tuple[Span, str | None]]:
    """Wrap an entire incident triage run in a GenAI `invoke_agent` parent span."""
    tracer = get_tracer()
    with tracer.start_as_current_span(
        "invoke_agent",
        attributes={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.id": "incident-triage-agent",
            "gen_ai.agent.version": agent_version,
            "gen_ai.conversation.id": str(incident_id),
        },
    ) as span:
        ctx = span.get_span_context()
        trace_id_hex = format(ctx.trace_id, "032x") if ctx is not None and ctx.is_valid else None
        yield span, trace_id_hex


@contextmanager
def start_llm_chat_span(
    *,
    request_model: str,
    provider_name: str = "google_genai",
) -> Iterator[Span]:
    """Wrap a Gemini structured-output generation call in a GenAI `chat` child span."""
    tracer = get_tracer()
    with tracer.start_as_current_span(
        "chat",
        attributes={
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": provider_name,
            "gen_ai.request.model": request_model,
        },
    ) as span:
        yield span


def record_llm_usage_on_span(
    span: Span | Any,
    *,
    response_model: str | None,
    input_tokens: int,
    output_tokens: int,
) -> None:
    """Attach strictly non-PII token usage and response model attributes to a `chat` span."""
    if response_model:
        span.set_attribute("gen_ai.response.model", response_model)
    span.set_attribute("gen_ai.usage.input_tokens", max(0, int(input_tokens)))
    span.set_attribute("gen_ai.usage.output_tokens", max(0, int(output_tokens)))


@contextmanager
def start_execute_tool_span(tool_name: str) -> Iterator[tuple[Span, str | None]]:
    """Wrap an MCP diagnostic tool call in a GenAI `execute_tool` child span."""
    tracer = get_tracer()
    with tracer.start_as_current_span(
        "execute_tool",
        attributes={
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": tool_name,
        },
    ) as span:
        traceparent = inject_traceparent()
        yield span, traceparent


def finalize_tool_span(
    span: Span | Any,
    *,
    latency_ms: int,
    tool_status: str,
) -> None:
    """Record tool execution latency and outcome status without attaching payload data."""
    span.set_attribute("tool.latency_ms", max(0, int(latency_ms)))
    span.set_attribute("tool.status", tool_status)
    if tool_status != "ok":
        span.set_status(Status(StatusCode.ERROR, tool_status))
