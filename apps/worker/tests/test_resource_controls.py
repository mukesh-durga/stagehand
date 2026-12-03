"""Phase 58: Stagehand-side controls for small CPU-only hosts."""

from __future__ import annotations

import json
from typing import Any

import pytest

from worker.ai.providers.ollama_provider import OllamaProvider
from worker.config import get_settings


def test_ollama_requests_carry_context_and_residency_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []

    def post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        sent.append(payload)
        return {"message": {"content": "ok"}, "prompt_eval_count": 3, "eval_count": 1}

    prov = OllamaProvider("http://127.0.0.1:9")
    monkeypatch.setattr(prov, "_post", post)
    s = get_settings()
    monkeypatch.setattr(s, "ollama_num_ctx", 2048)
    monkeypatch.setattr(s, "ollama_keep_alive", "30s")
    prov.generate(model="m", messages=[{"role": "user", "content": "hi"}], max_tokens=10)
    assert sent[0]["options"]["num_ctx"] == 2048 and sent[0]["keep_alive"] == "30s"
    # A step's own keep_alive (vision) still wins; defaults add nothing.
    prov.generate(model="m", messages=[{"role": "user", "content": "hi"}], max_tokens=10, keep_alive="2m")
    assert sent[1]["keep_alive"] == "2m"
    monkeypatch.setattr(s, "ollama_num_ctx", 0)
    monkeypatch.setattr(s, "ollama_keep_alive", "")
    prov.generate(model="m", messages=[{"role": "user", "content": "hi"}], max_tokens=10)
    assert "num_ctx" not in sent[2]["options"] and "keep_alive" not in sent[2]


def test_output_tokens_are_capped_for_every_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from worker.ai.providers.mock_provider import MockModelProvider
    from worker.engine.budget import BudgetLedger, BudgetLimits
    from worker.engine.metering import metered_generate

    seen: list[int] = []
    real = MockModelProvider.generate
    monkeypatch.setattr(MockModelProvider, "generate",
                        lambda self, **kw: seen.append(kw["max_tokens"]) or real(self, **kw))
    monkeypatch.setattr(get_settings(), "max_output_tokens", 64)
    metered_generate(BudgetLedger(BudgetLimits(max_cost_usd=1.0)), MockModelProvider(), model="m",
                     messages=[{"role": "user", "content": "hi"}], temperature=0.0, max_tokens=4000,
                     node_id="n", label="t")
    assert seen == [64]


def test_new_runs_wait_while_memory_is_short(monkeypatch: pytest.MonkeyPatch) -> None:
    import worker.consumer as consumer

    w = consumer.Worker.__new__(consumer.Worker)
    w.settings = get_settings()
    monkeypatch.setattr(w.settings, "min_available_memory_mb", 1024)
    monkeypatch.setattr(consumer, "available_memory_mb", lambda: 300)
    assert w._memory_ok() is False
    monkeypatch.setattr(consumer, "available_memory_mb", lambda: 4096)
    assert w._memory_ok() is True
    monkeypatch.setattr(consumer, "available_memory_mb", lambda: None)  # not Linux: never blocks
    assert w._memory_ok() is True
    monkeypatch.setattr(w.settings, "min_available_memory_mb", 0)
    monkeypatch.setattr(consumer, "available_memory_mb", lambda: 1)
    assert w._memory_ok() is True
