"""Model provider abstraction."""

from typing import Any

from pydantic import BaseModel

# A chat message: {"role": "system"|"user"|"assistant"|"tool", "content": "..."}.
# Assistant messages may carry "tool_calls"; tool messages carry "tool_name".
Message = dict[str, Any]


class ModelProviderError(Exception):
    """Raised when a model provider call fails (treated as retryable)."""


class ModelRateLimitError(ModelProviderError):
    """Provider rejected the call for rate limiting (HTTP 429). Retryable after a wait."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class ProviderBusyError(ModelProviderError):
    """No provider concurrency slot became free in time (local back-pressure)."""


class ModelResponse(BaseModel):
    text: str
    model_name: str
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: int = 0
    raw_response: dict[str, Any] | None = None
    # False when the provider returned no usage metadata; budgets then charge
    # the full reservation instead of trusting zero.
    usage_reported: bool = True
    # Provenance of estimated_cost_usd (see worker.ai.pricing).
    cost_source: str = ""
    # Structured tool requests: [{"name": str, "arguments": dict}] (None = none).
    tool_calls: list[dict[str, Any]] | None = None


class ModelProvider:
    """Synchronous model provider interface.

    ``kind`` selects pricing (``worker.ai.pricing.price_for``): "mock",
    "openai" or "ollama".
    """

    # Versioned interface; checked by contract_testing.check_provider_contract.
    contract: str = "stagehand.provider/v1"
    kind: str = "unknown"
    # True when generate(tools=[...]) returns structured tool_calls natively.
    supports_native_tools: bool = False
    # True when messages may carry image parts (worker.ai.content). A provider
    # without it raises UnsupportedContentError rather than dropping images.
    supports_images: bool = False

    def generate(
        self,
        *,
        model: str,
        messages: list[Message],
        temperature: float = 0.2,
        max_tokens: int = 512,
    ) -> ModelResponse:
        raise NotImplementedError


def estimate_tokens(messages: list[Message]) -> int:
    """Very rough token estimate (word count) for deterministic local accounting."""
    from worker.ai.content import text_of

    return sum(len(text_of(m.get("content", "")).split()) for m in messages)


__all__ = [
    "Message",
    "ModelResponse",
    "ModelProvider",
    "ModelProviderError",
    "ModelRateLimitError",
    "ProviderBusyError",
    "estimate_tokens",
]
