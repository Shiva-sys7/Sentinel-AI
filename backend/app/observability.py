import logging
import time
import uuid
from typing import Any

import structlog
from prometheus_client import Counter, Gauge, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

HTTP_SECONDS = Histogram(
    "sentinel_http_seconds",
    "Time to first byte",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
ALERTS_INGESTED = Counter("sentinel_alerts_ingested_total", "Alerts received", ["result"])
JOBS = Counter("sentinel_jobs_total", "Jobs finished", ["kind", "outcome"])
JOB_SECONDS = Histogram("sentinel_job_seconds", "Job run time", ["kind"])
QUEUE_DEPTH = Gauge("sentinel_queue_depth", "Jobs by status", ["status"])
CORRELATION_SECONDS = Histogram(
    "sentinel_correlation_seconds",
    "Alert received to incident assigned",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
ANALYSES = Counter("sentinel_analyses_total", "Analyses written", ["provider", "fallback"])
LLM_TOKENS = Counter("sentinel_llm_tokens_total", "Model tokens used", ["direction"])


def configure_logging() -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
    )


class RequestContext:
    """Plain ASGI middleware: BaseHTTPMiddleware would get in the way of streaming."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.log = structlog.get_logger()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request_id = uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message["headers"],
                    (b"x-request-id", request_id.encode()),
                    (b"x-content-type-options", b"nosniff"),
                ]
                self._record(scope, message["status"], time.perf_counter() - started)
            await send(message)

        await self.app(scope, receive, wrapped)

    def _record(self, scope: Scope, status: int, seconds: float) -> None:
        route: Any = scope.get("route")
        # The template, never the raw path: ids in labels would explode cardinality.
        path = getattr(route, "path", "unmatched")
        HTTP_SECONDS.labels(scope["method"], path, status).observe(seconds)
        if path not in ("/healthz", "/readyz", "/metrics"):
            self.log.info(
                "request",
                method=scope["method"],
                route=path,
                status=status,
                ms=round(seconds * 1000, 1),
            )
