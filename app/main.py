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

from app.config import Settings, get_settings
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

def configure_cors(application: FastAPI, settings: Settings) -> None:
    """Attach CORSMiddleware using validated origins and credentials settings."""
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=settings.cors_allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
    )


# Registered before CORS so CORS is the outermost layer and its headers are
# also on 401/429 responses.
app.middleware("http")(request_context_middleware)
configure_cors(app, _settings)

# Order matters: the per-IP limit runs before the key check, so guessing
# keys is rate limited too.
_protected = [Depends(limit_by_ip), Depends(require_api_key)]
app.include_router(relay.router, dependencies=_protected)
app.include_router(x402.router, dependencies=_protected)
app.include_router(transactions.router, dependencies=_protected)
app.include_router(policy.router, dependencies=[Depends(limit_by_ip)])
app.include_router(health.router)  # probes: no key, no rate limit
app.include_router(metrics.router, dependencies=_protected)
