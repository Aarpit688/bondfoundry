"""OTel initialisation + no-op fallback when the SDK isn't installed.

Three pieces:

  init_tracing(service_name) — wires the OTLP exporter onto the global
      tracer provider. Idempotent. No-op when OTEL_EXPORTER_OTLP_ENDPOINT
      isn't set OR the optional opentelemetry packages aren't present.

  get_tracer(name)           — returns a tracer that emits real spans
      after init_tracing has run, otherwise returns a no-op tracer so
      callers can always write ``with tracer.start_as_current_span(...):``.

  start_span(name, attrs)    — convenience contextmanager. Useful where a
      caller wants a single span line rather than passing the tracer.

Plus the propagation helpers needed by HTTP + MCP boundaries:

  inject_traceparent(headers)  — writes the W3C ``traceparent`` (and
      ``tracestate``) into a mutable headers dict.

  traceparent_from_headers(h)  — extracts incoming traceparent into an
      ``Context`` callers attach with ``otel.context.attach``.

  correlation_id_from_trace()  — returns the current span's hex trace_id
      for the audit ``correlation_id`` join. ``"local-<uuid>"`` fallback
      when no span is active.
"""

from __future__ import annotations

import contextlib
import logging
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from bondfoundry_authlib import environment

logger = logging.getLogger("bondfoundry.observability")

try:  # pragma: no cover — branch covered by either path
    from opentelemetry import trace
    from opentelemetry.baggage.propagation import W3CBaggagePropagator
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.propagators.composite import CompositePropagator
    from opentelemetry.propagators.textmap import (
        DefaultGetter,
        DefaultSetter,
    )
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    _OTEL_AVAILABLE = True
except Exception:
    trace = None  # type: ignore[assignment]
    _OTEL_AVAILABLE = False


@dataclass(frozen=True)
class OTelConfig:
    service_name: str
    exporter_endpoint: str | None = None
    environment: str = "dev"
    sample_ratio: float = 1.0

    @classmethod
    def from_env(cls, service_name: str) -> OTelConfig:
        return cls(
            service_name=service_name,
            exporter_endpoint=os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"),
            environment=environment(),
            sample_ratio=_sample_ratio_from_env(),
        )


def _sample_ratio_from_env() -> float:
    raw = os.environ.get("OTEL_TRACE_SAMPLE_RATIO", "1.0")
    try:
        ratio = float(raw)
    except ValueError:
        ratio = float("nan")
    if not 0.0 <= ratio <= 1.0:
        logger.warning(
            "OTEL_TRACE_SAMPLE_RATIO=%r is not a number between 0 and 1; using 1.0",
            raw,
        )
        return 1.0
    return ratio


_INITIALISED = False
_PROPAGATOR: Any | None = None


def _build_provider(cfg: OTelConfig) -> TracerProvider:
    resource = Resource.create(
        {
            "service.name": cfg.service_name,
            "deployment.environment": cfg.environment,
            "bondfoundry.framework": "FINOS-AIGF",
            "bondfoundry.framework.version": "2.0",
        }
    )
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(TraceIdRatioBased(cfg.sample_ratio)),
    )
    if cfg.exporter_endpoint:
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=cfg.exporter_endpoint))
        )
    return provider


def init_tracing(service_name: str, *, config: OTelConfig | None = None) -> None:
    """Boot the global tracer provider for this process.

    Idempotent and safe to call from each entry point — guards against
    double-registration. Does nothing when the OTel SDK isn't installed
    or when no OTLP endpoint is configured (treats the absence of an
    endpoint as "tracing disabled" so dev runs stay quiet).
    """
    global _INITIALISED, _PROPAGATOR
    if _INITIALISED:
        return
    _INITIALISED = True

    cfg = config or OTelConfig.from_env(service_name)
    if not _OTEL_AVAILABLE:
        logger.info("opentelemetry SDK not installed; tracing disabled for %s", service_name)
        return
    if not cfg.exporter_endpoint:
        logger.info("OTEL_EXPORTER_OTLP_ENDPOINT unset; tracing disabled for %s", service_name)
        return

    provider = _build_provider(cfg)
    trace.set_tracer_provider(provider)

    _PROPAGATOR = CompositePropagator(
        [
            TraceContextTextMapPropagator(),
            W3CBaggagePropagator(),
        ]
    )
    logger.info(
        "OTel tracing enabled for service=%s endpoint=%s sample=%s",
        cfg.service_name,
        cfg.exporter_endpoint,
        cfg.sample_ratio,
    )


def get_tracer(name: str) -> Any:
    """Return a tracer that's safe to use whether or not tracing is on."""
    if not _OTEL_AVAILABLE:
        return _NoopTracer()
    return trace.get_tracer(name)


@contextlib.contextmanager
def start_span(name: str, **attributes: Any) -> Iterator[Any]:
    """Emit one span around the wrapped block."""
    tracer = get_tracer("bondfoundry")
    with tracer.start_as_current_span(name) as span:
        for k, v in attributes.items():
            try:
                span.set_attribute(k, v)
            except Exception:
                pass
        yield span


def inject_traceparent(headers: dict[str, str]) -> dict[str, str]:
    """Write the W3C ``traceparent`` of the current context onto ``headers``."""
    if not _OTEL_AVAILABLE or _PROPAGATOR is None:
        return headers
    _PROPAGATOR.inject(carrier=headers, setter=DefaultSetter())
    return headers


def traceparent_from_headers(headers: dict[str, str]) -> Any | None:
    """Extract an OTel ``Context`` from inbound ``traceparent`` if present."""
    if not _OTEL_AVAILABLE or _PROPAGATOR is None:
        return None
    return _PROPAGATOR.extract(carrier=headers, getter=DefaultGetter())


def correlation_id_from_trace() -> str:
    """Get the current trace_id (hex) for the audit ``correlation_id`` join.

    Falls back to a UUID4-based local id when no span is active so
    audit rows are never written with a null correlation_id.
    """
    if _OTEL_AVAILABLE:
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        if ctx and ctx.is_valid:
            return f"{ctx.trace_id:032x}"
    return f"local-{uuid.uuid4().hex}"


class _NoopSpan:
    def set_attribute(self, *_: Any, **__: Any) -> None: ...
    def set_status(self, *_: Any, **__: Any) -> None: ...
    def record_exception(self, *_: Any, **__: Any) -> None: ...
    def end(self) -> None: ...
    def __enter__(self) -> _NoopSpan:
        return self

    def __exit__(self, *_: Any) -> None: ...


class _NoopTracer:
    @contextlib.contextmanager
    def start_as_current_span(self, _name: str, **_: Any) -> Iterator[_NoopSpan]:
        yield _NoopSpan()
