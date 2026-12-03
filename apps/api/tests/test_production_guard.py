"""The API refuses to start in production with development-only or unsafe settings."""

from __future__ import annotations

import base64
import os

import pytest

from app.config import Settings
from app.core import production_guard as guard

STRONG = "Zq3v8LrT1mWc5yXb7NdPs2Ke9GhJu4Af6QwEr0TyUiOp"
PUBKEY = base64.b64encode(os.urandom(32)).decode()


def prod(**overrides: object) -> Settings:
    """A production configuration that passes, adjusted per test."""
    base: dict[str, object] = dict(
        app_env="production", jwt_secret_key=STRONG, frontend_url="https://stagehand-omega.vercel.app",
        backend_cors_origins="https://stagehand-omega.vercel.app",
        database_url="postgresql://stagehand:" + "p" * 4 + STRONG + "@postgres:5432/stagehand",
        redis_url="redis://:" + STRONG + "@redis:6379/0", clickhouse_enabled=True, clickhouse_password=STRONG,
        credential_public_key=PUBKEY, signup_mode="invite", signup_invite_codes="code-" + STRONG,
        ollama_base_url="http://ollama:11434",
    )
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def fatal(s: Settings) -> str:
    return " | ".join(guard.problems(s)[0])


def test_a_proper_production_configuration_passes() -> None:
    assert guard.problems(prod()) == ([], [])
    guard.enforce(prod())


def test_development_is_never_checked() -> None:
    s = Settings(app_env="development", byok_allow_loopback_endpoints=True, cookie_secure=False)
    assert guard.problems(s) == ([], [])


def test_loopback_byok_endpoints_are_refused_in_production() -> None:
    assert "BYOK_ALLOW_LOOPBACK_ENDPOINTS" in fatal(prod(byok_allow_loopback_endpoints=True))
    with pytest.raises(guard.UnsafeProductionConfig, match="BYOK_ALLOW_LOOPBACK_ENDPOINTS"):
        guard.enforce(prod(byok_allow_loopback_endpoints=True))


def test_the_error_names_settings_but_never_prints_values() -> None:
    with pytest.raises(guard.UnsafeProductionConfig) as exc:
        guard.enforce(prod(jwt_secret_key="x" * 40, database_url="postgresql://u:stagehand@db/x"))
    assert "JWT_SECRET_KEY" in str(exc.value) and "x" * 40 not in str(exc.value)
    assert "stagehand@" not in str(exc.value)


@pytest.mark.parametrize(("overrides", "name"), [
    ({"cookie_secure": False}, "COOKIE_SECURE"),
    ({"frontend_url": "http://stagehand.example"}, "FRONTEND_URL"),
    ({"backend_cors_origins": "*"}, "BACKEND_CORS_ORIGINS"),
    ({"backend_cors_origins": "https://a.example,http://b.example"}, "BACKEND_CORS_ORIGINS"),
])
def test_insecure_transport_is_refused(overrides: dict, name: str) -> None:
    assert name in fatal(prod(**overrides))


@pytest.mark.parametrize("secret", [
    "x" * 40,  # passes the length check, no entropy
    "ab" * 24,
    "e2e-only-secret-not-used-anywhere-else-0123456789",  # the browser suite's secret
])
def test_known_or_low_entropy_jwt_secrets_are_refused(secret: str) -> None:
    assert "JWT_SECRET_KEY" in fatal(prod(jwt_secret_key=secret))


@pytest.mark.parametrize("overrides", [
    {"database_url": "postgresql://stagehand:stagehand@postgres:5432/stagehand"},
    {"database_url": "postgresql://stagehand@postgres:5432/stagehand"},
    {"database_url": "", "postgres_password": "stagehand"},
])
def test_default_database_passwords_are_refused(overrides: dict) -> None:
    assert "Postgres password" in fatal(prod(**overrides))


def test_clickhouse_needs_a_password_only_when_enabled() -> None:
    assert "CLICKHOUSE_PASSWORD" in fatal(prod(clickhouse_password=""))
    assert "CLICKHOUSE_PASSWORD" not in fatal(prod(clickhouse_password="", clickhouse_enabled=False))


@pytest.mark.parametrize("key", [
    "not base64!",
    base64.b64encode(b"\x00" * 32).decode(),  # right length, no randomness
    base64.b64encode(os.urandom(16)).decode(),  # wrong length
])
def test_weak_or_malformed_credential_keys_are_refused(key: str) -> None:
    assert "CREDENTIAL_PUBLIC_KEY" in fatal(prod(credential_public_key=key))


def test_short_webhook_and_metrics_secrets_and_live_stripe_keys_are_refused() -> None:
    assert "WEBHOOK_SIGNING_KEY" in fatal(prod(webhook_signing_key="short"))
    assert "METRICS_TOKEN" in fatal(prod(metrics_token="abc"))
    assert "STRIPE_SECRET_KEY" in fatal(prod(stripe_secret_key="sk_live_" + "0" * 20))
    assert "STRIPE_SECRET_KEY" not in fatal(prod(stripe_secret_key="sk_test_" + "0" * 20))


def test_operator_endpoints_on_private_networks_are_allowed() -> None:
    # The operator's own Ollama on the Docker network is trusted configuration.
    assert guard.problems(prod(ollama_base_url="http://10.0.0.5:11434")) == ([], [])
    warn = guard.problems(prod(ollama_base_url="http://models.example.com:11434"))[1]
    assert any("OLLAMA_BASE_URL" in w for w in warn)


def test_soft_risks_are_warnings_not_refusals() -> None:
    fatal_, warn = guard.problems(prod(redis_url="redis://redis:6379/0", signup_mode="open", max_users=0))
    assert fatal_ == []
    assert any("REDIS_URL" in w for w in warn) and any("SIGNUP_MODE=open" in w for w in warn)


def test_the_lifespan_runs_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from app import main

    monkeypatch.setattr(main, "get_settings", lambda: prod(byok_allow_loopback_endpoints=True))

    async def start() -> None:
        async with main.lifespan(main.app):
            pass

    with pytest.raises(guard.UnsafeProductionConfig):
        asyncio.run(start())
