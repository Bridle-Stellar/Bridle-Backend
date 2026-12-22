"""
FastAPI application entrypoint.

Wires together the database, the Soroban client, the policy cache, and the
background sync worker at startup, and tears them down cleanly at
shutdown. Run with: uvicorn app.main:app --reload
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings
from app.database import init_db
from app.logging_config import REQUEST_ID_HEADER, configure_logging, request_context_middleware
from app.routers import health, metrics, policy, relay, transactions, x402
from app.security import RateLimiters, limit_by_ip, log_startup_security_warnings, require_api_key
from app.services.policy_cache import PolicyStateCache
from app.services.soroban_client import SorobanContractClient
from app.services.sync_worker import SyncWorker

_settings = get_settings()
configure_logging(_settings.log_level, _settings.log_format)
logger = logging.getLogger("bridle.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    log_startup_security_warnings(settings)
    await init_db()

    client = SorobanContractClient(settings)
    app.state.soroban_client = client
    app.state.policy_cache = PolicyStateCache(client, settings.policy_cache_ttl_seconds)

    worker = SyncWorker(client, settings)
    app.state.sync_worker = worker
    if settings.sync_worker_enabled:
        worker.start()

    yield

    if settings.sync_worker_enabled:
        await worker.stop()
    await client.close()


app = FastAPI(
    title="Bridle Backend",
    description=(
        "Off-chain relayer for Bridle: intercepts an AI agent's payment attempts, "
        "checks them against on-chain spending policy (allowlist, caps, kill switch), "
        "and only forwards payments the contract itself has authorized and recorded. "
        "See the README for the confirmed auth model (the agent's own key, not the "
        "relayer's, authorizes every spend) and the two-step /relay/prepare + "
        "/relay/submit flow that follows from it."
    ),
    version="0.2.0",
    lifespan=lifespan,
)

app.state.rate_limiters = RateLimiters(_settings)


class RequestBodySizeLimitMiddleware:
    """Reject HTTP requests whose body exceeds ``max_body_bytes`` with 413.

    Checks ``Content-Length`` upfront when present and also enforces the limit
    while reading chunks before forwarding to the downstream app, so chunked or
    misdeclared bodies cannot exhaust memory or reach FastAPI's body parser.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    def _too_large_response(self) -> JSONResponse:
        return JSONResponse(
            status_code=413,
            content={
                "detail": {
                    "error": "payload_too_large",
                    "message": f"Request body exceeds maximum allowed size of {self.max_body_bytes} bytes.",
                }
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for header_name, header_value in scope.get("headers", ()):
            if header_name.lower() == b"content-length":
                try:
                    content_length = int(header_value)
                except ValueError:
                    break
                if content_length > self.max_body_bytes:
                    response = self._too_large_response()
                    await response(scope, receive, send)
                    return
                break

        chunks: list[bytes] = []
        bytes_received = 0
        disconnected = False

        while True:
            message = await receive()
            msg_type = message["type"]
            if msg_type == "http.disconnect":
                disconnected = True
                break
            if msg_type == "http.request":
                chunk = message.get("body", b"")
                bytes_received += len(chunk)
                if bytes_received > self.max_body_bytes:
                    response = self._too_large_response()
                    await response(scope, receive, send)
                    return
                if chunk:
                    chunks.append(chunk)
                if not message.get("more_body", False):
                    break

        body = b"".join(chunks)
        body_sent = False

        async def replay_receive() -> Message:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                if disconnected and not body:
                    return {"type": "http.disconnect"}
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)


# Registered before request_context_middleware and CORS so CORS headers and
# request IDs/logging also apply to 413/401/429 responses, while body size is
# enforced before any route handler or payload parsing runs.
app.add_middleware(RequestBodySizeLimitMiddleware, max_body_bytes=_settings.max_request_body_bytes)
app.middleware("http")(request_context_middleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_settings.cors_origins_list,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
)

# Order matters: the per-IP limit runs before the key check, so guessing
# keys is rate limited too.
_protected = [Depends(limit_by_ip), Depends(require_api_key)]
app.include_router(relay.router, dependencies=_protected)
app.include_router(x402.router, dependencies=_protected)
app.include_router(transactions.router, dependencies=_protected)
app.include_router(policy.router, dependencies=[Depends(limit_by_ip)])
app.include_router(health.router)  # probes: no key, no rate limit
app.include_router(metrics.router, dependencies=_protected)
