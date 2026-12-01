"""Agent node — model call with retry + fallback, emitting model trace events."""

import json
from typing import Any

from worker.ai.model_router import get_provider, resolve_model_name
from worker.ai.providers.base import ModelResponse
from worker.ai.providers.mock_provider import MockModelProvider
from worker.ai.ucb_router import select_model
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.errors import BudgetExceededError, RunCancelledError
from worker.engine.metering import MeteredResult, metered_generate
from worker.engine.nodes.base import NodeExecutor
from worker.engine.retry_manager import RetryManager, RetryPolicy
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.engine.run_store import LeaseLostError

_POLICIES = {"cheap", "strong", "adaptive"}


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value)
    except (TypeError, ValueError):
        return str(value)


def _parse_json(text: str) -> Any:
    """Best-effort parse of a structured response (None if not JSON)."""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return None
    return None


def _summary(text: str, limit: int = 200) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + "…"


def _resolve_fallback(fallback_model: str, settings: Any) -> tuple[Any, str]:
    """Return (provider, model_name) for a fallback configured as a policy or name."""
    if fallback_model in _POLICIES:
        return get_provider(settings), resolve_model_name(fallback_model, settings)
    return get_provider(settings), fallback_model


class AgentNode(NodeExecutor):
    node_type = "agent"

    def execute(
        self, node: dict[str, Any], context: ExecutionContext, node_input: Any
    ) -> Any:
        config = node.get("config") or {}
        node_id = node["id"]
        policy = config.get("modelPolicy") or config.get("model_policy") or "adaptive"
        prompt = config.get("prompt") or "You are a helpful agent."
        temperature = float(config.get("temperature", 0.2))
        max_tokens = int(config.get("maxTokens") or config.get("max_tokens") or 512)
        max_retries = min(int(config.get("maxRetries", 2)), 5)
        timeout_ms = int(config.get("timeoutMs") or config.get("timeout_ms") or 30000)
        fallback_model = config.get("fallbackModel") or config.get("fallback_model")
        # Structured output: "json" or a JSON Schema (forwarded to providers that
        # support it); the parsed object is exposed to downstream templates.
        response_format = config.get("responseFormat") or config.get("response_format")

        settings = get_settings()
        emitter = context.emitter
        provider = get_provider(settings)

        if policy == "adaptive":
            cheap = resolve_model_name("cheap", settings)
            strong = resolve_model_name("strong", settings)
            route_key = (
                f"{context.workflow_id}:{context.workflow_version_id}:{node_id}"
            )
            model_name, ucb_scores, reason = context.db_call(
                lambda db: select_model(
                    db, route_key, [cheap, strong], settings.ucb_exploration_weight
                )
            )
            if emitter is not None:
                emitter.emit_routing_decision(
                    node_id,
                    route_key=route_key,
                    policy=policy,
                    selected_model=model_name,
                    candidate_models=[cheap, strong],
                    ucb_scores=ucb_scores,
                    reason=reason,
                    exploration_weight=settings.ucb_exploration_weight,
                )
        else:
            model_name = resolve_model_name(policy, settings)

        # Test-only deterministic failure triggers (mock provider only).
        if isinstance(provider, MockModelProvider):
            provider.fail_times = int(config.get("failTimes") or 0)
            provider.force_failure = bool(config.get("forceFailure") or False)

        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": _stringify(node_input)},
        ]

        # The RetryManager reports the attempt number; model_called is emitted
        # only after the budget reservation admits the call (see metering).
        current_attempt = {"n": 0}

        def make_on_attempt(model: str, fallback: bool):
            def _on_attempt(attempt: int) -> None:
                current_attempt["n"] = attempt

            return _on_attempt

        def make_on_start(model: str, fallback: bool):
            def _on_start() -> None:
                if emitter is not None:
                    emitter.emit_model_called(
                        node_id,
                        model,
                        metadata={
                            "model_policy": policy,
                            "attempt": current_attempt["n"],
                            "fallback": fallback,
                            "prompt_summary": _summary(prompt),
                        },
                    )

            return _on_start

        def on_retry(attempt: int, exc: BaseException, delay_ms: int) -> None:
            if emitter is not None:
                emitter.emit_retry_scheduled(
                    node_id,
                    attempt=attempt,
                    max_retries=max_retries,
                    reason=str(exc),
                    next_delay_ms=delay_ms,
                    model_name=model_name,
                )

        ledger = context.budget

        def call(prov: Any, model: str, label: str, fallback: bool):
            # Every attempt (retry or fallback) reserves budget independently.
            def attempt() -> MeteredResult:
                if context.cancel_event.is_set():
                    raise RunCancelledError("run cancelled before model call")
                return metered_generate(
                    ledger,
                    prov,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    node_id=node_id,
                    label=label,
                    on_start=make_on_start(model, fallback),
                    slot_timeout_s=timeout_ms / 1000,
                    **(
                        {"format": response_format}
                        if response_format and getattr(prov, "kind", "") == "ollama"
                        else {}
                    ),
                )

            return attempt

        policy_obj = RetryPolicy(max_retries=max_retries, timeout_ms=timeout_ms)
        rm = RetryManager(
            policy_obj,
            on_attempt=make_on_attempt(model_name, False),
            on_retry=on_retry,
            # A budget refusal is final: retrying or falling back cannot fit.
            # Losing the lease means another worker owns the run: stop.
            non_retryable=(
                BudgetExceededError, LeaseLostError, RunCancelledError, ModelNotAvailableError
            ),
            retry_budget=context.retry_budget,
        )

        try:
            metered: MeteredResult = rm.run(call(provider, model_name, "primary", False))
            used_model = model_name
        except (BudgetExceededError, LeaseLostError, RunCancelledError):
            raise
        except Exception as primary_exc:
            if not fallback_model:
                raise
            fb_provider, fb_model = _resolve_fallback(str(fallback_model), settings)
            if emitter is not None:
                emitter.emit_fallback_used(
                    node_id, fallback_model=fb_model, reason=str(primary_exc)
                )
            # Single fallback attempt (with timeout, no further retries).
            fb_rm = RetryManager(
                RetryPolicy(max_retries=0, timeout_ms=timeout_ms),
                on_attempt=make_on_attempt(fb_model, True),
                non_retryable=(BudgetExceededError, LeaseLostError, RunCancelledError),
            )
            metered = fb_rm.run(call(fb_provider, fb_model, "fallback", True))
            used_model = metered.response.model_name or fb_model

        response: ModelResponse = metered.response
        context.record_usage(
            node_id,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cost_usd=response.estimated_cost_usd,
        )

        if emitter is not None:
            emitter.emit_model_completed(
                node_id,
                response.model_name,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                estimated_cost_usd=response.estimated_cost_usd,
                latency_ms=response.latency_ms,
                metadata={
                    "output_summary": _summary(response.text),
                    "cost_source": response.cost_source,
                    "usage_source": metered.usage_source,
                    "reserved_cost_usd": round(metered.reserved_cost_usd, 8),
                    "reserved_tokens": metered.reserved_tokens,
                    "budget": ledger.snapshot().as_dict(),
                },
            )

        output = {
            "type": "agent_output",
            "node_id": node_id,
            "model": used_model,
            "text": response.text,
            "input": node_input,
        }
        if response_format:
            output["json"] = _parse_json(response.text)
        return output
