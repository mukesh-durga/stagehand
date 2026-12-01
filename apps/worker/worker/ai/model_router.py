"""Simple model selection: resolve a model name + provider from policy/settings.

Provider: MODEL_PROVIDER = auto | mock | ollama | openai. "auto" keeps the
original behavior (OpenAI when OPENAI_API_KEY is set, otherwise the mock), so
local runs and tests need no keys. Adaptive (UCB) routing chooses between the
cheap and strong model names in the agent node.
"""

import logging

from worker.ai.providers.base import ModelProvider
from worker.ai.providers.mock_provider import MockModelProvider
from worker.config import Settings, get_settings

logger = logging.getLogger(__name__)


def resolve_model_name(policy: str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    if policy == "strong":
        return settings.strong_model_name or "mock-strong"
    # "cheap" and "adaptive" both use the cheap model for this milestone.
    return settings.cheap_model_name or "mock-cheap"


def get_provider(settings: Settings | None = None) -> ModelProvider:
    settings = settings or get_settings()
    choice = (settings.model_provider or "auto").lower()
    if choice == "ollama":
        from worker.ai.providers.ollama_provider import OllamaProvider

        return OllamaProvider(settings.ollama_base_url, timeout_s=settings.ollama_timeout_s)
    if choice == "mock":
        return _mock(settings)
    if settings.openai_api_key:
        try:
            from worker.ai.providers.openai_provider import OpenAIProvider

            return OpenAIProvider(api_key=settings.openai_api_key)
        except Exception:  # noqa: BLE001 - fall back to mock if SDK missing/misconfigured
            logger.warning("OpenAI provider unavailable; using MockModelProvider", exc_info=True)
    return _mock(settings)


def _mock(settings: Settings) -> ModelProvider:
    return MockModelProvider(
        delay_ms=settings.mock_latency_ms,
        jitter_ms=settings.mock_latency_jitter_ms,
        failure_rate=settings.mock_failure_rate,
        rate_limit_rate=settings.mock_rate_limit_rate,
    )


def select(policy: str, settings: Settings | None = None) -> tuple[ModelProvider, str]:
    settings = settings or get_settings()
    return get_provider(settings), resolve_model_name(policy, settings)
