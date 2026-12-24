"""
/relay/x402/prepare and /relay/x402/authorize (app/routers/x402.py), and
BridleClient.fetch() end to end through the real app with a mocked paid API.
"""

import base64
import json

import httpx
import pytest
from stellar_sdk import Keypair
from stellar_sdk.strkey import StrKey

from app.main import app
from app.models import PaymentStatus, Transaction
from app.routers.x402 import X402_DETAIL, sanitize_resource_url
from bridle_sdk import BridleClient, BridleRejected
from tests.conftest import ALLOWLISTED_DESTINATION, OTHER_DESTINATION, TEST_API_KEY, TEST_CONTRACT_ID, TEST_NETWORK_PASSPHRASE, sign_entry

AGENT = Keypair.random()
ASSET = StrKey.encode_contract(b"\x09" * 32)


def _body(pay_to=ALLOWLISTED_DESTINATION, amount="1000", asset=ASSET, resource=None) -> dict:
    body = {"agent_public_key": AGENT.public_key, "pay_to": pay_to, "amount": amount, "asset": asset, "max_timeout_seconds": 60}
    if resource is not None:
        body["resource"] = resource
    return body


async def _rows(session_factory) -> list[Transaction]:
    from sqlalchemy import select

    async with session_factory() as s:
        return list((await s.execute(select(Transaction))).scalars())


async def test_prepare_returns_spend_entry_and_payment_transaction(client):
    response = await client.post("/relay/x402/prepare", json=_body())
    assert response.status_code == 200
    body = response.json()
    assert body["network_passphrase"] == TEST_NETWORK_PASSPHRASE
    assert {"spend_auth_entry_xdr", "payment_transaction_xdr", "payment_auth_entry_xdr", "payment_valid_until_ledger"} <= set(body)


async def test_prepare_rejects_off_allowlist_and_logs_it(client, session_factory):
    response = await client.post("/relay/x402/prepare", json=_body(pay_to=OTHER_DESTINATION))
    assert response.status_code == 403
    assert response.json()["detail"]["rejection"]["reason"] == "destination_not_allowlisted"
    (row,) = await _rows(session_factory)
    assert row.status == PaymentStatus.REJECTED


async def test_asset_must_be_a_contract(client):
    response = await client.post("/relay/x402/prepare", json=_body(asset=Keypair.random().public_key))
    assert response.status_code == 400


async def test_x402_routes_require_an_api_key(client):
    assert (await client.post("/relay/x402/prepare", json=_body(), headers={"X-API-Key": ""})).status_code == 401
    assert (await client.post("/relay/x402/authorize", json={}, headers={"X-API-Key": ""})).status_code == 401
    assert (await client.post("/relay/x402/settlement", json={}, headers={"X-API-Key": ""})).status_code == 401


async def _approve(client) -> str:
    prepared = (await client.post("/relay/x402/prepare", json=_body())).json()
    response = await client.post(
        "/relay/x402/authorize", json={**_body(), "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT)}
    )
    assert response.status_code == 200
    return response.json()["transaction_id"]


async def test_authorize_records_the_spend_without_moving_funds(client, fake_client, session_factory):
    prepared = (await client.post("/relay/x402/prepare", json=_body())).json()
    response = await client.post(
        "/relay/x402/authorize", json={**_body(), "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT)}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "approved"
    assert response.json()["settlement_tx_hash"] is None
    assert len(fake_client.spend_calls) == 1
    assert fake_client.transfer_calls == []  # the facilitator settles x402 payments, not this relay
    (row,) = await _rows(session_factory)
    assert row.status == PaymentStatus.APPROVED and row.detail == X402_DETAIL and row.payment_tx_hash is None
    assert row.settlement_tx_hash is None


async def test_authorize_accepts_an_optional_settlement_tx_hash(client, session_factory):
    prepared = (await client.post("/relay/x402/prepare", json=_body())).json()
    response = await client.post(
        "/relay/x402/authorize",
        json={
            **_body(),
            "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT),
            "settlement_tx_hash": "AB" * 32,
        },
    )
    assert response.status_code == 200
    assert response.json()["settlement_tx_hash"] == "ab" * 32
    (row,) = await _rows(session_factory)
    assert row.settlement_tx_hash == "ab" * 32


async def test_authorize_rejects_a_malformed_settlement_tx_hash(client, fake_client):
    prepared = (await client.post("/relay/x402/prepare", json=_body())).json()
    response = await client.post(
        "/relay/x402/authorize",
        json={
            **_body(),
            "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT),
            "settlement_tx_hash": "not-a-hash",
        },
    )
    assert response.status_code == 400
    assert fake_client.spend_calls == []


async def test_settlement_endpoint_stores_hash_and_exposes_it(client, session_factory):
    tx_id = await _approve(client)
    response = await client.post("/relay/x402/settlement", json={"transaction_id": tx_id, "settlement_tx_hash": "EF" * 32})
    assert response.status_code == 200
    assert response.json()["id"] == tx_id
    assert response.json()["settlement_tx_hash"] == "ef" * 32

    (row,) = await _rows(session_factory)
    assert row.settlement_tx_hash == "ef" * 32

    single = (await client.get(f"/transactions/{tx_id}")).json()
    assert single["settlement_tx_hash"] == "ef" * 32
    listed = (await client.get("/transactions")).json()
    assert listed["items"][0]["settlement_tx_hash"] == "ef" * 32


async def test_settlement_endpoint_validates_hash_format(client):
    tx_id = await _approve(client)
    response = await client.post("/relay/x402/settlement", json={"transaction_id": tx_id, "settlement_tx_hash": "abc"})
    assert response.status_code == 400


async def test_settlement_endpoint_unknown_transaction(client):
    response = await client.post("/relay/x402/settlement", json={"transaction_id": "missing", "settlement_tx_hash": "ef" * 32})
    assert response.status_code == 404


async def test_settlement_endpoint_refuses_a_rejected_transaction(client, session_factory):
    response = await client.post("/relay/x402/prepare", json=_body(pay_to=OTHER_DESTINATION))
    assert response.status_code == 403
    (row,) = await _rows(session_factory)
    response = await client.post("/relay/x402/settlement", json={"transaction_id": row.id, "settlement_tx_hash": "ef" * 32})
    assert response.status_code == 400


async def test_settlement_endpoint_is_idempotent_and_refuses_conflicts(client):
    tx_id = await _approve(client)
    first = await client.post("/relay/x402/settlement", json={"transaction_id": tx_id, "settlement_tx_hash": "ef" * 32})
    assert first.status_code == 200
    same = await client.post("/relay/x402/settlement", json={"transaction_id": tx_id, "settlement_tx_hash": "EF" * 32})
    assert same.status_code == 200
    conflict = await client.post("/relay/x402/settlement", json={"transaction_id": tx_id, "settlement_tx_hash": "aa" * 32})
    assert conflict.status_code == 409


async def test_authorize_reports_a_chain_rejection(client, fake_client):
    fake_client.authorize = False
    fake_client.authorization_reason = "DailyCapExceeded"
    prepared = (await client.post("/relay/x402/prepare", json=_body())).json()
    response = await client.post(
        "/relay/x402/authorize", json={**_body(), "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT)}
    )
    assert response.status_code == 403
    assert response.json()["detail"]["rejection"]["reason"] == "chain_authorization_denied"


async def test_authorize_refuses_an_entry_for_a_different_payment(client, fake_client):
    prepared = (await client.post("/relay/x402/prepare", json=_body(amount="1000"))).json()
    response = await client.post(
        "/relay/x402/authorize", json={**_body(amount="5"), "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT)}
    )
    assert response.status_code == 400
    assert fake_client.spend_calls == []


@pytest.mark.parametrize(
    ("path", "payload", "field"),
    [
        ("prepare", {**_body(), "amount": "not-an-integer"}, "amount"),
        ("prepare", {**_body(), "amount": "-1"}, "amount"),
        ("prepare", {**_body(), "amount": "1" * 79}, "amount"),
        ("prepare", {**_body(), "resource": "not-a-url"}, "resource"),
        ("prepare", {**_body(), "resource": "https://example.com/" + "x" * 2049}, "resource"),
        ("authorize", {**_body(), "amount": "not-an-integer", "spend_auth_entry_xdr": "invalid"}, "amount"),
        ("authorize", {**_body(), "resource": "not-a-url", "spend_auth_entry_xdr": "invalid"}, "resource"),
    ],
)
async def test_x402_routes_reject_malformed_and_oversized_inputs(client, path, payload, field):
    response = await client.post(f"/relay/x402/{path}", json=payload)
    assert response.status_code == 422
    assert any(field in error["loc"] for error in response.json()["detail"])


async def test_authorize_rejects_payment_without_prior_prepare(client, fake_client):
    payload = _body()
    prepared_entry = await fake_client.prepare_check_and_record_spend(
        AGENT.public_key,
        payload["pay_to"],
        payload["asset"],
        int(payload["amount"]),
    )
    response = await client.post(
        "/relay/x402/authorize",
        json={**payload, "spend_auth_entry_xdr": sign_entry(prepared_entry.entry_xdr, AGENT)},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "x402 payment was not prepared by the relay."
    assert fake_client.spend_calls == []


# -- end to end: SDK -> real app (relay) + mocked paid API ---------------------------------------


class _Router(httpx.AsyncBaseTransport):
    """Relay host goes to the real app; the paid API is a small x402 server mock."""

    def __init__(self, paid_handler):
        self.relay = httpx.ASGITransport(app=app)
        self.paid = httpx.MockTransport(paid_handler)
        self.paid_requests: list[httpx.Request] = []

    async def handle_async_request(self, request):
        if request.url.host == "test":
            return await self.relay.handle_async_request(request)
        self.paid_requests.append(request)
        return await self.paid.handle_async_request(request)


def _paid_api(pay_to: str):
    requirement = {
        "scheme": "exact",
        "network": "stellar:testnet",
        "amount": "1000",
        "asset": ASSET,
        "payTo": pay_to,
        "maxTimeoutSeconds": 60,
        "extra": {"areFeesSponsored": True},
    }
    required = {"x402Version": 2, "resource": {"url": "https://paid.example/x"}, "accepts": [requirement]}

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            settled = {"success": True, "transaction": "ef" * 32, "network": "stellar:testnet", "payer": AGENT.public_key}
            return httpx.Response(
                200, json={"ok": True}, headers={"PAYMENT-RESPONSE": base64.b64encode(json.dumps(settled).encode()).decode()}
            )
        return httpx.Response(402, headers={"PAYMENT-REQUIRED": base64.b64encode(json.dumps(required).encode()).decode()})

    return handler


@pytest.fixture
def routed(monkeypatch):
    def install(pay_to):
        router = _Router(_paid_api(pay_to))
        real = httpx.AsyncClient
        monkeypatch.setattr("bridle_sdk.client.httpx.AsyncClient", lambda **kw: real(transport=router, **kw))
        return router

    return install


def _sdk() -> BridleClient:
    return BridleClient(
        relay_url="http://test", agent_secret_key=AGENT.secret, api_key=TEST_API_KEY,
        contract_id=TEST_CONTRACT_ID, network_passphrase=TEST_NETWORK_PASSPHRASE,
    )  # fmt: skip


async def test_fetch_end_to_end_approved(client, fake_client, session_factory, routed):
    router = routed(ALLOWLISTED_DESTINATION)
    result = await _sdk().fetch_async("https://paid.example/x")
    assert result.response.json() == {"ok": True}
    assert result.payment.settlement["success"] is True
    assert result.payment.settlement_tx_hash == "ef" * 32
    assert len(fake_client.spend_calls) == 1
    assert [("PAYMENT-SIGNATURE" in r.headers) for r in router.paid_requests] == [False, True]
    (row,) = await _rows(session_factory)
    assert row.settlement_tx_hash == "ef" * 32


async def test_fetch_end_to_end_rejected_never_pays(client, fake_client, routed):
    router = routed(OTHER_DESTINATION)  # not on the allowlist
    with pytest.raises(BridleRejected) as info:
        await _sdk().fetch_async("https://paid.example/x")
    assert info.value.reason == "destination_not_allowlisted"
    assert fake_client.spend_calls == []
    assert len(router.paid_requests) == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("   ", None),
        ("https://paid.example/x", "https://paid.example/x"),
        ("https://paid.example/x?page=2&format=json", "https://paid.example/x?page=2&format=json"),
        ("https://paid.example/x?token=secret123", "https://paid.example/x"),
        ("https://paid.example/x?page=2&api_key=sk-123&access_token=abc&sig=xyz", "https://paid.example/x?page=2"),
        ("https://user:pass@paid.example:8443/x?auth=1#access_token=frag", "https://paid.example:8443/x"),
    ],
)
def test_sanitize_resource_url(raw, expected):
    assert sanitize_resource_url(raw) == expected


async def test_authorize_stores_sanitized_resource_url_and_exposes_via_api(client, fake_client, session_factory):
    raw_url = "https://paid.example/report?page=3&api_key=supersecret&token=tok123#frag"
    expected_url = "https://paid.example/report?page=3"
    prepared = (await client.post("/relay/x402/prepare", json=_body(resource=raw_url))).json()
    response = await client.post(
        "/relay/x402/authorize",
        json={**_body(resource=raw_url), "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], AGENT)},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["resource_url"] == expected_url

    (row,) = await _rows(session_factory)
    assert row.resource_url == expected_url

    tx_resp = await client.get(f"/transactions/{body['transaction_id']}")
    assert tx_resp.status_code == 200
    assert tx_resp.json()["resource_url"] == expected_url


async def test_prepare_rejection_stores_sanitized_resource_url(client, session_factory):
    raw_url = "https://paid.example/secret?access_token=abc"
    response = await client.post("/relay/x402/prepare", json=_body(pay_to=OTHER_DESTINATION, resource=raw_url))
    assert response.status_code == 403
    (row,) = await _rows(session_factory)
    assert row.resource_url == "https://paid.example/secret"


async def test_fetch_end_to_end_passes_and_sanitizes_resource_url(client, fake_client, routed, session_factory):
    routed(ALLOWLISTED_DESTINATION)
    result = await _sdk().fetch_async("https://paid.example/x?page=1&api_key=sk-secret")
    assert result.payment is not None
    assert result.payment.resource_url == "https://paid.example/x?page=1"
    (row,) = await _rows(session_factory)
    assert row.resource_url == "https://paid.example/x?page=1"
