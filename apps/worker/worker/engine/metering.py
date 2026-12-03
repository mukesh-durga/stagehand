"""Budget-metered model calls.

``metered_generate`` is what every model invocation goes through (primary
attempts, retries, fallbacks, and any tool that calls a model). It reserves the
worst case before calling the provider and reconciles afterwards.

It runs *inside* the RetryManager's timed thread. If the RetryManager times the
attempt out, this function keeps running in the abandoned thread and settles its
reservation when the provider finally returns; until then the reservation stays
outstanding and counts against the budget (conservative). Anything still
outstanding at run end is charged in full by ``BudgetLedger.settle_outstanding``.
"""

from __future__ import annotations

import json

from dataclasses import dataclass
from collections.abc import Callable
from typing import Any

from worker.ai.limits import note_rate_limited, provider_slot
from worker.ai.pricing import estimate_input_tokens, price_for
from worker.ai.providers.base import (
    Message,
    ModelProvider,
    ModelRateLimitError,
    ModelResponse,
)
from worker.engine.budget import BudgetLedger
from worker.engine.call_scope import CallAbortedError
from worker.security.redaction import scrub_text
from worker.config import get_settings


def _scrub_content(content: Any) -> Any:
    """Scrub text; for typed parts scrub only the text and structured parts
    (artifact references are ids, never free text)."""
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                out.append({**part, "text": scrub_text(str(part.get("text", "")))[0]})
            elif isinstance(part, dict) and part.get("type") == "structured":
                out.append({**part, "data": json.loads(scrub_text(json.dumps(part.get("data"), default=str))[0])})
            else:
                out.append(part)
        return out
    return scrub_text(str(content))[0]


@dataclass
class MeteredResult:
    response: ModelResponse
    reserved_cost_usd: float
    reserved_tokens: int
    usage_source: str  # provider_reported | estimated_conservative


def metered_generate(
    ledger: BudgetLedger,
    provider: ModelProvider,
    *,
    model: str,
    messages: list[Message],
    temperature: float,
    max_tokens: int,
    node_id: str,
    label: str,
    on_start: Callable[[], None] | None = None,
    slot_timeout_s: float = 30.0,
    slot_kind: str | None = None,
    extra_input_tokens: int = 0,
    vision: bool = False,
    **extra: Any,
) -> MeteredResult:
    """``slot_kind`` overrides the concurrency slot (e.g. ``ollama-vision``);
    ``extra_input_tokens`` covers non-text input (image patches) that the
    character-based estimate cannot see."""
    cap = get_settings().max_output_tokens
    if cap > 0:  # Phase 58: deployment-wide ceiling on generated tokens per call
        max_tokens = min(int(max_tokens), cap)
    # Secret-shaped strings never leave the worker for a model provider.
    clean: list[Message] = []
    for m in messages:
        clean.append({**m, "content": _scrub_content(m.get("content", ""))})
    messages = clean
    price = price_for(getattr(provider, "kind", "unknown"), model)
    est_input = estimate_input_tokens(messages) + max(0, int(extra_input_tokens))
    if extra.get("tools"):
        # Tool schemas are part of the prompt: reserve for them too.
        est_input += len(json.dumps(extra["tools"], default=str)) // 3 + 8
    reserve_tokens = est_input + max_tokens
    reserve_cost = price.cost(est_input, max_tokens)

    res = ledger.reserve(
        node_id=node_id, label=label, cost_usd=reserve_cost, tokens=reserve_tokens
    )
    # Daily quotas (Phase 45b): the run's quota is attached to its ledger.
    quota = getattr(ledger, "quota", None)
    qres = None
    if quota is not None:
        try:
            qres = quota.before_call(provider, reserve_tokens=reserve_tokens, reserve_cost_usd=reserve_cost,
                                     vision=vision)
        except BaseException:
            ledger.release(res)
            raise
    kind = getattr(provider, "kind", "unknown")
    # BYOK providers carry a per-credential key for slots and back-off.
    limit_key = getattr(provider, "slot_key", None) or slot_kind or kind
    try:
        with provider_slot(limit_key, slot_timeout_s):
            if on_start is not None:
                on_start()  # e.g. emit model_called only once the call is admitted
            response = provider.generate(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                **extra,
            )
    except CallAbortedError:
        # Interrupted on purpose (cancel, lease loss, timeout). The provider may
        # already have processed (and billed) part of the request: charge the
        # reservation rather than assume zero.
        ledger.commit_reserved(res, cost_source="aborted_conservative")
        if qres is not None:
            quota.abort(qres)
        raise
    except ModelRateLimitError as exc:
        note_rate_limited(limit_key, exc.retry_after_s)  # this process backs off for that key
        ledger.release(res)
        if qres is not None:
            quota.release(qres)
        raise
    except Exception:
        # Provider raised before returning a billable response. We assume no
        # charge (true for connection errors / 4xx / 5xx on the APIs we use).
        # BaseException (process death, KeyboardInterrupt) deliberately does not
        # release: the persisted reservation is charged by the recovering worker.
        ledger.release(res)
        if qres is not None:
            quota.release(qres)
        raise

    missing_usage = (not response.usage_reported) or (
        response.input_tokens == 0 and response.output_tokens == 0 and bool(response.text)
    )
    if missing_usage:
        # No usage metadata: charge the full worst case rather than trusting zero.
        ledger.commit_reserved(res, cost_source="estimated_conservative")
        response.input_tokens = response.input_tokens or est_input
        response.output_tokens = response.output_tokens or max_tokens
        response.estimated_cost_usd = reserve_cost
        response.cost_source = "estimated_conservative"
        usage_source = "estimated_conservative"
    else:
        actual_cost = price.cost(response.input_tokens, response.output_tokens)
        response.estimated_cost_usd = actual_cost
        response.cost_source = response.cost_source or price.source
        ledger.commit(
            res,
            cost_usd=actual_cost,
            tokens=response.input_tokens + response.output_tokens,
            cost_source=response.cost_source,
        )
        usage_source = "provider_reported"

    if qres is not None:
        quota.after_call(qres, tokens=response.input_tokens + response.output_tokens,
                         cost_usd=response.estimated_cost_usd)
    return MeteredResult(response, reserve_cost, reserve_tokens, usage_source)
