"""
BridleClient.fetch(): paying an x402 (HTTP 402) API through Bridle.

A mocked paid API answers 402 with x402 v2 requirements, and a mocked Bridle
relay answers /relay/x402/prepare and /relay/x402/authorize. The rules under
test: a Bridle rejection means the x402 payment is never signed or sent; an
approval means it is signed exactly once; the client never pays twice; a
malformed 402 fails before anything is signed; the Bridle API key never
reaches the paid API.
"""

import base64
import json

import httpx
import pytest
from sdk_helpers import TEST_NETWORK_PASSPHRASE, TEST_VALID_UNTIL_LEDGER, build_payment_transaction, build_unsigned_entry
from stellar_sdk import Keypair, scval
from stellar_sdk import xdr as stellar_xdr
from stellar_sdk.strkey import StrKey

import bridle_sdk.client as client_module
from bridle_sdk import BridleClient, BridleRejected, BridleVerificationError, X402Error, X402PaymentFailed

AGENT = Keypair.random()
PAY_TO = Keypair.random().public_key
ATTACKER = Keypair.random().public_key
ASSET = StrKey.encode_contract(b"\x07" * 32)
CONTRACT_ID = StrKey.encode_contract(b"\x01" * 32)
AMOUNT = 10_000
API = "https://paid.example/data"
RELAY = "http://relay.test"
API_KEY = "brdl_test"

REQUIREMENT = {
    "scheme": "exact",
    "network": "stellar:testnet",
    "amount": str(AMOUNT),
    "asset": ASSET,
    "payTo": PAY_TO,
    "maxTimeoutSeconds": 60,
    "extra": {"areFeesSponsored": True},
}


def _b64(obj) -> str:
    return base64.b64encode(json.dumps(obj).encode()).decode()


def _required(**overrides) -> dict:
    body = {"x402Version": 2, "resource": {"url": API, "description": "data"}, "accepts": [REQUIREMENT]}
    body.update(overrides)
    return body


def _prepared(*, pay_to=PAY_TO, amount=AMOUNT, tx_kwargs=None) -> dict:
    spend = build_unsigned_entry(
        CONTRACT_ID,
        "check_and_record_spend",
        [scval.to_address(AGENT.public_key), scval.to_address(PAY_TO), scval.to_address(ASSET), scval.to_int128(AMOUNT)],
        authorizer=AGENT.public_key,
    )
    tx_xdr, entry_xdr = build_payment_transaction(ASSET, AGENT.public_key, pay_to, amount, **(tx_kwargs or {}))
    return {
        "network_passphrase": TEST_NETWORK_PASSPHRASE,
        "spend_auth_entry_xdr": spend,
        "spend_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
        "payment_transaction_xdr": tx_xdr,
        "payment_auth_entry_xdr": entry_xdr,
        "payment_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
    }


APPROVED = {
    "status": "approved",
    "transaction_id": "bridle-tx-1",
    "contract_tx_hash": "ab" * 32,
    "spent_today": 10000.0,
    "remaining_today": 90000.0,
}
REJECTED = {
    "detail": {"status": "rejected", "transaction_id": "bridle-tx-2", "rejection": {"reason": "daily_cap_exceeded", "message": "over cap"}}
}
SETTLED = {"success": True, "transaction": "cd" * 32, "network": "stellar:testnet", "payer": AGENT.public_key}


class World:
    """Records every request; answers as the paid API and the relay would."""

    def __init__(self, *, required=None, required_header=None, prepare=None, authorize=None, settlement=None, paid=None):
        self.requests: list[httpx.Request] = []
        self.required_header = required_header if required_header is not None else _b64(required or _required())
        self.prepare = prepare or (lambda: httpx.Response(200, json=_prepared()))
        self.authorize = authorize or (lambda: httpx.Response(200, json=APPROVED))
        self.settlement = settlement or (lambda request: httpx.Response(200, json={}))
        self.paid = paid or (lambda: httpx.Response(200, json={"data": 42}, headers={"PAYMENT-RESPONSE": _b64(SETTLED)}))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "relay.test":
            if request.url.path.endswith("/prepare"):
                return self.prepare()
            if request.url.path.endswith("/settlement"):
                return self.settlement(request)
            return self.authorize()
        if "PAYMENT-SIGNATURE" in request.headers:
            return self.paid()
        return httpx.Response(402, json={}, headers={"PAYMENT-REQUIRED": self.required_header})

    def api_calls(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == "paid.example"]

    def relay_calls(self) -> list[str]:
        return [r.url.path for r in self.requests if r.url.host == "relay.test"]


@pytest.fixture
def world(monkeypatch):
    holder: dict = {}

    def install(**kwargs) -> World:
        w = World(**kwargs)
        holder["w"] = w
        real_sync, real_async = httpx.Client, httpx.AsyncClient
        monkeypatch.setattr(client_module.httpx, "Client", lambda **kw: real_sync(transport=httpx.MockTransport(w.handle), **kw))
        monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda **kw: real_async(transport=httpx.MockTransport(w.handle), **kw))
        return w

    return install


def _client(**kwargs) -> BridleClient:
    defaults = dict(api_key=API_KEY, contract_id=CONTRACT_ID, network_passphrase=TEST_NETWORK_PASSPHRASE)
    defaults.update(kwargs)
    return BridleClient(relay_url=RELAY, agent_secret_key=AGENT.secret, **defaults)


def _sent_payload(request: httpx.Request) -> dict:
    return json.loads(base64.b64decode(request.headers["PAYMENT-SIGNATURE"]))


# -- happy path ------------------------------------------------------------------------


def test_approved_payment_is_signed_once_and_retried(world):
    w = world()
    result = _client().fetch(API)

    assert result.response.status_code == 200
    assert result.response.json() == {"data": 42}
    assert w.relay_calls() == ["/relay/x402/prepare", "/relay/x402/authorize", "/relay/x402/settlement"]
    calls = w.api_calls()
    assert len(calls) == 2 and "PAYMENT-SIGNATURE" not in calls[0].headers

    payload = _sent_payload(calls[1])
    assert payload["x402Version"] == 2
    assert payload["accepted"] == REQUIREMENT
    assert payload["resource"] == {"url": API, "description": "data"}
    envelope = stellar_xdr.TransactionEnvelope.from_xdr(payload["payload"]["transaction"])
    assert envelope.v1.signatures == []  # x402: the envelope stays unsigned
    (entry,) = envelope.v1.tx.operations[0].body.invoke_host_function_op.auth
    assert entry.credentials.address_v2.signature.type != stellar_xdr.SCValType.SCV_VOID  # the auth entry is signed

    assert result.payment.transaction_id == "bridle-tx-1"
    assert result.payment.settlement == SETTLED
    assert result.payment.settlement_tx_hash == "cd" * 32
    assert result.payment.remaining_today == 90000.0


def test_settlement_tx_hash_is_reported_back_to_the_relay(world):
    w = world()
    _client().fetch(API)
    reported = [r for r in w.requests if r.url.host == "relay.test" and r.url.path.endswith("/settlement")]
    assert len(reported) == 1
    assert json.loads(reported[0].content) == {"transaction_id": "bridle-tx-1", "settlement_tx_hash": "cd" * 32}


def test_malformed_settlement_hash_is_not_reported(world):
    malformed = {**SETTLED, "transaction": "not-a-transaction-hash"}
    w = world(paid=lambda: httpx.Response(200, json={"data": 42}, headers={"PAYMENT-RESPONSE": _b64(malformed)}))
    result = _client().fetch(API)
    assert result.payment is not None
    assert result.payment.settlement_tx_hash is None
    assert w.relay_calls() == ["/relay/x402/prepare", "/relay/x402/authorize"]


def test_settlement_report_failure_does_not_hide_a_paid_response(world):
    w = world(settlement=lambda request: httpx.Response(500, json={"detail": "boom"}))
    result = _client().fetch(API)
    assert result.response.status_code == 200
    assert result.payment.settlement_tx_hash == "cd" * 32
    assert "/relay/x402/settlement" in w.relay_calls()


async def test_async_variant_pays_the_same_way(world):
    w = world()
    result = await _client().fetch_async(API, method="POST", json={"q": 1})
    assert result.response.status_code == 200
    assert len(w.api_calls()) == 2
    assert result.payment is not None
    assert result.payment.settlement_tx_hash == "cd" * 32
    assert w.relay_calls() == ["/relay/x402/prepare", "/relay/x402/authorize", "/relay/x402/settlement"]


def test_no_402_means_no_payment_and_no_relay_call(world):
    w = world()
    w.handle = lambda request: (w.requests.append(request), httpx.Response(200, json={"free": True}))[1]
    result = _client().fetch(API)
    assert result.payment is None
    assert w.relay_calls() == []


def test_bridle_api_key_never_reaches_the_paid_api(world):
    w = world()
    _client().fetch(API, headers={"Accept": "application/json"})
    assert all("X-API-Key" not in r.headers for r in w.api_calls())
    assert all(r.headers["X-API-Key"] == API_KEY for r in w.requests if r.url.host == "relay.test")


# -- rejection: never sign the x402 payment ------------------------------------------------


def test_rejected_by_precheck_never_signs(world):
    w = world(prepare=lambda: httpx.Response(403, json=REJECTED))
    with pytest.raises(BridleRejected) as info:
        _client().fetch(API)
    assert info.value.reason == "daily_cap_exceeded"
    assert w.relay_calls() == ["/relay/x402/prepare"]
    assert len(w.api_calls()) == 1  # only the unpaid request


def test_rejected_on_chain_never_signs_the_payment(world):
    w = world(authorize=lambda: httpx.Response(403, json=REJECTED))
    with pytest.raises(BridleRejected):
        _client().fetch(API)
    assert w.relay_calls() == ["/relay/x402/prepare", "/relay/x402/authorize"]
    assert all("PAYMENT-SIGNATURE" not in r.headers for r in w.api_calls())


def test_payment_is_not_signed_before_approval(world, monkeypatch):
    """Ordering: sign_payment_transaction must not run until authorize answered."""
    order: list[str] = []
    real_sign = client_module.x402.sign_payment_transaction
    monkeypatch.setattr(client_module.x402, "sign_payment_transaction", lambda *a: (order.append("sign"), real_sign(*a))[1])
    world(authorize=lambda: (order.append("authorize"), httpx.Response(200, json=APPROVED))[1])
    _client().fetch(API)
    assert order == ["authorize", "sign"]


# -- the client never pays twice -------------------------------------------------------------


def test_second_402_after_paying_raises_and_does_not_pay_again(world):
    w = world(paid=lambda: httpx.Response(402, headers={"PAYMENT-REQUIRED": _b64(_required())}))
    with pytest.raises(X402PaymentFailed) as info:
        _client().fetch(API)
    assert info.value.transaction_id == "bridle-tx-1"
    assert len(w.api_calls()) == 2
    assert w.relay_calls().count("/relay/x402/authorize") == 1


def test_failed_settlement_is_reported(world):
    failed = {"success": False, "errorReason": "insufficient_funds", "network": "stellar:testnet"}
    world(paid=lambda: httpx.Response(200, headers={"PAYMENT-RESPONSE": _b64(failed)}))
    with pytest.raises(X402PaymentFailed, match="insufficient_funds") as info:
        _client().fetch(API)
    assert info.value.settlement == failed


# -- malformed or unpayable 402s: fail before anything is signed --------------------------------


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param({"required_header": ""}, "without a PAYMENT-REQUIRED", id="missing-header"),
        pytest.param({"required_header": "%%%not-base64%%%"}, "not base64", id="bad-base64"),
        pytest.param({"required_header": base64.b64encode(b"[1,2]").decode()}, "JSON object", id="not-an-object"),
        pytest.param({"required": _required(x402Version=1)}, "Unsupported x402Version", id="v1"),
        pytest.param({"required": _required(accepts=[])}, "no `accepts`", id="no-accepts"),
        pytest.param(
            {"required": _required(accepts=[{**REQUIREMENT, "network": "stellar:pubnet"}])}, "No payable requirement", id="wrong-network"
        ),
        pytest.param({"required": _required(accepts=[{**REQUIREMENT, "scheme": "upto"}])}, "No payable requirement", id="other-scheme"),
        pytest.param({"required": _required(accepts=[{**REQUIREMENT, "extra": {}}])}, "fees not sponsored", id="fees-not-sponsored"),
        pytest.param({"required": _required(accepts=[{**REQUIREMENT, "amount": "ten"}])}, "Malformed", id="bad-amount"),
        pytest.param({"required": _required(accepts=[{**REQUIREMENT, "payTo": "nope"}])}, "Malformed", id="bad-payto"),
    ],
)
def test_malformed_402_is_a_clear_error_and_nothing_is_signed(world, kwargs, match):
    w = world(**kwargs)
    with pytest.raises(X402Error, match=match):
        _client().fetch(API)
    assert w.relay_calls() == []
    assert len(w.api_calls()) == 1


def test_max_amount_refuses_larger_demands(world):
    w = world()
    with pytest.raises(X402Error, match="above max_amount"):
        _client().fetch(API, max_amount=AMOUNT - 1)
    assert w.relay_calls() == []


def test_network_passphrase_is_required_for_fetch(world):
    world()
    with pytest.raises(X402Error, match="network_passphrase"):
        _client(network_passphrase=None).fetch(API)


# -- a dishonest relay cannot redirect the payment ----------------------------------------------


@pytest.mark.parametrize(
    "prepared",
    [
        pytest.param(lambda: _prepared(pay_to=ATTACKER), id="pays-someone-else"),
        pytest.param(lambda: _prepared(amount=AMOUNT * 100), id="pays-more"),
        pytest.param(lambda: _prepared(tx_kwargs={"source": AGENT.public_key}), id="agent-as-source"),
        pytest.param(lambda: _prepared(tx_kwargs={"extra_op": True}), id="extra-operation"),
    ],
)
def test_tampered_payment_transaction_is_never_signed(world, prepared):
    w = world(prepare=lambda: httpx.Response(200, json=prepared()))
    with pytest.raises(BridleVerificationError):
        _client().fetch(API)
    assert all("PAYMENT-SIGNATURE" not in r.headers for r in w.api_calls())


def test_tampered_spend_entry_is_refused_before_authorize(world):
    bad = _prepared()
    bad["spend_auth_entry_xdr"] = build_unsigned_entry(
        CONTRACT_ID,
        "check_and_record_spend",
        [scval.to_address(AGENT.public_key), scval.to_address(ATTACKER), scval.to_address(ASSET), scval.to_int128(AMOUNT)],
        authorizer=AGENT.public_key,
    )
    w = world(prepare=lambda: httpx.Response(200, json=bad))
    with pytest.raises(BridleVerificationError):
        _client().fetch(API)
    assert w.relay_calls() == ["/relay/x402/prepare"]


def test_fetch_passes_resource_and_exposes_resource_url(world):
    approved = {**APPROVED, "resource_url": API}
    w = world(authorize=lambda: httpx.Response(200, json=approved))
    result = _client().fetch(f"{API}?token=secret")
    assert result.payment is not None
    assert result.payment.resource_url == API
    relay_bodies = [json.loads(r.content) for r in w.requests if r.url.host == "relay.test"]
    assert all(b["resource"] == f"{API}?token=secret" for b in relay_bodies)
