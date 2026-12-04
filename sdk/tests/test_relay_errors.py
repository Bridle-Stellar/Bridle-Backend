"""How the SDK reports relay responses that are not a payment outcome:
a refused API key (401) and rate limiting (429). Neither may sign anything."""

import httpx
import pytest
from stellar_sdk import Keypair

import bridle_sdk.client as client_module
from bridle_sdk import BridleAuthError, BridleClient, BridleRateLimited, BridleRejected

DEST = Keypair.random().public_key


def _client_with(monkeypatch, handler, **kwargs) -> tuple[BridleClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real = httpx.Client
    monkeypatch.setattr(client_module.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(record), **kw))
    return BridleClient(relay_url="http://relay.test", agent_secret_key=Keypair.random().secret, **kwargs), seen


def test_api_key_is_sent_as_header(monkeypatch):
    sdk, seen = _client_with(monkeypatch, lambda r: httpx.Response(401), api_key="k-123")
    with pytest.raises(BridleAuthError):
        sdk.pay(DEST, "10")
    assert seen[0].headers["X-API-Key"] == "k-123"


def test_no_api_key_sends_no_header(monkeypatch):
    sdk, seen = _client_with(monkeypatch, lambda r: httpx.Response(401))
    with pytest.raises(BridleAuthError):
        sdk.pay(DEST, "10")
    assert "X-API-Key" not in seen[0].headers


def test_429_raises_rate_limited_with_retry_after(monkeypatch):
    sdk, seen = _client_with(monkeypatch, lambda r: httpx.Response(429, headers={"Retry-After": "7"}), api_key="k")
    with pytest.raises(BridleRateLimited) as info:
        sdk.pay(DEST, "10")
    assert info.value.retry_after == 7.0
    assert len(seen) == 1  # stopped at /relay/prepare: nothing signed or submitted


def test_policy_rejection_is_still_bridle_rejected(monkeypatch):
    body = {"detail": {"status": "rejected", "transaction_id": "t1", "rejection": {"reason": "daily_cap_exceeded", "message": "over"}}}
    sdk, _ = _client_with(monkeypatch, lambda r: httpx.Response(403, json=body), api_key="k")
    with pytest.raises(BridleRejected) as info:
        sdk.pay(DEST, "10")
    assert info.value.reason == "daily_cap_exceeded"
