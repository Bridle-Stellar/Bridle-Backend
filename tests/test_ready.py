"""GET /ready (readiness) and GET /health (liveness)."""

import pytest

from app.database import get_db
from app.deps import get_app_settings
from app.main import app
from tests.conftest import make_settings


@pytest.fixture(autouse=True)
def _no_ready_cache():
    app.state.ready_cache = None
    yield
    app.state.ready_cache = None


def _use_settings(**overrides):
    settings = make_settings(ready_cache_seconds=0, **overrides)
    app.dependency_overrides[get_app_settings] = lambda: settings


async def test_ready_when_every_check_passes(client):
    _use_settings()
    response = await client.get("/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert set(body["checks"]) == {"database", "rpc", "contract"}
    assert all(c["ok"] for c in body["checks"].values())
    # Pending Bridle Contract v0.2's version(); reported, not hidden.
    assert body["checks"]["contract"]["version_check"] == "unavailable"


async def test_rpc_down_is_503(client, fake_client):
    _use_settings()
    fake_client.rpc_error = ConnectionError("connection refused to 10.0.0.5:8000")
    response = await client.get("/ready")
    assert response.status_code == 503
    rpc = response.json()["checks"]["rpc"]
    assert rpc == {"ok": False, "error": "ConnectionError"}  # details are logged, not served


async def test_rpc_on_another_network_is_503(client, fake_client):
    _use_settings()
    fake_client.rpc_passphrase = "Public Global Stellar Network ; September 2015"
    response = await client.get("/ready")
    assert response.status_code == 503
    assert "Public Global" in response.json()["checks"]["rpc"]["error"]


@pytest.mark.parametrize(("contract_id", "message"), [("", "not set"), ("CNOTAREALCONTRACT", "not a valid")])
async def test_bad_contract_config_is_503(client, contract_id, message):
    _use_settings(bridle_contract_id=contract_id)
    response = await client.get("/ready")
    assert response.status_code == 503
    assert message in response.json()["checks"]["contract"]["error"]


async def test_database_down_is_503(client):
    """A down database fails at the first query, which is inside the check."""
    _use_settings()

    class BrokenSession:
        async def execute(self, *args, **kwargs):
            raise OSError("unable to open database file")

    async def broken_db():
        yield BrokenSession()

    app.dependency_overrides[get_db] = broken_db
    response = await client.get("/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["database"] == {"ok": False, "error": "OSError"}


async def test_database_check_uses_no_raw_text(client, monkeypatch):
    """The database check must not construct its liveness query with sqlalchemy.text().
    It should use an ORM expression (select(literal(1))) so SQLAlchemy handles
    quoting and there is no string interpolation path at all."""
    import sqlalchemy

    _use_settings()
    text_calls: list[str] = []
    original_text = sqlalchemy.text

    def spy_text(query: str):
        text_calls.append(query)
        return original_text(query)

    monkeypatch.setattr(sqlalchemy, "text", spy_text)
    # Also patch wherever health.py imported it from (the module's own namespace)
    import app.routers.health as health_module

    monkeypatch.setattr(health_module, "text", spy_text, raising=False)

    response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["database"]["ok"] is True
    assert text_calls == [], f"database check called sqlalchemy.text() with: {text_calls}"


async def test_slow_check_times_out(client, fake_client):
    import asyncio

    _use_settings(ready_check_timeout_seconds=0.05)

    async def slow():
        await asyncio.sleep(1)
        return "x"

    fake_client.rpc_network_passphrase = slow
    response = await client.get("/ready")
    assert response.status_code == 503
    assert "Timed out" in response.json()["checks"]["rpc"]["error"]


async def test_result_is_cached_briefly(client, fake_client):
    settings = make_settings(ready_cache_seconds=60)
    app.dependency_overrides[get_app_settings] = lambda: settings
    assert (await client.get("/ready")).status_code == 200
    fake_client.rpc_error = ConnectionError("down")
    assert (await client.get("/ready")).status_code == 200  # served from the cache


async def test_probes_need_no_key_and_are_not_rate_limited(client):
    _use_settings(rate_limit_per_ip=1)
    from app.security import RateLimiters

    app.state.rate_limiters = RateLimiters(make_settings(rate_limit_per_ip=1))
    for path in ("/health", "/ready"):
        statuses = {(await client.get(path, headers={"X-API-Key": ""})).status_code for _ in range(3)}
        assert statuses == {200}
