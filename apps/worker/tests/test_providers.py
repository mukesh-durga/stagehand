"""Tests for the model provider abstraction."""

import pytest

from worker.ai.model_router import get_provider, resolve_model_name, select
from worker.ai.providers.base import ModelResponse
from worker.ai.providers.mock_provider import MockModelProvider
from worker.config import Settings


def test_mock_provider_returns_deterministic_response():
    provider = MockModelProvider()
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "hello world"},
    ]
    r1 = provider.generate(model="mock-cheap", messages=messages)
    r2 = provider.generate(model="mock-cheap", messages=messages)
    assert isinstance(r1, ModelResponse)
    assert r1.text == r2.text
    assert r1.model_name == "mock-cheap"
    assert r1.output_tokens > 0
    # Simulated mock pricing (no real spend): mock-cheap = $0.00015 / $0.0006 per 1K.
    expected = (r1.input_tokens / 1000) * 0.00015 + (r1.output_tokens / 1000) * 0.0006
    assert r1.estimated_cost_usd == pytest.approx(expected)
    assert r1.cost_source == "simulated"


def test_get_provider_defaults_to_mock_without_keys():
    settings = Settings(openai_api_key="")
    assert isinstance(get_provider(settings), MockModelProvider)


def test_resolve_model_name_by_policy():
    settings = Settings(cheap_model_name="", strong_model_name="")
    assert resolve_model_name("cheap", settings) == "mock-cheap"
    assert resolve_model_name("strong", settings) == "mock-strong"
    assert resolve_model_name("adaptive", settings) == "mock-cheap"


def test_select_returns_provider_and_model():
    settings = Settings(openai_api_key="")
    provider, model = select("strong", settings)
    assert isinstance(provider, MockModelProvider)
    assert model == "mock-strong"


@pytest.mark.parametrize(
    "overrides",
    [
        {"heartbeat_interval_seconds": 20, "lease_ttl_seconds": 30},
        {"visibility_timeout_ms": 5000, "heartbeat_interval_seconds": 10},
        {"model_provider": "gemini"},
        {"model_provider": "openai", "openai_api_key": ""},
    ],
)
def test_invalid_worker_settings_fail_fast(overrides):
    from worker.config import Settings

    with pytest.raises(ValueError):
        Settings(**overrides)


def test_blank_template_values_fall_back_to_defaults(monkeypatch) -> None:
    """.env.example leaves CLICKHOUSE_ENABLED / TRACE_STORAGE blank (Phase 26 clean-install check)."""
    from worker.config import Settings

    monkeypatch.setenv("CLICKHOUSE_ENABLED", "")
    monkeypatch.setenv("TRACE_STORAGE", "")
    s = Settings()
    assert s.clickhouse_enabled is True and s.trace_storage == "clickhouse"
