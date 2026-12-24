"""
API key authentication, rate limiting and response security headers.

Authentication: protected routes (/relay/*, /transactions/*) require an
`X-API-Key` header. Keys can be stored in the database (api_keys table)
with optional expiry and usage tracking, or in settings.bridle_api_keys
(environment digests, for backward compatibility). An incoming key is
hashed and compared against configured/stored digests with
hmac.compare_digest, so the comparison takes the same time whether or not,
and wherever, it matches. Expired keys are rejected.

Scopes: each key carries one of three scopes, configured via
BRIDLE_API_KEY_SCOPES (see app/config.py). The default scope for any key
not explicitly listed there is ``read``, i.e. least privilege. Use
``require_scope()`` as a FastAPI dependency to enforce a scope on a router
or route; a scope mismatch returns 403.

  read   — read-only endpoints: GET /transactions/*, GET /metrics
  relay  — relay endpoints (/relay/*, /relay/x402/*) plus read
  admin  — policy write routes plus everything relay and read can do

Rate limiting: two token buckets, one per client IP (every route except
/health and /ready) and one per API key (protected routes). Over the limit
the response is 429 with a Retry-After header in whole seconds. Buckets
live in this process's memory: they reset on restart and are not shared
between worker processes.

Client IP is `request.client.host`. Behind a reverse proxy, run uvicorn
with `--proxy-headers --forwarded-allow-ips=<proxy address>` so that value
is the real client and not the proxy (see docs/DEPLOYMENT.md).

Generate a new key and the digest to configure:

    python -m app.security new-key
"""

from __future__ import annotations

import enum
import hashlib
import hmac
import logging
import math
import secrets
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, Response
from fastapi.security import APIKeyHeader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.database import get_db
from app.deps import get_app_settings
from app.logging_config import bind_log_context

logger = logging.getLogger("bridle.security")

API_KEY_HEADER = "X-API-Key"

# auto_error=False: a missing header is reported by require_api_key with the
# same 401 body as a wrong key, instead of FastAPI's default 403.
_api_key_header = APIKeyHeader(name=API_KEY_HEADER, auto_error=False, description="API key issued by the operator of this Bridle instance.")


# -- scopes -------------------------------------------------------------------------


class KeyScope(str, enum.Enum):
    """Permission levels for API keys, ordered from least to most privileged.

    read   — read-only access: GET /transactions/*, GET /metrics
    relay  — payment relay: /relay/* and /relay/x402/* (implies read)
    admin  — policy write routes: POST /policy/* (implies relay and read)
    """

    READ = "read"
    RELAY = "relay"
    ADMIN = "admin"

    def satisfies(self, required: KeyScope) -> bool:
        """Return True if this scope is at least as permissive as *required*."""
        _order = [KeyScope.READ, KeyScope.RELAY, KeyScope.ADMIN]
        return _order.index(self) >= _order.index(required)


# Default scope assigned to any key not listed in BRIDLE_API_KEY_SCOPES.
DEFAULT_SCOPE = KeyScope.READ


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def key_id(digest: str) -> str:
    """Short, non-secret identifier for a key, safe to log and to key rate limits by."""
    return digest[:12]


def match_api_key(presented: str, digests: list[str]) -> str | None:
    """Digest of the matching configured key, or None. Uses hmac.compare_digest for
    constant-time comparison to prevent timing attacks. Checks every digest in the
    list so the comparison time does not depend on which one matched or whether
    any matched."""
    presented_digest = hash_api_key(presented)
    found: str | None = None
    for digest in digests:
        if hmac.compare_digest(presented_digest, digest):
            found = digest
    return found


def resolve_key_scope(digest: str, scope_map: dict[str, KeyScope]) -> KeyScope:
    """Return the scope configured for *digest*, or DEFAULT_SCOPE if not listed."""
    return scope_map.get(digest, DEFAULT_SCOPE)


# -- rate limiting ------------------------------------------------------------------


@dataclass
class _Bucket:
    tokens: float
    updated: float


class RateLimiter:
    """Token bucket per key: `limit` requests per `window` seconds, refilled
    continuously. `clock` is injectable for tests."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.window = window
        self._rate = limit / window
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._last_prune = clock()

    def hit(self, key: str) -> float | None:
        """Consume one token. Returns None if allowed, else seconds until one is available."""
        now = self._clock()
        self._prune(now)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = _Bucket(tokens=float(self.limit), updated=now)
        else:
            bucket.tokens = min(float(self.limit), bucket.tokens + (now - bucket.updated) * self._rate)
            bucket.updated = now
        if bucket.tokens >= 1:
            bucket.tokens -= 1
            return None
        return (1 - bucket.tokens) / self._rate

    def _prune(self, now: float) -> None:
        # A bucket idle for a full window is full again, so forgetting it is
        # equivalent and keeps memory bounded by the number of recent clients.
        if now - self._last_prune < self.window:
            return
        self._buckets = {k: b for k, b in self._buckets.items() if now - b.updated < self.window}
        self._last_prune = now


class RateLimiters:
    def __init__(self, settings: Settings):
        self.per_ip = RateLimiter(settings.rate_limit_per_ip, settings.rate_limit_window_seconds)
        self.per_key = RateLimiter(settings.rate_limit_per_key, settings.rate_limit_window_seconds)


def _too_many(retry_after: float, scope: str) -> HTTPException:
    seconds = max(1, math.ceil(retry_after))
    return HTTPException(
        status_code=429,
        detail={"error": "rate_limited", "message": f"Too many requests for this {scope}. Retry after {seconds}s.", "retry_after": seconds},
        headers={"Retry-After": str(seconds)},
    )


def _limiters(request: Request) -> RateLimiters:
    return request.app.state.rate_limiters


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def limit_by_ip(request: Request, settings: Settings = Depends(get_app_settings)) -> None:
    if not settings.rate_limit_enabled:
        return
    retry_after = _limiters(request).per_ip.hit(client_ip(request))
    if retry_after is not None:
        logger.warning("Rate limit exceeded", extra={"scope": "ip"})
        raise _too_many(retry_after, "client IP")


async def require_api_key(
    request: Request,
    presented: str | None = Depends(_api_key_header),
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db),
) -> str | None:
    """Returns the caller's key id, or None when auth is disabled.

    The key may also arrive as `Authorization: Bearer <key>`, which is what
    Prometheus' scrape `authorization` setting sends.

    When auth is enabled the matched key's scope is stored on
    ``request.state.key_scope`` for downstream ``require_scope`` checks.
    """
    if settings.bridle_auth_disabled:
        request.state.key_scope = KeyScope.ADMIN
        return None
    if not presented:
        scheme, _, credentials = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer" and credentials.strip():
            presented = credentials.strip()

    digest = match_api_key(presented, settings.api_key_digests) if presented else None
    if digest is None:
        logger.warning("Rejected request with %s API key", "a wrong" if presented else "no")
        raise HTTPException(
            status_code=401,
            detail={"error": "unauthorized", "message": f"Missing or invalid API key. Send it in the {API_KEY_HEADER} header."},
            headers={"WWW-Authenticate": API_KEY_HEADER},
        )

    # Check if key has expired
    if not await check_api_key_expiry(digest, db):
        logger.warning("Rejected request with expired API key")
        raise HTTPException(
            status_code=401,
            detail={"error": "unauthorized", "message": "API key has expired."},
            headers={"WWW-Authenticate": API_KEY_HEADER},
        )

    kid = key_id(digest)
    scope = resolve_key_scope(digest, settings.api_key_scope_map)
    request.state.key_scope = scope
    bind_log_context(api_key_id=kid)
    if settings.rate_limit_enabled:
        retry_after = _limiters(request).per_key.hit(kid)
        if retry_after is not None:
            logger.warning("Rate limit exceeded", extra={"scope": "api_key"})
            raise _too_many(retry_after, "API key")

    # Update last_used_at asynchronously; don't block request on slow DB
    try:
        await update_api_key_last_used(digest, db)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to update last_used_at: %s", exc)

    return kid


# -- response headers ---------------------------------------------------------------

# The API docs hold no caller data. Everything else, including routes added
# later, is no-store unless the route sets its own Cache-Control.
_CACHEABLE_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})


async def security_headers_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path not in _CACHEABLE_PATHS:
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def log_startup_security_warnings(settings: Settings) -> None:
    if settings.bridle_auth_disabled:
        logger.warning(
            "!!! API KEY AUTHENTICATION IS DISABLED (BRIDLE_AUTH_DISABLED=true). Anyone who can reach this "
            "service can call /relay and read /transactions. Never run like this outside local development. !!!"
        )
    elif not settings.api_key_digests:
        logger.warning("BRIDLE_API_KEYS is empty: /relay and /transactions will answer 401 to every request.")
    if not settings.rate_limit_enabled:
        logger.warning("Rate limiting is disabled (RATE_LIMIT_ENABLED=false).")


def _main(argv: list[str]) -> int:
    if argv[1:] == ["new-key"]:
        key = "brdl_" + secrets.token_urlsafe(32)
        print(f"API key (give this to the client; it is not stored anywhere): {key}")
        print(f"Digest  (add this to BRIDLE_API_KEYS):                        {hash_api_key(key)}")
        return 0
    if len(argv) == 3 and argv[1] == "hash-key":
        print(hash_api_key(argv[2]))
        return 0
    print("usage: python -m app.security new-key | hash-key <key>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
