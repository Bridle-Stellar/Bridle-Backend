"""
Integration tests for the two-step relay flow (/relay/prepare then
/relay/submit) against a faked Soroban client. Signing uses real
stellar_sdk crypto (tests/conftest.py:sign_entry) against real,
correctly-shaped unsigned entries, so the actual decode/validate code in
app/routers/relay.py is exercised end to end — only the network
submission itself is faked.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from stellar_sdk import Asset, Keypair

from app.models import IdempotencyRecord
from app.routers.relay import cleanup_expired_idempotency_keys
from tests.conftest import ALLOWLISTED_DESTINATION, OTHER_DESTINATION, TEST_NETWORK_PASSPHRASE, default_policy, sign_entry
from tests.fixtures import testnet_interface as real

DEST = ALLOWLISTED_DESTINATION
OTHER = OTHER_DESTINATION
AGENT = Keypair.random()
NATIVE_CONTRACT_ID = Asset.native().contract_id(TEST_NETWORK_PASSPHRASE)

pytestmark = pytest.mark.asyncio


async def _prepare(client, destination=DEST, amount="1000000", token="native", headers=None):
    return await client.post(
        "/relay/prepare",
        json={"agent_public_key": AGENT.public_key, "destination": destination, "amount": amount, "token": token},
        headers=headers,
    )


async def _submit(client, prepared: dict, agent_public_key=None, destination=DEST, amount="1000000", token="native", headers=None):
    return await client.post(
        "/relay/submit",
        json={
            "agent_public_key": agent_public_key or AGENT.public_key,
            "destination": destination,
            "amount": amount,
            "token": token,
            "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT),
            "transfer_auth_entry_xdr": sign_entry(prepared["transfer_auth_entry_xdr"], AGENT),
        },
        headers=headers,
    )


async def test_approved_payment_end_to_end(client, fake_client):
    prepared = (await _prepare(client)).json()
    assert prepared["token"] == NATIVE_CONTRACT_ID  # "native" resolved to its Stellar Asset Contract

    response = await _submit(client, prepared)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "approved"
    assert body["payment_tx_hash"]
    assert body["contract_tx_hash"]
    assert body["spent_today"] == 1_000_000
    assert body["dry_run"] is False
    assert len(fake_client.spend_calls) == 1
    assert len(fake_client.transfer_calls) == 1

    # amount echoed back as the decimal string the client sent (exact).
    assert body["amount"] == "1000000"


async def test_prepare_rejects_by_local_precheck_before_touching_chain(client, fake_client):
    response = await _prepare(client, destination=OTHER)

    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["rejection"]["reason"] == "destination_not_allowlisted"


async def test_prepare_rejects_over_daily_cap(client, fake_client):
    fake_client.policy = default_policy(spent_today=9_500_000, daily_cap=10_000_000)

    response = await _prepare(client)

    assert response.status_code == 403
    assert response.json()["detail"]["rejection"]["reason"] == "daily_cap_exceeded"


async def test_prepare_rejects_when_kill_switch_active(client, fake_client):
    fake_client.policy = default_policy(kill_switch_active=True)

    response = await _prepare(client)

    assert response.status_code == 403
    assert response.json()["detail"]["rejection"]["reason"] == "kill_switch_active"


async def test_submit_rejects_tampered_amount(client, fake_client):
    """The signed entries commit to amount=1_000_000; claiming a different
    amount in the plaintext body must be caught, not silently accepted."""
    prepared = (await _prepare(client)).json()

    response = await _submit(client, prepared, amount="9999999")

    assert response.status_code == 400


async def test_submit_rejects_when_chain_denies_authorization(client, fake_client):
    fake_client.authorize = False
    fake_client.authorization_reason = "contract-level denial"
    prepared = (await _prepare(client)).json()

    response = await _submit(client, prepared)

    assert response.status_code == 403
    assert response.json()["detail"]["rejection"]["reason"] == "chain_authorization_denied"

    log = await client.get("/transactions")
    assert log.json()["items"][0]["rejection_reason"] == "chain_authorization_denied"


async def test_contract_rejects_spend_with_testnet_meta(client, fake_client):
    """A Rejected(ExceedsPerCallMax) check_and_record_spend result from real
    testnet metadata is logged as rejected, keeps the contract reason, never
    submits the transfer, and never adds the amount to spend totals."""
    fake_client.spend_result_meta_xdr = real.META_SPEND_REJECTED
    prepared = (await _prepare(client)).json()

    response = await _submit(client, prepared)

    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["status"] == "rejected"
    assert detail["rejection"]["reason"] == "chain_authorization_denied"
    assert "ExceedsPerCallMax" in detail["rejection"]["message"]
    assert fake_client.transfer_calls == []

    log = await client.get("/transactions")
    (tx,) = log.json()["items"]
    assert tx["status"] == "rejected"
    assert tx["rejection_reason"] == "chain_authorization_denied"
    assert "ExceedsPerCallMax" in tx["detail"]

    stats = (await client.get("/transactions/stats")).json()
    assert stats["by_destination"] == []
    assert stats["over_time"][0]["rejected_count"] == 1
    assert stats["over_time"][0]["approved_amount"] == 0

    summary = (await client.get("/transactions/summary")).json()
    assert summary["total_spent"] == 0
    assert summary["remaining"] == 10_000_000


async def test_every_attempt_is_logged_regardless_of_outcome(client, fake_client):
    await _prepare(client, destination=OTHER)  # rejected at prepare time, before any chain call

    log = await client.get("/transactions")
    assert log.json()["total"] == 1
    assert log.json()["items"][0]["status"] == "rejected"


async def test_non_integer_amount_is_a_400(client):
    response = await _prepare(client, amount="not-a-number")
    assert response.status_code == 400


# -- failure paths: simulation errors and RPC timeouts write no row -------------------


async def _rows(session_factory) -> list[Transaction]:
    from sqlalchemy import select

    async with session_factory() as session:
        return list((await session.execute(select(Transaction))).scalars())


async def test_prepare_simulation_failure_returns_distinct_code_and_writes_no_row(client, fake_client, session_factory):
    fake_client.prepare_error = SorobanCallError("check_and_record_spend simulation failed: HostError")

    response = await _prepare(client)

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["error"] == "relay_simulation_failed"
    assert "retry" in detail["message"].lower()
    assert await _rows(session_factory) == []


async def test_prepare_rpc_timeout_returns_distinct_code_and_writes_no_row(client, fake_client, session_factory):
    fake_client.prepare_delay = 0.5
    app.dependency_overrides[get_app_settings] = lambda: make_settings(request_timeout_seconds=0.05)

    response = await _prepare(client)

    assert response.status_code == 504
    detail = response.json()["detail"]
    assert detail["error"] == "relay_rpc_timeout"
    assert "retry" in detail["message"].lower()
    assert await _rows(session_factory) == []


async def test_submit_simulation_failure_returns_distinct_code_and_writes_no_row(client, fake_client, session_factory):
    prepared = (await _prepare(client)).json()
    fake_client.submit_error = SorobanCallError("check_and_record_spend simulation failed: HostError")

    response = await _submit(client, prepared)

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["error"] == "relay_simulation_failed"
    assert "retry" in detail["message"].lower()
    assert await _rows(session_factory) == []


async def test_submit_rpc_timeout_returns_distinct_code_and_writes_no_row(client, fake_client, session_factory):
    prepared = (await _prepare(client)).json()
    fake_client.submit_delay = 0.5
    app.dependency_overrides[get_app_settings] = lambda: make_settings(request_timeout_seconds=0.05)

    response = await _submit(client, prepared)

    assert response.status_code == 504
    detail = response.json()["detail"]
    assert detail["error"] == "relay_rpc_timeout"
    assert "retry" in detail["message"].lower()
    assert await _rows(session_factory) == []
    assert fake_client.transfer_calls == []


async def test_simulation_failure_and_timeout_use_distinct_error_codes(client, fake_client):
    prepared = (await _prepare(client)).json()
    fake_client.submit_error = SorobanCallError("check_and_record_spend simulation failed: HostError")
    simulation = await _submit(client, prepared)

    fake_client.submit_error = None
    fake_client.submit_delay = 0.5
    app.dependency_overrides[get_app_settings] = lambda: make_settings(request_timeout_seconds=0.05)
    timeout = await _submit(client, prepared)

    assert simulation.json()["detail"]["error"] != timeout.json()["detail"]["error"]
