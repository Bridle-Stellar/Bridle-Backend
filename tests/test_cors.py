"""Tests for configurable CORS origins and safe defaults."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import configure_cors


def _make_cors_client(settings: Settings) -> TestClient:
    app = FastAPI()
    configure_cors(app, settings)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    return TestClient(app)


def test_default_cors_settings_are_safe() -> None:
    settings = Settings(_env_file=None)
    assert settings.cors_allow_origins == ""
    assert settings.cors_origins_list == []
    assert settings.cors_allow_credentials is False


def test_wildcard_with_credentials_is_rejected() -> None:
    with pytest.raises(ValidationError, match="CORS_ALLOW_CREDENTIALS"):
        Settings(_env_file=None, cors_allow_origins="*", cors_allow_credentials=True)


def test_wildcard_in_list_with_credentials_is_rejected() -> None:
    with pytest.raises(ValidationError, match="CORS_ALLOW_CREDENTIALS"):
        Settings(
            _env_file=None,
            cors_allow_origins="https://dashboard.example.com, *",
            cors_allow_credentials=True,
        )


def test_wildcard_in_production_is_rejected() -> None:
    with pytest.raises(ValidationError, match="BRIDLE_ENV=production"):
        Settings(_env_file=None, bridle_env="production", cors_allow_origins="*")


def test_explicit_origins_in_production_with_credentials_allowed() -> None:
    settings = Settings(
        _env_file=None,
        bridle_env="production",
        cors_allow_origins="https://dashboard.example.com, https://admin.example.com",
        cors_allow_credentials=True,
    )
    assert settings.cors_origins_list == [
        "https://dashboard.example.com",
        "https://admin.example.com",
    ]


def test_default_denies_cross_origin_requests() -> None:
    client = _make_cors_client(Settings(_env_file=None))
    resp = client.get("/ping", headers={"Origin": "https://evil.example.com"})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers


def test_allowed_origin_receives_cors_headers() -> None:
    settings = Settings(
        _env_file=None,
        cors_allow_origins="https://dashboard.example.com, https://staging.example.com",
    )
    client = _make_cors_client(settings)

    resp = client.get("/ping", headers={"Origin": "https://dashboard.example.com"})
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "https://dashboard.example.com"
    assert "access-control-allow-credentials" not in resp.headers

    preflight = client.options(
        "/ping",
        headers={
            "Origin": "https://staging.example.com",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "X-API-Key",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == "https://staging.example.com"


def test_denied_origin_does_not_receive_cors_headers() -> None:
    settings = Settings(
        _env_file=None,
        cors_allow_origins="https://dashboard.example.com",
    )
    client = _make_cors_client(settings)

    resp = client.get("/ping", headers={"Origin": "https://untrusted.example.com"})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers

    preflight = client.options(
        "/ping",
        headers={
            "Origin": "https://untrusted.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in preflight.headers


def test_allowed_origin_with_credentials_enabled() -> None:
    settings = Settings(
        _env_file=None,
        cors_allow_origins="https://dashboard.example.com",
        cors_allow_credentials=True,
    )
    client = _make_cors_client(settings)

    resp = client.get("/ping", headers={"Origin": "https://dashboard.example.com"})
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "https://dashboard.example.com"
    assert resp.headers.get("access-control-allow-credentials") == "true"
