"""GET /ready (readiness), GET /health (liveness), and GET /version (build info)."""

import platform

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
    contract = body["checks"]["contract"]
    assert contract["version"] == "0.2.0"
    assert contract["supported_interface"] == "bridle-policy-v1"
    assert contract["version_check"] == "ok"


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


async def test_ledger_clock_drift_over_threshold_is_503(client, fake_client):
    import time

    _use_settings(ready_ledger_clock_drift_threshold_seconds=5)

    async def stale_ledger_time():
        return int(time.time()) - 60

    fake_client.latest_ledger_close_time = stale_ledger_time
    response = await client.get("/ready")
    assert response.status_code == 503
    rpc = response.json()["checks"]["rpc"]
    assert rpc["ok"] is False
    assert rpc["ledger_clock_drift_seconds"] >= 59
    assert rpc["ledger_clock_drift_threshold_seconds"] == 5


async def test_ledger_clock_drift_within_threshold_is_reported(client, fake_client):
    _use_settings(ready_ledger_clock_drift_threshold_seconds=30)
    response = await client.get("/ready")
    assert response.status_code == 200
    rpc = response.json()["checks"]["rpc"]
    assert rpc["ok"] is True
    assert abs(rpc["ledger_clock_drift_seconds"]) <= 1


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
    for path in ("/health", "/ready", "/version"):
        statuses = {(await client.get(path, headers={"X-API-Key": ""})).status_code for _ in range(3)}
        assert statuses == {200}


async def test_contract_version_mismatch_warns_by_default(client, fake_client, caplog):
    _use_settings(expected_contract_version="0.2.0", contract_version_mismatch_action="warn")
    fake_client.contract_version = "0.1.0"
    with caplog.at_level("WARNING", logger="bridle.health"):
        response = await client.get("/ready")
    assert response.status_code == 200
    contract = response.json()["checks"]["contract"]
    assert contract["ok"] is True
    assert contract["version"] == "0.1.0"
    assert contract["supported_interface"] == "bridle-policy-v1"
    assert contract["version_check"] == "mismatch"
    assert "0.1.0" in contract["warning"]
    assert "0.2.0" in contract["warning"]
    assert any("mismatch" in rec.message.lower() for rec in caplog.records)


async def test_contract_version_mismatch_fails_when_configured(client, fake_client):
    _use_settings(expected_contract_version="0.2.0", contract_version_mismatch_action="fail")
    fake_client.contract_version = "0.3.0"
    response = await client.get("/ready")
    assert response.status_code == 503
    contract = response.json()["checks"]["contract"]
    assert contract["ok"] is False
    assert contract["version"] == "0.3.0"
    assert contract["version_check"] == "mismatch"
    assert "0.3.0" in contract["error"]


async def test_contract_interface_mismatch_fails_when_configured(client, fake_client):
    _use_settings(
        expected_contract_version="0.2.0",
        expected_contract_interface="bridle-policy-v2",
        contract_version_mismatch_action="fail",
    )
    fake_client.contract_interface = "bridle-policy-v1"
    response = await client.get("/ready")
    assert response.status_code == 503
    contract = response.json()["checks"]["contract"]
    assert contract["ok"] is False
    assert contract["version_check"] == "mismatch"
    assert "supported_interface" in contract["error"]


async def test_contract_version_unavailable_warns_or_fails(client, fake_client, caplog):
    from app.services.soroban_client import SorobanCallError

    fake_client.version_error = SorobanCallError("version simulation failed: MissingValue")

    _use_settings(contract_version_mismatch_action="warn")
    with caplog.at_level("WARNING", logger="bridle.health"):
        response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["contract"]["version_check"] == "unavailable"
    assert any("unavailable" in rec.message.lower() for rec in caplog.records)

    _use_settings(contract_version_mismatch_action="fail")
    response = await client.get("/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["contract"]["ok"] is False
    assert response.json()["checks"]["contract"]["version_check"] == "unavailable"


async def test_soroban_client_reads_version_and_supported_interface_via_fake_rpc():
    from types import SimpleNamespace

    from stellar_sdk import scval

    from app.services.soroban_client import SorobanCallError, SorobanContractClient

    settings = make_settings()
    soroban_client = SorobanContractClient(settings)

    class FakeRpcServer:
        def __init__(self, responses: dict[str, object]):
            self._responses = responses

        async def simulate_transaction(self, tx):
            op = tx.transaction.operations[0]
            fn = op.host_function.invoke_contract.function_name.sc_symbol.decode()
            val = self._responses[fn]
            if isinstance(val, Exception):
                return SimpleNamespace(error=str(val), results=None)
            return SimpleNamespace(error=None, results=[SimpleNamespace(xdr=val.to_xdr())])

    soroban_client._server = FakeRpcServer(  # type: ignore[assignment]
        {
            "version": scval.to_string("0.2.0"),
            "supported_interface": scval.to_symbol("bridle-policy-v1"),
        }
    )
    assert await soroban_client.get_contract_version() == "0.2.0"
    assert await soroban_client.get_supported_interface() == "bridle-policy-v1"

    soroban_client._server = FakeRpcServer({"supported_interface": scval.to_uint32(2)})  # type: ignore[assignment]
    assert await soroban_client.get_supported_interface() == "2"

    soroban_client._server = FakeRpcServer(  # type: ignore[assignment]
        {
            "version": scval.to_bool(True),
            "supported_interface": scval.to_bool(False),
        }
    )
    with pytest.raises(SorobanCallError):
        await soroban_client.get_contract_version()
    with pytest.raises(SorobanCallError):
        await soroban_client.get_supported_interface()


async def test_startup_lifespan_checks_contract_version(monkeypatch, fake_client, caplog):
    from app import main as main_mod

    async def noop_init_db():
        pass

    monkeypatch.setattr(main_mod, "init_db", noop_init_db)
    monkeypatch.setattr(main_mod, "SorobanContractClient", lambda _settings: fake_client)

    fake_client.contract_version = "0.1.0"
    warn_settings = make_settings(sync_worker_enabled=False, contract_version_mismatch_action="warn")
    monkeypatch.setattr(main_mod, "get_settings", lambda: warn_settings)
    with caplog.at_level("WARNING", logger="bridle.health"):
        async with main_mod.lifespan(app):
            assert app.state.contract_version_check["version_check"] == "mismatch"
    assert any("mismatch" in rec.message.lower() for rec in caplog.records)

    fail_settings = make_settings(sync_worker_enabled=False, contract_version_mismatch_action="fail")
    monkeypatch.setattr(main_mod, "get_settings", lambda: fail_settings)
    with pytest.raises(RuntimeError, match="mismatch"):
        async with main_mod.lifespan(app):
            pass
