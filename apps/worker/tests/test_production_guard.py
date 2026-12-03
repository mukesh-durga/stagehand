"""The worker refuses to start in production with development-only or unsafe settings."""

from __future__ import annotations

import base64
import os

import pytest

from worker import production_guard as guard
from worker.config import Settings

STRONG = "Zq3v8LrT1mWc5yXb7NdPs2Ke9GhJu4Af6QwEr0TyUiOp"
PRIVKEY = base64.b64encode(os.urandom(32)).decode()


def prod(**overrides: object) -> Settings:
    base: dict[str, object] = dict(
        app_env="production", model_provider="ollama", ollama_base_url="http://ollama:11434",
        database_url="postgresql://stagehand:" + STRONG + "@postgres:5432/stagehand",
        redis_url="redis://:" + STRONG + "@redis:6379/0", clickhouse_enabled=True, trace_storage="clickhouse",
        clickhouse_password=STRONG, credential_private_key=PRIVKEY,
    )
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def fatal(s: Settings) -> str:
    return " | ".join(guard.problems(s)[0])


def test_a_proper_production_configuration_passes() -> None:
    assert guard.problems(prod()) == ([], [])


def test_development_is_never_checked() -> None:
    assert guard.problems(Settings(app_env="development", byok_allow_loopback_endpoints=True,
                                   model_provider="mock")) == ([], [])


def test_loopback_byok_endpoints_are_refused_in_production() -> None:
    with pytest.raises(guard.UnsafeProductionConfig, match="BYOK_ALLOW_LOOPBACK_ENDPOINTS"):
        guard.enforce(prod(byok_allow_loopback_endpoints=True))


@pytest.mark.parametrize("overrides", [
    {"model_provider": "mock"},
    {"model_provider": "auto", "openai_api_key": ""},  # the silent mock fallback
])
def test_mock_inference_must_be_chosen_explicitly(overrides: dict) -> None:
    assert "mock provider" in fatal(prod(**overrides))
    assert "mock provider" not in fatal(prod(**overrides, allow_mock_inference=True))


def test_default_database_and_clickhouse_passwords_are_refused() -> None:
    assert "Postgres password" in fatal(prod(database_url="postgresql://stagehand:stagehand@postgres/stagehand"))
    assert "CLICKHOUSE_PASSWORD" in fatal(prod(clickhouse_password=""))
    assert "CLICKHOUSE_PASSWORD" not in fatal(prod(clickhouse_password="", trace_storage="postgres"))


@pytest.mark.parametrize("key", ["not base64!", base64.b64encode(b"\x07" * 32).decode()])
def test_weak_credential_keys_are_refused(key: str) -> None:
    assert "CREDENTIAL_PRIVATE_KEY" in fatal(prod(credential_private_key=key))
    assert "CREDENTIAL_PRIVATE_KEY_PREVIOUS" in fatal(prod(credential_private_key_previous=key))


def test_private_operator_endpoints_pass_and_public_plain_http_warns() -> None:
    assert guard.problems(prod(ollama_base_url="http://192.168.1.20:11434")) == ([], [])
    assert any("OLLAMA_BASE_URL" in w for w in guard.problems(prod(ollama_base_url="http://8.8.8.8:11434"))[1])


def test_main_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from worker import main

    monkeypatch.setattr(main, "get_settings", lambda: prod(model_provider="mock"))
    with pytest.raises(guard.UnsafeProductionConfig, match="mock provider"):
        main.main()
