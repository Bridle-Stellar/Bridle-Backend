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
    assert len(fake_client.spend_calls) == 1
    assert len(fake_client.transfer_calls) == 1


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


async def test_every_attempt_is_logged_regardless_of_outcome(client, fake_client):
    await _prepare(client, destination=OTHER)  # rejected at prepare time, before any chain call

    log = await client.get("/transactions")
    assert log.json()["total"] == 1
    assert log.json()["items"][0]["status"] == "rejected"


async def test_non_integer_amount_is_a_400(client):
    response = await _prepare(client, amount="not-a-number")
    assert response.status_code == 400


async def test_submit_idempotency_returns_same_response_without_resubmitting(client, fake_client):
    prepared = (await _prepare(client)).json()
    headers = {"Idempotency-Key": "idem-submit-1"}

    first = await _submit(client, prepared, headers=headers)
    second = await _submit(client, prepared, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(fake_client.spend_calls) == 1
    assert len(fake_client.transfer_calls) == 1


async def test_prepare_idempotency_returns_same_response(client, fake_client):
    headers = {"Idempotency-Key": "idem-prepare-1"}

    first = await _prepare(client, headers=headers)
    second = await _prepare(client, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()


async def test_idempotency_different_body_returns_409(client, fake_client):
    headers = {"Idempotency-Key": "idem-conflict-1"}

    first = await _prepare(client, amount="1000000", headers=headers)
    assert first.status_code == 200

    second = await _prepare(client, amount="2000000", headers=headers)
    assert second.status_code == 409


async def test_idempotency_stores_policy_rejection(client, fake_client):
    headers = {"Idempotency-Key": "idem-reject-1"}

    first = await _prepare(client, destination=OTHER, headers=headers)
    second = await _prepare(client, destination=OTHER, headers=headers)

    assert first.status_code == 403
    assert second.status_code == 403
    assert second.json() == first.json()

    log = await client.get("/transactions")
    assert log.json()["total"] == 1


async def test_idempotency_key_too_long_returns_400(client):
    response = await _prepare(client, headers={"Idempotency-Key": "k" * 256})
    assert response.status_code == 400


async def test_expired_idempotency_keys_are_cleaned_up(client, fake_client, session_factory):
    headers = {"Idempotency-Key": "idem-expire-1"}
    first = await _prepare(client, headers=headers)
    assert first.status_code == 200

    # Backdate expiration so the record is expired.
    async with session_factory() as session:
        record = await session.get(IdempotencyRecord, ("idem-expire-1", "/relay/prepare"))
        assert record is not None
        record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await session.commit()

        removed = await cleanup_expired_idempotency_keys(session)
        assert removed == 1

        remaining = (await session.execute(select(IdempotencyRecord))).scalars().all()
        assert remaining == []

    # Same key can now be reused with a different body since the old entry expired.
    reused = await _prepare(client, amount="2000000", headers=headers)
    assert reused.status_code == 200
