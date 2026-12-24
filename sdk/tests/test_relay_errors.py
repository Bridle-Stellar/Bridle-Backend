"""How the SDK reports relay responses that are not a payment outcome:
a refused API key (401) and rate limiting (429). Neither may sign anything."""

import httpx
import pytest
from stellar_sdk import Keypair

import bridle_sdk.client as client_module
from bridle_sdk import BridleAuthError, BridleClient, BridleRateLimited, BridleRejected, BridleUpstreamError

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


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (b"<html><title>Proxy Error</title></html>", "text/html"),
        (b"", "application/json"),
        (b'{"detail":', "application/json"),
    ],
)
def test_malformed_prepare_response_raises_clear_upstream_error(monkeypatch, body, content_type):
    sdk, _ = _client_with(
        monkeypatch,
        lambda r: httpx.Response(200, content=body, headers={"Content-Type": content_type}),
        api_key="k",
    )
    with pytest.raises(BridleUpstreamError, match=r"invalid JSON from /relay/prepare \(HTTP 200"):
        sdk.pay(DEST, "10")


def test_html_rejection_body_raises_clear_upstream_error(monkeypatch):
    sdk, _ = _client_with(
        monkeypatch,
        lambda r: httpx.Response(403, content=b"<html>proxy error</html>", headers={"Content-Type": "text/html"}),
        api_key="k",
    )
    with pytest.raises(BridleUpstreamError, match=r"invalid JSON from /relay/prepare \(HTTP 403, Content-Type: text/html\)"):
        sdk.pay(DEST, "10")


def test_payment_does_not_retry_after_502(monkeypatch):
    def fail_submit(request):
        if request.url.path == "/relay/prepare":
            return httpx.Response(200, json={})
        return httpx.Response(502)

    sdk, seen = _client_with(monkeypatch, fail_submit, api_key="k")
    monkeypatch.setattr(sdk, "_sign", lambda *args: {})
    with pytest.raises(BridleUpstreamError):
        sdk.pay(DEST, "10")
    assert [request.url.path for request in seen] == ["/relay/prepare", "/relay/submit"]


def test_payment_does_not_retry_after_timeout(monkeypatch):
    def timeout(request):
        if request.url.path == "/relay/prepare":
            return httpx.Response(200, json={})
        raise httpx.ReadTimeout("read timed out", request=request)

    sdk, seen = _client_with(monkeypatch, timeout, api_key="k")
    monkeypatch.setattr(sdk, "_sign", lambda *args: {})
    with pytest.raises(httpx.ReadTimeout):
        sdk.pay(DEST, "10")
    assert [request.url.path for request in seen] == ["/relay/prepare", "/relay/submit"]
