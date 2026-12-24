"""Tests for RequestBodySizeLimitMiddleware and MAX_REQUEST_BODY_BYTES."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.logging_config import REQUEST_ID_HEADER
from app.main import RequestBodySizeLimitMiddleware


class _EchoPayload(BaseModel):
    data: str


def _make_limited_app(max_bytes: int) -> FastAPI:
    test_app = FastAPI()
    test_app.add_middleware(RequestBodySizeLimitMiddleware, max_body_bytes=max_bytes)

    @test_app.post("/echo")
    async def echo(payload: _EchoPayload) -> dict[str, int]:
        return {"length": len(payload.data)}

    return test_app


def test_default_max_request_body_bytes() -> None:
    settings = Settings()
    assert settings.max_request_body_bytes == 1_048_576


def test_max_request_body_bytes_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Settings(max_request_body_bytes=0)


@pytest.mark.asyncio
async def test_request_within_and_at_limit_succeeds() -> None:
    body = b'{"data":"hello"}'
    test_app = _make_limited_app(max_bytes=len(body))

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post("/echo", content=body, headers={"content-type": "application/json"})

    assert resp.status_code == 200
    assert resp.json() == {"length": 5}


@pytest.mark.asyncio
async def test_request_over_limit_rejected_with_413_before_parsing() -> None:
    # Invalid JSON larger than the limit must return 413, not 422.
    test_app = _make_limited_app(max_bytes=32)

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post(
            "/echo",
            content=b"not-valid-json-" + b"x" * 64,
            headers={"content-type": "application/json"},
        )

    assert resp.status_code == 413
    detail = resp.json()["detail"]
    assert detail["error"] == "payload_too_large"
    assert "32" in detail["message"]


@pytest.mark.asyncio
async def test_chunked_request_over_limit_rejected_with_413() -> None:
    test_app = _make_limited_app(max_bytes=32)

    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"data":"'
        yield b"a" * 20
        yield b"b" * 20
        yield b'"}'

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post(
            "/echo",
            content=chunks(),
            headers={"content-type": "application/json"},
        )

    assert resp.status_code == 413
    assert resp.json()["detail"]["error"] == "payload_too_large"


@pytest.mark.asyncio
async def test_main_app_rejects_oversized_body_with_413(client: AsyncClient) -> None:
    oversized = b"x" * (1_048_576 + 1)
    resp = await client.post(
        "/policy/kill-switch",
        content=oversized,
        headers={"content-type": "application/json"},
    )

    assert resp.status_code == 413
    assert resp.json()["detail"]["error"] == "payload_too_large"
    assert REQUEST_ID_HEADER in resp.headers
