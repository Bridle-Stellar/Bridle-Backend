"""Tests for BridleAsyncClient: parity with BridleClient, context manager
reuse, verification before signing, error mapping, and x402 fetch."""

from __future__ import annotations

import json

import httpx
import pytest
from sdk_helpers import TEST_NETWORK_PASSPHRASE, TEST_VALID_UNTIL_LEDGER, build_payment_transaction, build_unsigned_entry
from stellar_sdk import Asset, Keypair, scval

import bridle_sdk.client as client_module
from bridle_sdk import (
    BridleAsyncClient,
    BridleAuthError,
    BridleClient,
    BridleRateLimited,
    BridleRejected,
    BridleUpstreamError,
    BridleVerificationError,
    x402,
)

CONTRACT_ID = "CAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD2KM"
DEST = Keypair.random().public_key
NATIVE_CONTRACT = Asset.native().contract_id(TEST_NETWORK_PASSPHRASE)


def _prepare_payload(agent_pub: str, dest: str, amount: int) -> dict:
    spend_xdr = build_unsigned_entry(
        CONTRACT_ID,
        "check_and_record_spend",
        [scval.to_address(agent_pub), scval.to_address(dest), scval.to_address(NATIVE_CONTRACT), scval.to_int128(amount)],
        authorizer=agent_pub,
    )
    transfer_xdr = build_unsigned_entry(
        NATIVE_CONTRACT,
        "transfer",
        [scval.to_address(agent_pub), scval.to_address(dest), scval.to_int128(amount)],
        authorizer=agent_pub,
    )
    return {
        "destination": dest,
        "amount": str(amount),
        "token": NATIVE_CONTRACT,
        "network_passphrase": TEST_NETWORK_PASSPHRASE,
        "spend_auth_entry_xdr": spend_xdr,
        "spend_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
        "transfer_auth_entry_xdr": transfer_xdr,
        "transfer_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
    }


def _patch_async_client(monkeypatch, handler) -> tuple[list[httpx.Request], list[int]]:
    seen: list[httpx.Request] = []
    created: list[int] = [0]
    real = httpx.AsyncClient

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    def factory(**kw):
        created[0] += 1
        return real(transport=httpx.MockTransport(record), **kw)

    monkeypatch.setattr(client_module.httpx, "AsyncClient", factory)
    return seen, created


def test_async_client_mirrors_sync_public_api():
    sync_client = BridleClient("http://relay.test", Keypair.random().secret, api_key="k")
    async_client = BridleAsyncClient("http://relay.test", Keypair.random().secret, api_key="k")

    assert async_client.relay_url == sync_client.relay_url
    assert async_client.api_key == sync_client.api_key
    for attr in ("pay", "fetch", "relay_url", "api_key"):
        assert hasattr(async_client, attr)


async def test_async_client_pay_succeeds_and_reuses_context_session(monkeypatch):
    agent = Keypair.random()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/relay/prepare":
            return httpx.Response(200, json=_prepare_payload(agent.public_key, DEST, 1000))
        if request.url.path == "/relay/submit":
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "status": "approved",
                    "transaction_id": "tx-1",
                    "destination": body["destination"],
                    "amount": body["amount"],
                    "token": body["token"],
                    "payment_tx_hash": "payhash",
                    "contract_tx_hash": "conhash",
                },
            )
        return httpx.Response(404)

    seen, created = _patch_async_client(monkeypatch, handler)
    async with BridleAsyncClient(
        relay_url="http://relay.test",
        agent_secret_key=agent.secret,
        contract_id=CONTRACT_ID,
        network_passphrase=TEST_NETWORK_PASSPHRASE,
        api_key="k-123",
    ) as client:
        res1 = await client.pay(DEST, "1000")
        res2 = await client.pay(DEST, "1000")

    assert res1.status == "approved"
    assert res1.payment_tx_hash == "payhash"
    assert res2.transaction_id == "tx-1"
    assert created[0] == 1  # single AsyncClient reused across both calls
    assert all(req.headers["X-API-Key"] == "k-123" for req in seen)


async def test_async_client_pay_without_context_manager_and_error_mapping(monkeypatch):
    agent = Keypair.random()
    next_response = httpx.Response(401)
    _patch_async_client(monkeypatch, lambda r: next_response)

    client = BridleAsyncClient("http://relay.test", agent.secret, api_key="bad")
    with pytest.raises(BridleAuthError):
        await client.pay(DEST, "10")

    next_response = httpx.Response(429, headers={"Retry-After": "3"})
    with pytest.raises(BridleRateLimited) as rate_err:
        await client.pay(DEST, "10")
    assert rate_err.value.retry_after == 3.0

    rejected = {"detail": {"status": "rejected", "transaction_id": "t2", "rejection": {"reason": "daily_cap_exceeded", "message": "cap"}}}
    next_response = httpx.Response(403, json=rejected)
    with pytest.raises(BridleRejected) as rej_err:
        await client.pay(DEST, "10")
    assert rej_err.value.reason == "daily_cap_exceeded"

    next_response = httpx.Response(502, text="bad gateway")
    with pytest.raises(BridleUpstreamError):
        await client.pay(DEST, "10")


async def test_async_client_refuses_tampered_prepare_response(monkeypatch):
    agent = Keypair.random()
    attacker = Keypair.random().public_key

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/relay/prepare":
            return httpx.Response(200, json=_prepare_payload(agent.public_key, attacker, 1000))
        raise AssertionError("submit must not be called when verification fails")

    seen, _ = _patch_async_client(monkeypatch, handler)
    client = BridleAsyncClient("http://relay.test", agent.secret, contract_id=CONTRACT_ID, network_passphrase=TEST_NETWORK_PASSPHRASE)
    with pytest.raises(BridleVerificationError):
        await client.pay(DEST, "1000")
    assert len(seen) == 1


async def test_async_client_fetch_x402_flow(monkeypatch):
    agent = Keypair.random()
    asset = NATIVE_CONTRACT
    requirement = {
        "scheme": "exact",
        "network": "stellar:testnet",
        "amount": "500",
        "asset": asset,
        "payTo": DEST,
        "maxTimeoutSeconds": 60,
        "extra": {"areFeesSponsored": True},
    }
    required_header = x402.b64_json_encode({"x402Version": 2, "accepts": [requirement]})
    tx_xdr, auth_xdr = build_payment_transaction(asset, agent.public_key, DEST, 500)
    spend_xdr = build_unsigned_entry(
        CONTRACT_ID,
        "check_and_record_spend",
        [scval.to_address(agent.public_key), scval.to_address(DEST), scval.to_address(asset), scval.to_int128(500)],
        authorizer=agent.public_key,
    )

    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls
        if request.url.host == "api.test":
            assert "X-API-Key" not in request.headers
            api_calls += 1
            if api_calls == 1:
                return httpx.Response(402, headers={x402.HEADER_PAYMENT_REQUIRED: required_header})
            assert x402.HEADER_PAYMENT_SIGNATURE in request.headers
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/relay/x402/prepare":
            return httpx.Response(
                200,
                json={
                    "network_passphrase": TEST_NETWORK_PASSPHRASE,
                    "spend_auth_entry_xdr": spend_xdr,
                    "spend_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
                    "payment_transaction_xdr": tx_xdr,
                    "payment_auth_entry_xdr": auth_xdr,
                    "payment_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
                },
            )
        if request.url.path == "/relay/x402/authorize":
            return httpx.Response(200, json={"status": "approved", "transaction_id": "x402-tx-1", "contract_tx_hash": "chash"})
        return httpx.Response(404)

    _patch_async_client(monkeypatch, handler)
    async with BridleAsyncClient(
        relay_url="http://relay.test",
        agent_secret_key=agent.secret,
        contract_id=CONTRACT_ID,
        network_passphrase=TEST_NETWORK_PASSPHRASE,
        api_key="k-123",
    ) as client:
        result = await client.fetch("http://api.test/resource", max_amount=1000)

    assert result.response.status_code == 200
    assert result.payment is not None
    assert result.payment.transaction_id == "x402-tx-1"
