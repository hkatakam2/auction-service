import os

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor

TRACER_NAME = "auction-service"
_TRUTHY_VALUES = {"1", "true", "yes", "on"}


def init_tracing(app: FastAPI, *, console_export: bool | None = None) -> TracerProvider:
    """Configure OpenTelemetry tracing and instrument the FastAPI application."""
    provider = TracerProvider(resource=Resource.create({"service.name": TRACER_NAME}))
    if console_export is None:
        console_export = os.getenv("OTEL_CONSOLE_EXPORT", "false").strip().lower() in _TRUTHY_VALUES
    if console_export:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
    app.state.tracer_provider = provider
    return provider


def get_tracer() -> trace.Tracer:
    """Return the service OpenTelemetry tracer."""
    return trace.get_tracer(TRACER_NAME)


def get_current_trace_id() -> str | None:
    """Return the active 32-hex-char trace ID, or None if no valid span is active."""
    span_context = trace.get_current_span().get_span_context()
    if span_context.is_valid:
        return format(span_context.trace_id, "032x")
    return None
