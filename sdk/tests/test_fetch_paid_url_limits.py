from __future__ import annotations

from dataclasses import dataclass

import httpx
import pytest

from bridle_sdk.tools import (
    DEFAULT_MAX_RESPONSE_BYTES,
    BridleTools,
    ResponseTooLargeError,
)


@dataclass
class _FakeFetchResult:
    response: httpx.Response
    payment: None = None


class _FakeClient:
    relay_url = "https://relay.example"
    api_key = "test-key"

    def __init__(self, transport: httpx.MockTransport) -> None:
        self._transport = transport

    async def fetch_async(self, url: str, *, max_amount: int) -> _FakeFetchResult:
        async with httpx.AsyncClient(transport=self._transport) as http:
            resp = await http.get(url)
        return _FakeFetchResult(response=resp)


@pytest.mark.asyncio
async def test_fetch_paid_url_allows_within_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/plain"},
            content=b"ok",
        )

    tools = BridleTools.for_client(
        _FakeClient(httpx.MockTransport(handler)),  # type: ignore[arg-type]
        max_response_bytes=16,
    )
    out = await tools.fetch_paid_url("https://example.com/data", max_amount=100)
    assert out["status_code"] == 200
    assert out["body"] == "ok"


@pytest.mark.asyncio
async def test_fetch_paid_url_raises_on_oversize_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/plain"},
            content=b"x" * 64,
        )

    tools = BridleTools.for_client(
        _FakeClient(httpx.MockTransport(handler)),  # type: ignore[arg-type]
        max_response_bytes=32,
    )
    with pytest.raises(ResponseTooLargeError) as exc_info:
        await tools.fetch_paid_url("https://example.com/big", max_amount=100)

    assert exc_info.value.limit_bytes == 32
    assert exc_info.value.actual_bytes == 64
    assert DEFAULT_MAX_RESPONSE_BYTES == 1_048_576
