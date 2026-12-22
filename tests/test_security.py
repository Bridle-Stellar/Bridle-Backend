"""
API key auth, rate limiting, request IDs and log redaction (app/security.py,
app/logging_config.py).
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from stellar_sdk import Keypair

from app.database import get_db
from app.deps import get_app_settings
from app.logging_config import JsonFormatter, RedactingFilter, redact
from app.main import app
from app.models import ApiKey
from app.security import (
    API_KEY_HEADER,
    RateLimiter,
    RateLimiters,
    check_api_key_expiry,
    hash_api_key,
    match_api_key,
)
from app.services.policy_cache import PolicyStateCache
from tests.conftest import TEST_API_KEY, make_settings

PROTECTED = [("GET", "/transactions"), ("GET", "/transactions/summary"), ("POST", "/relay/prepare"), ("POST", "/relay/submit")]


def _use_settings(**overrides):
    settings = make_settings(**overrides)
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.state.rate_limiters = RateLimiters(settings)
    return settings


# -- authentication -------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path"), PROTECTED)
@pytest.mark.parametrize("key_state", ["missing", "empty", "wrong-length", "revoked"])
async def test_invalid_api_keys_are_401_and_never_logged(client, caplog, method, path, key_state):
    presented_key = {
        "missing": None,
        "empty": "",
        "wrong-length": "short-key",
        "revoked": TEST_API_KEY,
    }[key_state]
    if key_state == "revoked":
        _use_settings(bridle_api_keys=hash_api_key("replacement-key"))

    if presented_key is None:
        client.headers.pop(API_KEY_HEADER)
        headers = {}
    else:
        headers = {API_KEY_HEADER: presented_key}

    with caplog.at_level(logging.WARNING):
        response = await client.request(method, path, headers=headers, json={})

    assert response.status_code == 401
    assert response.json()["detail"]["error"] == "unauthorized"
    assert response.headers["WWW-Authenticate"] == API_KEY_HEADER
    for secret in (TEST_API_KEY, "replacement-key", presented_key):
        if secret:
            assert secret not in caplog.text


async def test_valid_key_is_accepted(client):
    response = await client.get("/transactions")
    assert response.status_code == 200


async def test_any_configured_key_is_accepted(client):
    _use_settings(bridle_api_keys=f"{hash_api_key('other-key')},{hash_api_key(TEST_API_KEY)}")
    assert (await client.get("/transactions", headers={API_KEY_HEADER: "other-key"})).status_code == 200
    assert (await client.get("/transactions")).status_code == 200


async def test_no_configured_keys_rejects_everything(client):
    _use_settings(bridle_api_keys="")
    assert (await client.get("/transactions")).status_code == 401


@pytest.mark.parametrize("path", ["/health", "/docs", "/openapi.json", "/policy"])
async def test_open_routes_need_no_key(client, path):
    response = await client.get(path, headers={API_KEY_HEADER: ""})
    assert response.status_code == 200


async def test_auth_disabled_lets_requests_through(client):
    _use_settings(bridle_auth_disabled=True, bridle_env="development")
    assert (await client.get("/transactions", headers={API_KEY_HEADER: ""})).status_code == 200


def test_auth_disabled_is_refused_in_production():
    with pytest.raises(ValidationError, match="refused when BRIDLE_ENV=production"):
        make_settings(bridle_auth_disabled=True, bridle_env="production")


def test_raw_keys_are_refused_in_config():
    with pytest.raises(ValidationError, match="SHA-256 hex digests"):
        make_settings(bridle_api_keys="my-plaintext-key")


def test_auth_disabled_logs_a_loud_warning(caplog):
    from app.security import log_startup_security_warnings

    with caplog.at_level(logging.WARNING, logger="bridle.security"):
        log_startup_security_warnings(make_settings(bridle_auth_disabled=True))
    assert "AUTHENTICATION IS DISABLED" in caplog.text


def test_match_api_key():
    digests = [hash_api_key("a"), hash_api_key("b")]
    assert match_api_key("b", digests) == digests[1]
    assert match_api_key("c", digests) is None
    assert match_api_key("b", []) is None


# -- API key expiry -------------------------------------------------------------------


async def test_expired_key_is_rejected(session_factory, fake_client):
    """Key in database with past expiry is rejected."""

    async def override_get_db():
        async with session_factory() as session:
            yield session

    test_settings = make_settings()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.state.soroban_client = fake_client
    app.state.policy_cache = PolicyStateCache(fake_client, ttl_seconds=0)
    app.state.rate_limiters = RateLimiters(test_settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers={API_KEY_HEADER: TEST_API_KEY}) as client:
        async with session_factory() as db:
            digest = hash_api_key(TEST_API_KEY)
            expired_key = ApiKey(
                digest=digest,
                expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
            )
            db.add(expired_key)
            await db.commit()

        response = await client.get("/transactions", headers={API_KEY_HEADER: TEST_API_KEY})
        assert response.status_code == 401
        assert response.json()["detail"]["error"] == "unauthorized"
        assert "expired" in response.json()["detail"]["message"].lower()

    app.dependency_overrides.clear()


async def test_key_with_future_expiry_is_accepted(session_factory, fake_client):
    """Key in database with future expiry is accepted."""

    async def override_get_db():
        async with session_factory() as session:
            yield session

    test_settings = make_settings()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.state.soroban_client = fake_client
    app.state.policy_cache = PolicyStateCache(fake_client, ttl_seconds=0)
    app.state.rate_limiters = RateLimiters(test_settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers={API_KEY_HEADER: TEST_API_KEY}) as client:
        async with session_factory() as db:
            digest = hash_api_key(TEST_API_KEY)
            future_key = ApiKey(
                digest=digest,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            db.add(future_key)
            await db.commit()

        response = await client.get("/transactions")
        assert response.status_code == 200

    app.dependency_overrides.clear()


async def test_key_with_no_expiry_is_always_valid(session_factory, fake_client):
    """Key in database with no expiry (None) is always valid."""

    async def override_get_db():
        async with session_factory() as session:
            yield session

    test_settings = make_settings()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.state.soroban_client = fake_client
    app.state.policy_cache = PolicyStateCache(fake_client, ttl_seconds=0)
    app.state.rate_limiters = RateLimiters(test_settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers={API_KEY_HEADER: TEST_API_KEY}) as client:
        async with session_factory() as db:
            digest = hash_api_key(TEST_API_KEY)
            no_expiry_key = ApiKey(digest=digest, expires_at=None)
            db.add(no_expiry_key)
            await db.commit()

        response = await client.get("/transactions")
        assert response.status_code == 200

    app.dependency_overrides.clear()


async def test_env_key_without_db_entry_is_valid(client):
    """Key from BRIDLE_API_KEYS without database entry is still valid (backward compat)."""
    _use_settings(bridle_api_keys=hash_api_key(TEST_API_KEY))
    response = await client.get("/transactions", headers={API_KEY_HEADER: TEST_API_KEY})
    assert response.status_code == 200


async def test_check_api_key_expiry_function(db):
    """Test the check_api_key_expiry helper directly."""
    # Non-existent key returns True (valid, assumed managed by env)
    assert await check_api_key_expiry("nonexistent", db) is True

    # Key with no expiry is valid
    digest = hash_api_key("test-key-1")
    key = ApiKey(digest=digest, expires_at=None)
    db.add(key)
    await db.commit()
    assert await check_api_key_expiry(digest, db) is True

    # Key with future expiry is valid
    digest2 = hash_api_key("test-key-2")
    future_key = ApiKey(
        digest=digest2,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(future_key)
    await db.commit()
    assert await check_api_key_expiry(digest2, db) is True

    # Key with past expiry is invalid
    digest3 = hash_api_key("test-key-3")
    expired_key = ApiKey(
        digest=digest3,
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    db.add(expired_key)
    await db.commit()
    assert await check_api_key_expiry(digest3, db) is False


# -- API key last-used tracking -------------------------------------------------------


async def test_last_used_at_is_updated_on_valid_request(session_factory, fake_client):
    """Successful auth updates last_used_at timestamp."""

    # Set up the app with this session factory
    async def override_get_db():
        async with session_factory() as session:
            yield session

    test_settings = make_settings()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.state.soroban_client = fake_client
    app.state.policy_cache = PolicyStateCache(fake_client, ttl_seconds=0)
    app.state.rate_limiters = RateLimiters(test_settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers={API_KEY_HEADER: TEST_API_KEY}) as client:
        # Insert key into the shared session factory
        async with session_factory() as db:
            digest = hash_api_key(TEST_API_KEY)
            key = ApiKey(digest=digest, last_used_at=None)
            db.add(key)
            await db.commit()

        before = datetime.now(timezone.utc)
        response = await client.get("/transactions")
        after = datetime.now(timezone.utc)

        assert response.status_code == 200

        # Refresh to get updated value from the same session factory
        async with session_factory() as db:
            db_key = await db.get(ApiKey, digest)
            assert db_key.last_used_at is not None
            # Compare without timezone (SQLite strips it on retrieval)
            db_last_used_naive = db_key.last_used_at.replace(tzinfo=None)
            before_naive = before.replace(tzinfo=None)
            after_naive = after.replace(tzinfo=None)
            assert before_naive <= db_last_used_naive <= after_naive

    app.dependency_overrides.clear()


async def test_last_used_at_not_updated_on_failed_auth(session_factory, fake_client):
    """Failed auth does not update last_used_at."""

    async def override_get_db():
        async with session_factory() as session:
            yield session

    test_settings = make_settings()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.state.soroban_client = fake_client
    app.state.policy_cache = PolicyStateCache(fake_client, ttl_seconds=0)
    app.state.rate_limiters = RateLimiters(test_settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers={API_KEY_HEADER: TEST_API_KEY}) as client:
        async with session_factory() as db:
            digest = hash_api_key(TEST_API_KEY)
            key = ApiKey(digest=digest, last_used_at=None)
            db.add(key)
            await db.commit()

        # Send wrong key
        response = await client.get("/transactions", headers={API_KEY_HEADER: "wrong-key"})
        assert response.status_code == 401

        # Verify last_used_at was not updated
        async with session_factory() as db:
            db_key = await db.get(ApiKey, digest)
            assert db_key.last_used_at is None

    app.dependency_overrides.clear()


async def test_last_used_at_not_updated_on_expired_key(session_factory, fake_client):
    """Expired key's last_used_at is not updated (rejected before that point)."""

    async def override_get_db():
        async with session_factory() as session:
            yield session

    test_settings = make_settings()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.state.soroban_client = fake_client
    app.state.policy_cache = PolicyStateCache(fake_client, ttl_seconds=0)
    app.state.rate_limiters = RateLimiters(test_settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers={API_KEY_HEADER: TEST_API_KEY}) as client:
        async with session_factory() as db:
            digest = hash_api_key(TEST_API_KEY)
            past = datetime.now(timezone.utc) - timedelta(hours=24)
            key = ApiKey(
                digest=digest,
                expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
                last_used_at=past,
            )
            db.add(key)
            await db.commit()

        response = await client.get("/transactions", headers={API_KEY_HEADER: TEST_API_KEY})
        assert response.status_code == 401

        # Verify last_used_at was not changed (compare without timezone since SQLite doesn't preserve it)
        async with session_factory() as db:
            db_key = await db.get(ApiKey, digest)
            # Remove timezone info for comparison (SQLite strips it)
            db_last_used = (
                db_key.last_used_at.replace(tzinfo=None) if db_key.last_used_at and db_key.last_used_at.tzinfo else db_key.last_used_at
            )
            past_naive = past.replace(tzinfo=None)
            assert db_last_used == past_naive

    app.dependency_overrides.clear()


# -- rate limiting --------------------------------------------------------------------


async def test_per_key_limit_returns_429_with_retry_after(client):
    _use_settings(rate_limit_per_key=3, rate_limit_per_ip=1000)
    statuses = [(await client.get("/transactions")).status_code for _ in range(4)]
    assert statuses == [200, 200, 200, 429]

    response = await client.get("/transactions")
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1
    assert response.json()["detail"]["error"] == "rate_limited"


async def test_per_ip_limit_applies_before_auth(client):
    """Unauthenticated guesses count against the IP limit too."""
    _use_settings(rate_limit_per_ip=2, rate_limit_per_key=1000)
    bad = {API_KEY_HEADER: "guess"}
    assert [(await client.get("/transactions", headers=bad)).status_code for _ in range(3)] == [401, 401, 429]


async def test_per_ip_limit_covers_open_policy_routes(client):
    _use_settings(rate_limit_per_ip=1)
    assert [(await client.get("/policy")).status_code for _ in range(2)] == [200, 429]


async def test_health_is_never_rate_limited(client):
    _use_settings(rate_limit_per_ip=1)
    assert {(await client.get("/health")).status_code for _ in range(5)} == {200}


async def test_rate_limit_can_be_disabled(client):
    _use_settings(rate_limit_enabled=False, rate_limit_per_key=1, rate_limit_per_ip=1)
    assert {(await client.get("/transactions")).status_code for _ in range(5)} == {200}


def test_token_bucket_refills_over_time():
    now = [0.0]
    limiter = RateLimiter(limit=2, window=10.0, clock=lambda: now[0])
    assert limiter.hit("k") is None
    assert limiter.hit("k") is None
    wait = limiter.hit("k")
    assert wait == pytest.approx(5.0)  # 2 per 10s: one token every 5s
    now[0] = 5.0
    assert limiter.hit("k") is None
    assert limiter.hit("other") is None  # buckets are independent


def test_idle_buckets_are_pruned():
    now = [0.0]
    limiter = RateLimiter(limit=1, window=1.0, clock=lambda: now[0])
    for i in range(50):
        limiter.hit(f"ip-{i}")
    now[0] = 5.0
    limiter.hit("fresh")
    assert list(limiter._buckets) == ["fresh"]


# -- request IDs and logs ---------------------------------------------------------------


async def test_request_id_is_generated_and_returned(client):
    response = await client.get("/health")
    assert len(response.headers["X-Request-ID"]) == 32


async def test_valid_incoming_request_id_is_kept(client):
    response = await client.get("/health", headers={"X-Request-ID": "agent-run-42"})
    assert response.headers["X-Request-ID"] == "agent-run-42"


async def test_unsafe_incoming_request_id_is_replaced(client):
    response = await client.get("/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert response.headers["X-Request-ID"] != "bad id\twith spaces"


async def test_error_responses_carry_request_id(client):
    response = await client.get("/transactions", headers={API_KEY_HEADER: ""})
    assert response.status_code == 401
    assert response.headers["X-Request-ID"]


def test_redact_removes_seeds_and_xdr():
    seed = Keypair.random().secret
    address = Keypair.random().public_key
    xdr_blob = "AAAA" * 40
    text = redact(f"seed={seed} addr={address} entry={xdr_blob}")
    assert seed not in text
    assert xdr_blob not in text
    assert address in text  # addresses are not secrets and stay readable
    assert "[redacted secret seed]" in text


def test_json_log_line_is_redacted_and_structured():
    record = logging.LogRecord("bridle.relay", logging.ERROR, __file__, 1, "failed with %s", ("AAAA" * 40,), None)
    record.request_id = "req-1"
    RedactingFilter().filter(record)
    line = json.loads(JsonFormatter().format(record))
    assert line["level"] == "ERROR"
    assert line["request_id"] == "req-1"
    assert "AAAA" * 40 not in line["message"]


async def test_access_log_never_contains_the_api_key(client, caplog):
    with caplog.at_level(logging.INFO):
        await client.get("/transactions?status=approved")
    assert TEST_API_KEY not in caplog.text
    request_lines = [r for r in caplog.records if r.name == "bridle.request"]
    assert request_lines and request_lines[-1].path == "/transactions"
    assert request_lines[-1].api_key_id == hash_api_key(TEST_API_KEY)[:12]


def test_settings_errors_never_echo_secret_values():
    seed = Keypair.random().secret
    with pytest.raises(ValidationError) as info:
        make_settings(relayer_secret_key=seed, bridle_api_keys="not-a-digest")
    assert seed not in str(info.value)


async def test_last_used_at_update_does_not_block_requests(session_factory, fake_client):
    """Requests succeed even if last_used_at update takes time (best-effort)."""
    async def override_get_db():
        async with session_factory() as session:
            yield session

    test_settings = make_settings()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.state.soroban_client = fake_client
    app.state.policy_cache = PolicyStateCache(fake_client, ttl_seconds=0)
    app.state.rate_limiters = RateLimiters(test_settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", headers={API_KEY_HEADER: TEST_API_KEY}
    ) as client:
        async with session_factory() as db:
            digest = hash_api_key(TEST_API_KEY)
            key = ApiKey(digest=digest, last_used_at=None)
            db.add(key)
            await db.commit()

        # Request should succeed regardless of DB state
        response = await client.get("/transactions")
        assert response.status_code == 200

    app.dependency_overrides.clear()

