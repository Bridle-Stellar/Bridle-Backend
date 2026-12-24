"""BridleClient.preview_spend and preview_spend_async."""

import json

import httpx
import pytest
from stellar_sdk import Keypair

import bridle_sdk.client as client_module
from bridle_sdk import BridleAuthError, BridleClient, BridleUpstreamError

DEST = Keypair.random().public_key


def _sync_client(monkeypatch, handler, **kwargs) -> tuple[BridleClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real = httpx.Client
    monkeypatch.setattr(client_module.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(record), **kw))
    return BridleClient(relay_url="http://relay.test", agent_secret_key=Keypair.random().secret, **kwargs), seen


def _async_client(monkeypatch, handler, **kwargs) -> tuple[BridleClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(record), **kw))
    return BridleClient(relay_url="http://relay.test", agent_secret_key=Keypair.random().secret, **kwargs), seen


def test_preview_spend_returns_approved(monkeypatch):
    body = {"outcome": "approved", "reason": None, "spent_today": 100, "remaining_today": 900}
    sdk, seen = _sync_client(monkeypatch, lambda r: httpx.Response(200, json=body), api_key="k-1")

    result = sdk.preview_spend(DEST, 50)

    assert result.outcome == "approved"
    assert result.reason is None
    assert result.spent_today == 100
    assert result.remaining_today == 900
    assert seen[0].url.path == "/policy/preview"
    assert json.loads(seen[0].content)["amount"] == "50"
    assert seen[0].headers["X-API-Key"] == "k-1"


async def test_preview_spend_async_returns_rejected(monkeypatch):
    body = {"outcome": "rejected", "reason": "ExceedsPerCallMax", "spent_today": None, "remaining_today": None}
    sdk, seen = _async_client(monkeypatch, lambda r: httpx.Response(200, json=body), api_key="k-1")

    result = await sdk.preview_spend_async(DEST, "5000")

    assert result.outcome == "rejected"
    assert result.reason == "ExceedsPerCallMax"
    assert seen[0].url.path == "/policy/preview"


def test_preview_spend_auth_error(monkeypatch):
    sdk, _ = _sync_client(monkeypatch, lambda r: httpx.Response(401))

    with pytest.raises(BridleAuthError):
        sdk.preview_spend(DEST, 10)


def test_preview_spend_upstream_error(monkeypatch):
    sdk, _ = _sync_client(monkeypatch, lambda r: httpx.Response(502, text="bad gateway"))

    with pytest.raises(BridleUpstreamError):
        sdk.preview_spend(DEST, 10)
