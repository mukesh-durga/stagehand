"""Model pricing and token estimation used for budget reservations.

Cost provenance matters: Stagehand distinguishes

- ``price_table``   — tokens reported by the provider x a static per-1K price
                      (OpenAI does not return a dollar amount, so this is still an
                      *estimate* of the bill, not the bill itself);
- ``simulated``     — mock provider prices (no money is ever spent);
- ``local_compute`` — local inference (Ollama): no API charge, cost is $0;
- ``estimated_conservative`` — provider returned no usage, so the full reserved
                      worst case is charged.

Prices are USD per 1K tokens: (input, output).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from worker.ai.providers.base import Message

# Published list prices; verify against the provider's pricing page before quoting.
OPENAI_PRICE_PER_1K: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-4o": (0.0025, 0.01),
}

# Simulated prices for the mock provider so budgets are exercisable without any
# real spend. Deliberately shaped like a cheap/strong pair (~17x apart).
MOCK_PRICE_PER_1K: dict[str, tuple[float, float]] = {
    "mock-cheap": (0.00015, 0.0006),
    "mock-strong": (0.0025, 0.01),
}

# Conservative tokenizer-free estimate: ~3 chars/token (real English averages
# ~4), plus per-message framing overhead. Over-estimating input keeps budget
# reservations on the safe side.
_CHARS_PER_TOKEN = 3.0
_PER_MESSAGE_OVERHEAD = 8


def estimate_input_tokens(messages: list[Message]) -> int:
    total = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list):  # typed parts: text only; images are added by the caller
            from worker.ai.content import text_of

            content = text_of(content)
        total += math.ceil(len(str(content)) / _CHARS_PER_TOKEN)
        if m.get("tool_calls"):
            total += math.ceil(len(str(m["tool_calls"])) / _CHARS_PER_TOKEN)
        total += _PER_MESSAGE_OVERHEAD
    return total


@dataclass(frozen=True)
class Price:
    input_per_1k: float
    output_per_1k: float
    source: str  # price_table | simulated | local_compute | unknown

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens / 1000) * self.input_per_1k + (
            output_tokens / 1000
        ) * self.output_per_1k


ZERO_LOCAL = Price(0.0, 0.0, "local_compute")


def _match(model: str, table: dict[str, tuple[float, float]]) -> tuple[float, float] | None:
    # Longest key first so "gpt-4o-mini" wins over "gpt-4o".
    for key in sorted(table, key=len, reverse=True):
        if key in model:
            return table[key]
    return None


_PLUGIN_PRICING: dict[str, Callable[[str], Price]] = {}


def register_pricing(provider_kind: str, fn: Callable[[str], Price]) -> None:
    """Pricing for a plugin provider (see ``model_router.register_provider``)."""
    _PLUGIN_PRICING[provider_kind] = fn


def price_for(provider_kind: str, model: str) -> Price:
    """Return the price used to reserve and reconcile a call.

    Unknown paid-provider models get the most expensive known price, so an
    unpriced model can never slip under a budget.
    """
    if provider_kind in _PLUGIN_PRICING:
        price = _PLUGIN_PRICING[provider_kind](model)
        if isinstance(price, Price):
            return price
    if provider_kind == "ollama":
        return ZERO_LOCAL
    if provider_kind == "mock":
        p = _match(model, MOCK_PRICE_PER_1K) or MOCK_PRICE_PER_1K["mock-cheap"]
        return Price(p[0], p[1], "simulated")
    p = _match(model, OPENAI_PRICE_PER_1K)
    if p is None:
        worst = max(OPENAI_PRICE_PER_1K.values(), key=lambda v: v[0] + v[1])
        return Price(worst[0], worst[1], "price_table_unknown_model")
    return Price(p[0], p[1], "price_table")
