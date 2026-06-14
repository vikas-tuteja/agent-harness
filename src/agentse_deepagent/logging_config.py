"""structlog setup for the deepagents harness.

JSON in-cluster, console for local dev (LOG_FORMAT=console). Mirrors the
shape used by agentse-core-services so platform log tooling sees a
consistent schema across the operator, Session Manager, and workers.

Uses stdlib logging backend so ADOT's log bridge can forward records to
CloudWatch via OTLP. OTel trace_id and span_id are injected into every
log record for log-trace correlation in CloudWatch Logs Insights.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any, MutableMapping

import structlog


def _inject_trace_context(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Inject active OTel span's trace_id and span_id into log record."""
    try:
        from opentelemetry import trace
        span = trace.get_current_span()
        if span.is_recording():
            ctx = span.get_span_context()
            event_dict["trace_id"] = format(ctx.trace_id, "032x")
            event_dict["span_id"] = format(ctx.span_id, "016x")
    except Exception:  # noqa: BLE001 — OTel not installed or not configured yet
        pass
    return event_dict


def configure_logging() -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    fmt = os.environ.get("LOG_FORMAT", "json").lower()
    int_level = getattr(logging, level, logging.INFO)

    renderer: structlog.types.Processor = (
        structlog.dev.ConsoleRenderer()
        if fmt == "console"
        else structlog.processors.JSONRenderer()
    )

    # stdlib handler using ProcessorFormatter so structlog's event_dict
    # (including injected trace_id/span_id) passes through to the renderer.
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ]
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    # force=True clears any existing root handlers (including any installed
    # by ADOT auto-instrumentation). Logs reach CloudWatch via stdout; OTel
    # trace correlation is carried by trace_id/span_id fields in the JSON.
    logging.basicConfig(handlers=[handler], level=int_level, force=True)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _inject_trace_context,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
