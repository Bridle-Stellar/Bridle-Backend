"""
Liveness and readiness probes. Neither needs an API key or counts against
rate limits.

GET /health is liveness: the process is up and serving HTTP. It touches
nothing else, so an orchestrator restarting on its failure never restarts
a healthy process because a dependency is down.

GET /ready is readiness: this instance can do its job right now.
  - database: a trivial query succeeds
  - rpc: the Soroban RPC endpoint answers getNetwork, and its passphrase is
    the one this service is configured for (a mismatch means every signed
    entry would be for the wrong network)
  - contract: BRIDLE_CONTRACT_ID is set and is a valid contract address, and
    version() and supported_interface() are queried from the deployed contract.
    A mismatch against EXPECTED_CONTRACT_VERSION / EXPECTED_CONTRACT_INTERFACE
    logs a warning (or fails readiness when CONTRACT_VERSION_MISMATCH_ACTION=fail).
It answers 200 when every check passes and 503 otherwise, with the same
body either way. Results are reused for READY_CACHE_SECONDS.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from stellar_sdk.strkey import StrKey

from app.config import Settings
from app.database import get_db
from app.deps import get_app_settings, get_soroban_client
from app.schemas import ReadinessResponse, VersionResponse
from app.services.soroban_client import SorobanCallError, SorobanContractClient

logger = logging.getLogger("bridle.health")

router = APIRouter(tags=["meta"])


@router.get(
    "/health",
    summary="Liveness check",
    description="Returns `{\"status\": \"ok\"}` if the HTTP process is alive. Does not check dependencies or count against rate limits.",
    responses={
        200: {
            "description": "Service is alive.",
            "content": {"application/json": {"example": {"status": "ok"}}},
        }
    },
)
async def health() -> dict:
    return {"status": "ok"}


@router.get(
    "/version",
    response_model=VersionResponse,
    summary="Build and version info",
    description="Returns the application version, deployed Git commit SHA (from GIT_COMMIT_SHA), and Python runtime version.",
)
async def version(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> VersionResponse:
    return VersionResponse(
        version=request.app.version,
        commit_sha=settings.git_commit_sha or None,
        python_version=platform.python_version(),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={
        503: {
            "description": "At least one dependency check failed.",
            "model": ReadinessResponse,
            "content": {
                "application/json": {
                    "example": {
                        "status": "not_ready",
                        "checks": {
                            "database": {"ok": True},
                            "rpc": {"ok": False, "error": "TimeoutError"},
                            "contract": {"ok": True, "contract_id": "C...", "version_check": "unavailable"},
                        },
                    }
                }
            },
        }
    },
    summary="Readiness check",
    description="Checks the database, the Soroban RPC endpoint (and that it serves the configured network) and the contract configuration.",
)
async def ready(
    request: Request,
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    settings: Settings = Depends(get_app_settings),
) -> JSONResponse:
    cached = getattr(request.app.state, "ready_cache", None)
    now = time.monotonic()
    if cached is not None and now - cached[0] < settings.ready_cache_seconds:
        body = cached[1]
    else:
        body = await _run_checks(db, client, settings)
        request.app.state.ready_cache = (now, body)
    return JSONResponse(status_code=200 if body["status"] == "ready" else 503, content=body)


async def _run_checks(db: AsyncSession, client: SorobanContractClient, settings: Settings) -> dict[str, Any]:
    async def database() -> dict[str, Any]:
        await db.execute(select(literal(1)))
        return {"ok": True}

    async def rpc() -> dict[str, Any]:
        passphrase = await client.rpc_network_passphrase()
        if passphrase != settings.network_passphrase:
            return {"ok": False, "error": f"RPC serves {passphrase!r} but NETWORK_PASSPHRASE is {settings.network_passphrase!r}."}
        ledger_close_time = await client.latest_ledger_close_time()
        drift_seconds = datetime.now(timezone.utc).timestamp() - ledger_close_time
        within_threshold = abs(drift_seconds) <= settings.ready_ledger_clock_drift_threshold_seconds
        result: dict[str, Any] = {
            "ok": within_threshold,
            "network_passphrase": passphrase,
            "ledger_clock_drift_seconds": round(drift_seconds, 3),
            "ledger_clock_drift_threshold_seconds": settings.ready_ledger_clock_drift_threshold_seconds,
        }
        if not within_threshold:
            result["error"] = "Server time differs from latest ledger close time beyond the configured threshold."
        return result

    async def contract() -> dict[str, Any]:
        return await check_contract_compatibility(client, settings)

    names = ("database", "rpc", "contract")
    results = await asyncio.gather(*(_timed(check, settings.ready_check_timeout_seconds) for check in (database, rpc, contract)))
    checks = dict(zip(names, results, strict=True))
    return {"status": "ready" if all(c["ok"] for c in checks.values()) else "not_ready", "checks": checks}


async def check_contract_compatibility(client: SorobanContractClient, settings: Settings) -> dict[str, Any]:
    """Queries version() and supported_interface() from the deployed contract
    and compares them against configured expectations."""
    contract_id = settings.bridle_contract_id
    if not contract_id:
        return {"ok": False, "error": "BRIDLE_CONTRACT_ID is not set."}
    if not StrKey.is_valid_contract(contract_id):
        return {"ok": False, "error": "BRIDLE_CONTRACT_ID is not a valid contract address."}

    try:
        version, supported_interface = await asyncio.gather(
            client.get_contract_version(),
            client.get_supported_interface(),
        )
    except SorobanCallError as exc:
        msg = f"Contract {contract_id} version/interface check unavailable: {exc}"
        logger.warning(msg)
        if settings.contract_version_mismatch_action == "fail":
            return {"ok": False, "contract_id": contract_id, "version_check": "unavailable", "error": msg}
        return {"ok": True, "contract_id": contract_id, "version_check": "unavailable"}

    mismatches: list[str] = []
    if settings.expected_contract_version and version != settings.expected_contract_version:
        mismatches.append(f"version {version!r} != expected {settings.expected_contract_version!r}")
    if settings.expected_contract_interface and supported_interface != settings.expected_contract_interface:
        mismatches.append(f"supported_interface {supported_interface!r} != expected {settings.expected_contract_interface!r}")

    if mismatches:
        reason = f"Contract {contract_id} mismatch: {'; '.join(mismatches)}."
        logger.warning(reason)
        if settings.contract_version_mismatch_action == "fail":
            return {
                "ok": False,
                "contract_id": contract_id,
                "version": version,
                "supported_interface": supported_interface,
                "version_check": "mismatch",
                "error": reason,
            }
        return {
            "ok": True,
            "contract_id": contract_id,
            "version": version,
            "supported_interface": supported_interface,
            "version_check": "mismatch",
            "warning": reason,
        }

    return {
        "ok": True,
        "contract_id": contract_id,
        "version": version,
        "supported_interface": supported_interface,
        "version_check": "ok",
    }


async def _timed(check: Callable[[], Awaitable[dict[str, Any]]], timeout: float) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(check(), timeout=timeout)
    except TimeoutError:
        return {"ok": False, "error": f"Timed out after {timeout:g}s."}
    except Exception as exc:  # noqa: BLE001 - a failed check is reported, never raised
        # /ready is public: return only the exception type, log the details.
        logger.warning("Readiness check %s failed", getattr(check, "__name__", "?"), exc_info=True)
        return {"ok": False, "error": type(exc).__name__}
