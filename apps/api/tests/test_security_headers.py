"""Phase 27: security response headers and session-lifetime configuration."""

from __future__ import annotations

import logging

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.config import MAX_PRODUCTION_ACCESS_MINUTES, Settings
from app.core.hardening import API_CSP, SecurityHeadersMiddleware, security_headers
from app.main import app

STRONG = "x" * 40


def _assert_hardened(headers) -> None:  # type: ignore[no-untyped-def]
    assert headers["content-security-policy"] == API_CSP
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cross-origin-opener-policy"] == "same-origin"
    assert "camera=()" in headers["permissions-policy"]


def test_success_and_error_responses_carry_security_headers(anon_client: TestClient, client: TestClient) -> None:
    _assert_hardened(anon_client.get("/health").headers)
    _assert_hardened(anon_client.get("/workflows", headers={"Authorization": ""}).headers)  # 401
    _assert_hardened(client.get("/workflows/00000000-0000-0000-0000-000000000000").headers)  # 404
    _assert_hardened(anon_client.post("/auth/signin", json={}).headers)  # 422


def test_unhandled_errors_carry_security_headers() -> None:
    router = APIRouter()

    @router.get("/__boom_phase27")
    def boom() -> None:
        raise RuntimeError("internal detail that must not leak")

    app.include_router(router)
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            resp = c.get("/__boom_phase27")
        assert resp.status_code == 500 and "internal detail" not in resp.text
        _assert_hardened(resp.headers)
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "") != "/__boom_phase27"]


def test_api_csp_denies_everything_a_browser_could_load() -> None:
    for directive in ("default-src 'none'", "frame-ancestors 'none'", "base-uri 'none'", "form-action 'none'"):
        assert directive in API_CSP


def test_dev_docs_keep_working_and_hsts_only_behind_https() -> None:
    doc = dict(security_headers("/docs", hsts=False))
    assert b"content-security-policy" not in doc and doc[b"x-content-type-options"] == b"nosniff"
    assert b"strict-transport-security" not in dict(security_headers("/health", hsts=False))
    assert b"max-age=31536000" in dict(security_headers("/health", hsts=True))[b"strict-transport-security"]


@pytest.mark.anyio
async def test_route_headers_are_not_overwritten() -> None:
    sent: list[dict] = []

    async def inner(scope, receive, send):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"cache-control", b"public, max-age=60")]})
        await send({"type": "http.response.body", "body": b"{}"})

    async def capture(message):  # type: ignore[no-untyped-def]
        sent.append(message)

    async def receive():  # type: ignore[no-untyped-def]
        return {"type": "http.request", "body": b""}

    await SecurityHeadersMiddleware(inner, hsts=False)({"type": "http", "path": "/x"}, receive, capture)
    headers = sent[0]["headers"]
    assert [v for k, v in headers if k == b"cache-control"] == [b"public, max-age=60"]
    assert any(k == b"content-security-policy" for k, _ in headers)


# --- session lifetime ------------------------------------------------------------------------

def test_production_refuses_long_lived_access_tokens() -> None:
    Settings(app_env="production", jwt_secret_key=STRONG, jwt_expires_minutes=MAX_PRODUCTION_ACCESS_MINUTES)
    with pytest.raises(ValueError, match="too long for production"):
        Settings(app_env="production", jwt_secret_key=STRONG, jwt_expires_minutes=1440)
    with pytest.raises(ValueError, match="SESSION_DAYS"):
        Settings(app_env="production", jwt_secret_key=STRONG, session_days=365)


def test_development_warns_about_long_lived_access_tokens(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="app.config"):
        Settings(app_env="development", jwt_expires_minutes=1440)
    assert "outlive revocation" in caplog.text
    with pytest.raises(ValueError, match="at least 1"):
        Settings(jwt_expires_minutes=0)


def test_default_access_token_lifetime_is_short() -> None:
    assert Settings.model_fields["jwt_expires_minutes"].default == 15
