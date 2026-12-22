"""
API key auth, rate limiting, request IDs and log redaction (app/security.py,
app/logging_config.py).
"""

import json
import logging

import pytest
from pydantic import ValidationError
from stellar_sdk import Keypair

from app.deps import get_app_settings
from app.logging_config import JsonFormatter, RedactingFilter, redact
from app.main import app
from app.security import API_KEY_HEADER, RateLimiter, RateLimiters, hash_api_key, match_api_key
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


# -- scope enforcement ----------------------------------------------------------------

RELAY_KEY = "relay-key-" + "a" * 20
READ_KEY = "read-key-" + "b" * 21
ADMIN_KEY = "admin-key-" + "c" * 20


def _scoped_settings(**extra):
    relay_digest = hash_api_key(RELAY_KEY)
    read_digest = hash_api_key(READ_KEY)
    admin_digest = hash_api_key(ADMIN_KEY)
    keys = f"{relay_digest},{read_digest},{admin_digest}"
    scopes = f"{relay_digest}:relay,{read_digest}:read,{admin_digest}:admin"
    return make_settings(bridle_api_keys=keys, bridle_api_key_scopes=scopes, **extra)


def _use_scoped_settings(**extra):
    settings = _scoped_settings(**extra)
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.state.rate_limiters = RateLimiters(settings)
    return settings


@pytest.mark.parametrize(
    ("key", "path", "method", "expected_status"),
    [
        # relay key: can call relay routes
        (RELAY_KEY, "/relay/prepare", "POST", 422),  # 422 = missing body, auth passed
        (RELAY_KEY, "/transactions", "GET", 200),
        (RELAY_KEY, "/metrics", "GET", 200),
        # read key: cannot call relay routes
        (READ_KEY, "/relay/prepare", "POST", 403),
        (READ_KEY, "/transactions", "GET", 200),
        (READ_KEY, "/metrics", "GET", 200),
        # admin key: can call everything
        (ADMIN_KEY, "/relay/prepare", "POST", 422),
        (ADMIN_KEY, "/transactions", "GET", 200),
        (ADMIN_KEY, "/metrics", "GET", 200),
    ],
)
async def test_scope_enforcement(client, method, path, key, expected_status):
    _use_scoped_settings()
    response = await client.request(method, path, headers={API_KEY_HEADER: key}, json={})
    assert response.status_code == expected_status


async def test_scope_error_returns_403_with_structured_body(client):
    _use_scoped_settings()
    response = await client.post("/relay/prepare", headers={API_KEY_HEADER: READ_KEY}, json={})
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["error"] == "forbidden"
    assert "relay" in detail["message"]
    assert "read" in detail["message"]


async def test_default_scope_is_read(client):
    """A key with no entry in BRIDLE_API_KEY_SCOPES gets read scope (least privilege)."""
    plain_key = "plain-key-no-scope-" + "x" * 10
    settings = make_settings(bridle_api_keys=hash_api_key(plain_key))
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.state.rate_limiters = RateLimiters(settings)

    # read routes pass
    assert (await client.get("/transactions", headers={API_KEY_HEADER: plain_key})).status_code == 200
    # relay routes are denied
    response = await client.post("/relay/prepare", headers={API_KEY_HEADER: plain_key}, json={})
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "forbidden"


async def test_auth_disabled_bypasses_scope_checks(client):
    """When auth is disabled every route is reachable regardless of scope."""
    settings = make_settings(bridle_auth_disabled=True, bridle_env="development")
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.state.rate_limiters = RateLimiters(settings)
    response = await client.post("/relay/prepare", headers={API_KEY_HEADER: ""}, json={})
    # 422 = missing required body fields; means auth + scope check passed
    assert response.status_code == 422


def test_key_scope_satisfies_ordering():
    from app.security import KeyScope

    assert KeyScope.READ.satisfies(KeyScope.READ)
    assert not KeyScope.READ.satisfies(KeyScope.RELAY)
    assert not KeyScope.READ.satisfies(KeyScope.ADMIN)

    assert KeyScope.RELAY.satisfies(KeyScope.READ)
    assert KeyScope.RELAY.satisfies(KeyScope.RELAY)
    assert not KeyScope.RELAY.satisfies(KeyScope.ADMIN)

    assert KeyScope.ADMIN.satisfies(KeyScope.READ)
    assert KeyScope.ADMIN.satisfies(KeyScope.RELAY)
    assert KeyScope.ADMIN.satisfies(KeyScope.ADMIN)


def test_invalid_scope_in_config_raises():
    relay_digest = hash_api_key(RELAY_KEY)
    with pytest.raises(ValidationError, match="scope must be one of"):
        make_settings(
            bridle_api_keys=relay_digest,
            bridle_api_key_scopes=f"{relay_digest}:superuser",
        )


def test_invalid_digest_in_scope_config_raises():
    with pytest.raises(ValidationError, match="64-character"):
        make_settings(
            bridle_api_keys=hash_api_key(RELAY_KEY),
            bridle_api_key_scopes="not-a-digest:relay",
        )
