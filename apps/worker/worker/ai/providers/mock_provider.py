"""Deterministic mock model provider (default; requires no API keys)."""

import os
import random
import threading
import time
from typing import Any

from worker.ai.providers.base import (
    Message,
    ModelProvider,
    ModelProviderError,
    ModelRateLimitError,
    ModelResponse,
    estimate_tokens,
)
from worker.ai.pricing import price_for
from worker.engine.call_scope import CallAbortedError, current_scope


_rng_lock = threading.Lock()
_rng: random.Random | None = None


def _draw() -> float:
    """Seeded per process (MOCK_SEED + pid) so workloads are reproducible per worker."""
    global _rng
    with _rng_lock:
        if _rng is None:
            from worker.config import get_settings

            _rng = random.Random(get_settings().mock_seed * 100_003 + os.getpid())
        return _rng.random()


class MockModelProvider(ModelProvider):
    """Deterministic provider with optional, test-only failure triggers.

    - ``force_failure``: every call raises ModelProviderError.
    - ``fail_times``: the first N calls raise, then calls succeed.

    - ``delay_ms``: sleep before answering (controlled-latency workloads).
    - ``report_usage``: when False, return no token usage (missing-metadata path).

    The call counter is per-instance, so it persists across RetryManager retries
    within a single node execution. Costs use simulated prices
    (``worker.ai.pricing.MOCK_PRICE_PER_1K``); no money is ever spent.
    """

    kind = "mock"
    supports_native_tools = True  # scripted via ``plan`` (deterministic tests/demos)
    # Accepts image parts and answers deterministically without looking at
    # pixels: for routine tests only. It is never reported as a verified
    # vision capability (worker.ai.capabilities marks it "simulated").
    supports_images = True

    def __init__(
        self,
        *,
        fail_times: int = 0,
        force_failure: bool = False,
        delay_ms: int = 0,
        report_usage: bool = True,
        rate_limit_times: int = 0,
        retry_after_s: float = 0.05,
        jitter_ms: int = 0,
        failure_rate: float = 0.0,
        rate_limit_rate: float = 0.0,
    ) -> None:
        self.fail_times = fail_times
        self.force_failure = force_failure
        self.delay_ms = delay_ms
        self.report_usage = report_usage
        self.rate_limit_times = rate_limit_times
        self.retry_after_s = retry_after_s
        self.jitter_ms = jitter_ms
        self.failure_rate = failure_rate
        self.rate_limit_rate = rate_limit_rate
        self._calls = 0
        # Scripted tool use, one entry per model call that sees tools:
        #   {"tool": name, "args": {...}} | {"tools": [{"tool", "args"}, ...]}
        #   | {"final": "text"}. Past the end of the plan -> a final answer.
        self.plan: list[dict[str, Any]] = []

    def generate(
        self,
        *,
        model: str,
        messages: list[Message],
        temperature: float = 0.2,
        max_tokens: int = 512,
        tools: list[dict[str, Any]] | None = None,
        **_ignored: Any,
    ) -> ModelResponse:
        self._calls += 1
        if self.force_failure:
            raise ModelProviderError(f"mock forced failure (call {self._calls})")
        if self._calls <= self.rate_limit_times:
            raise ModelRateLimitError(
                f"mock 429 {self._calls}/{self.rate_limit_times}", retry_after_s=self.retry_after_s
            )
        if self._calls <= self.fail_times:
            raise ModelProviderError(
                f"mock transient failure {self._calls}/{self.fail_times}"
            )

        start = time.monotonic()
        if self.rate_limit_rate and _draw() < self.rate_limit_rate:
            raise ModelRateLimitError("mock 429 (random)", retry_after_s=self.retry_after_s)
        delay = self.delay_ms
        if self.jitter_ms:
            delay = max(0, delay + int((_draw() * 2 - 1) * self.jitter_ms))
        if delay:
            # Abortable like a real network call (Phase 17).
            stop = threading.Event()
            unregister = current_scope().on_abort(stop.set)
            try:
                if stop.wait(delay / 1000):
                    raise CallAbortedError(current_scope().reason or "aborted")
            finally:
                unregister()
        if self.failure_rate and _draw() < self.failure_rate:
            raise ModelProviderError("mock transient failure (random)")
        from worker.ai.content import image_count, text_of

        user = next(
            (text_of(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        snippet = user[:80]
        text = f"Mock model response for: {snippet}" if snippet else "Mock model response"
        images = image_count(messages)
        if images:
            text = f"Mock vision response ({images} image(s), pixels not read) for: {snippet}"
        tool_calls = None
        if self.plan or tools:
            # One plan entry per model call of an agent loop (= assistant turns so far).
            step = sum(1 for m in messages if m.get("role") == "assistant")
            entry = self.plan[step] if step < len(self.plan) else None
            observed = sum(1 for m in messages if m.get("role") == "tool")
            if entry and tools and ("tool" in entry or "tools" in entry):
                reqs = entry.get("tools") or [{"tool": entry["tool"], "args": entry.get("args", {})}]
                tool_calls = [{"name": r["tool"], "arguments": dict(r.get("args") or {})} for r in reqs]
                text = ""
            elif entry and "text" in entry:  # raw reply (structured-mode tests)
                text = str(entry["text"])
            elif entry and "final" in entry:
                text = str(entry["final"])
            elif tools or self.plan:
                text = f"Mock final answer after {observed} tool result(s)."
        input_tokens = estimate_tokens(messages)
        output_tokens = min(len(text.split()), max_tokens)
        latency_ms = int((time.monotonic() - start) * 1000)
        if not self.report_usage:
            return ModelResponse(
                text=text,
                model_name=model,
                latency_ms=latency_ms,
                raw_response={"mock": True},
                usage_reported=False,
                cost_source="unknown",
                tool_calls=tool_calls,
            )
        price = price_for("mock", model)
        return ModelResponse(
            text=text,
            model_name=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=price.cost(input_tokens, output_tokens),
            latency_ms=latency_ms,
            raw_response={"mock": True},
            cost_source=price.source,
            tool_calls=tool_calls,
        )
