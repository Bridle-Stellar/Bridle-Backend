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
from stellar_sdk.strkey import StrKey

from app.config import Settings, get_settings
from app.database import init_db
from app.logging_config import REQUEST_ID_HEADER, configure_logging, request_context_middleware
from app.routers import agents, health, metrics, policy, relay, transactions, x402
from app.security import RateLimiters, limit_by_ip, log_startup_security_warnings, require_api_key, security_headers_middleware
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
    app.state.x402_gates = set()

    if settings.bridle_contract_id and StrKey.is_valid_contract(settings.bridle_contract_id):
        try:
            contract_check = await health.check_contract_compatibility(client, settings)
        except Exception:  # noqa: BLE001 - startup version check should not crash unless configured to fail
            logger.warning("Startup contract version check failed unexpectedly", exc_info=True)
            if settings.contract_version_mismatch_action == "fail":
                await client.close()
                raise
            app.state.contract_version_check = None
        else:
            if not contract_check["ok"] and settings.contract_version_mismatch_action == "fail":
                await client.close()
                raise RuntimeError(contract_check["error"])
            app.state.contract_version_check = contract_check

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

# The last one registered is the outermost. CORS wraps the request context so
# its headers are also on 401/429 responses; the security headers wrap CORS so
# they are also on the preflight responses CORS answers itself.
app.middleware("http")(request_context_middleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_settings.cors_origins_list,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
)
app.middleware("http")(security_headers_middleware)

# Order matters: the per-IP limit runs before the key check, so guessing
# keys is rate limited too.
_protected = [Depends(limit_by_ip), Depends(require_api_key)]
_read_protected = _protected
app.include_router(relay.router, dependencies=_protected)
app.include_router(x402.router, dependencies=_protected)
app.include_router(transactions.router, dependencies=_protected)
app.include_router(agents.router, dependencies=_protected)
app.include_router(policy.router, dependencies=[Depends(limit_by_ip)])
app.include_router(health.router)  # probes: no key, no rate limit
app.include_router(metrics.router, dependencies=_read_protected)
