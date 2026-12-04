"""
Prometheus metrics, served at GET /metrics (API key required).

Every label has a small, fixed set of values: routes are reported by their
template (/transactions/{transaction_id}, never a real ID), RPC calls by
method name, and spend decisions by outcome and rejection reason. No
addresses, amounts, keys, hashes or XDR are ever used as labels.
"""

from __future__ import annotations

import inspect
import time
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

HTTP_REQUESTS = Counter(
    "bridle_http_requests_total",
    "HTTP requests handled, by method, route template and status code.",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "bridle_http_request_duration_seconds",
    "HTTP request latency, by method and route template.",
    ["method", "route"],
)
SPEND_DECISIONS = Counter(
    "bridle_spend_decisions_total",
    "Payment attempts logged by the relay, by outcome (approved/rejected) and rejection reason ('none' when approved).",
    ["outcome", "reason"],
)
RPC_LATENCY = Histogram(
    "bridle_rpc_request_duration_seconds",
    "Soroban RPC call latency, by RPC method.",
    ["method"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16),
)
RPC_ERRORS = Counter(
    "bridle_rpc_errors_total",
    "Soroban RPC calls that raised, by RPC method.",
    ["method"],
)

__all__ = ["CONTENT_TYPE_LATEST", "generate_latest", "TimedRpc", "observe_request", "record_spend_decision"]


def observe_request(method: str, route: str, status: int, seconds: float) -> None:
    HTTP_REQUESTS.labels(method, route, str(status)).inc()
    HTTP_LATENCY.labels(method, route).observe(seconds)


def record_spend_decision(outcome: str, reason: str | None) -> None:
    SPEND_DECISIONS.labels(outcome, reason or "none").inc()


class TimedRpc:
    """Wraps a SorobanServerAsync so every awaited method call is timed.

    Only coroutine methods are wrapped; plain attributes pass through."""

    def __init__(self, server: Any):
        self._server = server

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._server, name)
        if name.startswith("_") or name == "close" or not inspect.iscoroutinefunction(attr):
            return attr

        async def timed(*args: Any, **kwargs: Any) -> Any:
            start = time.perf_counter()
            try:
                return await attr(*args, **kwargs)
            except Exception:
                RPC_ERRORS.labels(name).inc()
                raise
            finally:
                RPC_LATENCY.labels(name).observe(time.perf_counter() - start)

        return timed
