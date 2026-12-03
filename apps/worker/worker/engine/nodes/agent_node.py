"""Agent node — model call with retry + fallback, emitting model trace events."""

import json
from typing import Any

from worker.ai.model_router import get_provider, resolve_model_name
from worker.ai.providers.base import ModelResponse
from worker.ai.providers.mock_provider import MockModelProvider
from worker.ai import routing
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine import untrusted
from worker.engine.errors import BudgetExceededError, RunCancelledError
from worker.engine.metering import MeteredResult, metered_generate
from worker.engine.nodes.base import NodeExecutor
from worker.engine.nodes.tool_node import render
from worker.engine.retry_manager import RetryManager, RetryPolicy
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.engine.run_store import LeaseLostError
from worker.quota_ledger import QuotaExceededError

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
        """Resource routing (Phase 45c), then the model call.

        ``resourceMode``: ``free_only`` (default) uses Stagehand-hosted models;
        ``byok_only`` uses a credential the user enabled for automatic use;
        ``auto`` uses hosted models and moves to such a credential only when
        the hosted-model quota is exhausted or the hosted model is unavailable.
        A step that names ``credentialId`` always uses exactly that credential.
        """
        config = node.get("config") or {}
        if config.get("credentialId"):
            return self._execute(node, context, node_input)
        from worker.engine.nodes.media_common import resource_mode

        mode = resource_mode(config, context)
        if mode == "free_only":
            return self._execute(node, context, node_input)
        if mode == "byok_only":
            return self._execute(self._with_credential(node, context, mode, None), context, node_input)
        try:
            return self._execute(node, context, node_input)
        except (QuotaExceededError, ModelNotAvailableError) as exc:
            if isinstance(exc, QuotaExceededError) and exc.scope.startswith("credential:"):
                raise
            try:
                switched = self._with_credential(node, context, mode, exc)
            except Exception:  # noqa: BLE001 - no authorised credential: the original error stands
                raise exc from None
            return self._execute(switched, context, node_input)

    def _with_credential(self, node: dict[str, Any], context: ExecutionContext, mode: str,
                         cause: BaseException | None) -> dict[str, Any]:
        """The step, bound to the first credential authorised for automatic use."""
        from worker.ai import resource_router

        plan = resource_router.plan(["text_generation"], mode="byok_only", owner_id=context.owner_id)
        cand = plan.candidates[0]
        if context.emitter is not None:
            meta = plan.report()
            meta["resource_mode"] = mode
            context.emitter.emit("capability_filtered", "success", node_id=node["id"], model_name=cand.model,
                                 metadata=meta)
            if cause is not None:
                context.emitter.emit("resource_switched", "success", node_id=node["id"], model_name=cand.model,
                                     metadata={"from_resource": "free", "selected_resource": "byok",
                                               "selected_model": cand.model,
                                               "provider_connection_id": cand.credential_id,
                                               "reason": f"hosted models cannot serve: {cause}"[:300]})
        cfg = dict(node.get("config") or {})
        cfg["credentialId"] = cand.credential_id
        cfg.pop("model", None)  # the credential's own default models apply
        cfg.pop("fallbackModel", None)
        return {**node, "config": cfg}

    def _execute(
        self, node: dict[str, Any], context: ExecutionContext, node_input: Any
    ) -> Any:
        config = node.get("config") or {}
        node_id = node["id"]
        policy = config.get("modelPolicy") or config.get("model_policy") or "adaptive"
        settings = get_settings()
        # A pinned model (validated at save time) overrides the policy: the agent
        # always calls exactly that model, e.g. an installed Ollama model.
        pinned = config.get("model")
        # A personal provider credential (BYOK): authorised and opened now, at
        # execution time; model names come from the step or the credential.
        state: dict[str, Any] = {}
        names = {"cheap": resolve_model_name("cheap", settings), "strong": resolve_model_name("strong", settings)}
        if config.get("credentialId"):
            from worker.ai.providers import byok

            prov = byok.provider_for(config["credentialId"], context.owner_id)
            state["provider"] = prov
            dm = prov.info.default_models
            names = {"cheap": dm.get("light") or dm.get("strong") or "", "strong": dm.get("strong") or dm.get("light") or ""}
            if not (isinstance(pinned, str) and pinned.strip()) and not names["cheap"]:
                raise byok.CredentialUnavailableError(
                    f"credential '{prov.info.label}' has no default models: pin a model on the step or set "
                    "the credential's light/strong models")
        if isinstance(pinned, str) and pinned.strip():
            return self._run(node, context, node_input, pinned.strip(), state)
        if policy != "adaptive":
            return self._run(node, context, node_input, names["strong" if policy == "strong" else "cheap"], state)

        choice = routing.choose(context, node_id, config, node_input, settings, names["cheap"], names["strong"])
        if context.emitter is not None:
            context.emitter.emit_routing_decision(
                node_id,
                route_key=choice.route_key,
                policy=choice.policy.name,
                selected_model=choice.model,
                candidate_models=choice.candidates,
                ucb_scores=choice.decision.scores,
                reason="recovered: reusing the recorded decision" if choice.reused else choice.decision.reason,
                exploration_weight=float(choice.policy.params().get("exploration", 0.0)),
                policy_params=choice.policy.params(),
                arms={m: {"n": round(a.n, 4), "mean": round(a.mean, 4), "pending": a.pending,
                          "unavailable": a.unavailable} for m, a in choice.arms.items()},
            )
        try:
            output = self._run(node, context, node_input, choice.model, state)
        except BaseException as exc:
            routing.finish(context, node_id, choice, routing.classify_failure(exc), None)
            raise
        primary_error = state.get("primary_error")
        outcome = routing.classify_failure(primary_error) if primary_error else "completed"
        routing.finish(context, node_id, choice, outcome, output.get("model"))
        return output

    def _run(
        self, node: dict[str, Any], context: ExecutionContext, node_input: Any,
        model_name: str, state: dict[str, Any],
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
        byok_provider = state.get("provider")
        provider = byok_provider or get_provider(settings)

        # Test-only deterministic failure triggers (mock provider only).
        if isinstance(provider, MockModelProvider):
            provider.fail_times = int(config.get("failTimes") or 0)
            provider.force_failure = bool(config.get("forceFailure") or False)
            # A slow, abortable call (cancellation and live-view tests/demos).
            provider.delay_ms = int(config.get("mockDelayMs") or provider.delay_ms)

        if isinstance(provider, MockModelProvider):
            provider.plan = list(config.get("mockPlan") or [])  # scripted tool use (tests/demos)

        ledger = context.budget
        current_attempt = {"n": 0}

        def invoke(
            messages: list[dict[str, Any]],
            *,
            tools: list[dict[str, Any]] | None = None,
            fmt: Any = None,
            iteration: int | None = None,
        ) -> tuple[ModelResponse, MeteredResult, str]:
            """One logical model call: retries, optional fallback, metering,
            usage and model trace events. Returns (response, metered, model)."""
            fmt = fmt if fmt is not None else response_format

            def on_attempt(attempt: int) -> None:
                current_attempt["n"] = attempt

            def make_on_start(model: str, fallback: bool):
                def _on_start() -> None:
                    if emitter is not None:
                        meta = {
                            "model_policy": policy,
                            "attempt": current_attempt["n"],
                            "fallback": fallback,
                            "prompt_summary": _summary(prompt),
                        }
                        if byok_provider is not None:  # ids only: never the key
                            meta.update(provider_kind=byok_provider.kind, provider_connection_id=byok_provider.info.id)
                        if iteration is not None:
                            meta.update(iteration=iteration + 1, tools_offered=len(tools or []))
                        emitter.emit_model_called(node_id, model, metadata=meta)

                return _on_start

            def on_retry(attempt: int, exc: BaseException, delay_ms: int) -> None:
                if emitter is not None:
                    emitter.emit_retry_scheduled(
                        node_id, attempt=attempt, max_retries=max_retries,
                        reason=str(exc), next_delay_ms=delay_ms, model_name=model_name,
                    )

            def call(prov: Any, model: str, label: str, fallback: bool):
                # Every attempt (retry or fallback) reserves budget independently.
                def attempt() -> MeteredResult:
                    if context.cancel_event.is_set():
                        raise RunCancelledError("run cancelled before model call")
                    extra: dict[str, Any] = {}
                    if fmt and getattr(prov, "kind", "") == "ollama":
                        extra["format"] = fmt
                    if tools:
                        extra["tools"] = tools
                    return metered_generate(
                        ledger, prov, model=model, messages=messages, temperature=temperature,
                        max_tokens=max_tokens, node_id=node_id, label=label,
                        on_start=make_on_start(model, fallback), slot_timeout_s=timeout_ms / 1000,
                        **extra,
                    )

                return attempt

            rm = RetryManager(
                RetryPolicy(max_retries=max_retries, timeout_ms=timeout_ms),
                on_attempt=on_attempt,
                on_retry=on_retry,
                # A budget refusal is final: retrying or falling back cannot fit.
                # Losing the lease means another worker owns the run: stop.
                non_retryable=(
                    BudgetExceededError, LeaseLostError, RunCancelledError, ModelNotAvailableError,
                    QuotaExceededError,
                ),
                retry_budget=context.retry_budget,
                cancel_event=context.cancel_event,  # aborts the in-flight call (Phase 17)
            )
            try:
                metered: MeteredResult = rm.run(call(provider, model_name, "primary", False))
                used = model_name
            except (BudgetExceededError, LeaseLostError, RunCancelledError, QuotaExceededError):
                raise  # a fallback cannot fit either
            except Exception as primary_exc:
                if not fallback_model:
                    raise
                state.setdefault("primary_error", primary_exc)  # the routed model did not answer
                if byok_provider is not None:
                    # Same credential: the platform's own models are never a fallback for a user's key.
                    dm = byok_provider.info.default_models
                    fb_provider = byok_provider
                    fb_model = {"cheap": dm.get("light"), "adaptive": dm.get("light"), "strong": dm.get("strong")}.get(
                        str(fallback_model)) or str(fallback_model)
                else:
                    fb_provider, fb_model = _resolve_fallback(str(fallback_model), settings)
                if isinstance(fb_provider, MockModelProvider):
                    fb_provider.plan = list(config.get("mockPlan") or [])
                if emitter is not None:
                    emitter.emit_fallback_used(node_id, fallback_model=fb_model, reason=str(primary_exc))
                # Single fallback attempt (with timeout, no further retries).
                fb_rm = RetryManager(
                    RetryPolicy(max_retries=0, timeout_ms=timeout_ms),
                    on_attempt=on_attempt,
                    non_retryable=(BudgetExceededError, LeaseLostError, RunCancelledError, QuotaExceededError),
                    cancel_event=context.cancel_event,
                )
                metered = fb_rm.run(call(fb_provider, fb_model, "fallback", True))
                used = metered.response.model_name or fb_model

            response: ModelResponse = metered.response
            context.record_usage(
                node_id, input_tokens=response.input_tokens,
                output_tokens=response.output_tokens, cost_usd=response.estimated_cost_usd,
            )
            if emitter is not None:
                meta = {
                    "output_summary": _summary(response.text),
                    "cost_source": response.cost_source,
                    "usage_source": metered.usage_source,
                    "reserved_cost_usd": round(metered.reserved_cost_usd, 8),
                    "reserved_tokens": metered.reserved_tokens,
                    "budget": ledger.snapshot().as_dict(),
                }
                if iteration is not None:
                    meta.update(iteration=iteration + 1,
                                tool_requests=[c.get("name") for c in (response.tool_calls or [])])
                emitter.emit_model_completed(
                    node_id, response.model_name, input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    estimated_cost_usd=response.estimated_cost_usd,
                    latency_ms=response.latency_ms, metadata=meta,
                )
            last_used["model"] = used
            return response, metered, used

        last_used: dict[str, str] = {"model": model_name}

        if (config.get("executionMode") or "single") == "tools":
            from worker.engine.agent_loop import AgentLimits, run_agent_loop

            result = run_agent_loop(
                node_id=node_id,
                context=context,
                node_input=node_input,
                prompt=prompt,
                allowed_tools=(untrusted.check_tools(list(config.get("allowedTools") or []), config)
                               if untrusted.from_uploads(node_input) else list(config.get("allowedTools") or [])),
                limits=AgentLimits.from_config(config),
                mode=str(config.get("toolCallMode") or "auto"),
                invoke=lambda msgs, **kw: invoke(msgs, **kw)[0],
                native_supported=bool(getattr(provider, "supports_native_tools", False)),
            )
            output = {
                "type": "agent_output",
                "node_id": node_id,
                "model": last_used["model"],
                "text": result["text"],
                "input": node_input,
                "agent": {k: result[k] for k in (
                    "iterations", "tool_calls", "termination", "mode", "tokens", "resumed")},
            }
            if result["json"] is not None or response_format:
                output["json"] = result["json"]
            return output

        template = config.get("inputTemplate")
        user_content = str(render(template, node_input)) if template else _stringify(node_input)
        system = prompt
        if untrusted.from_uploads(node_input):  # audit M-2
            user_content = untrusted.fence(user_content)
            system = f"{prompt}\n\n{untrusted.SYSTEM_NOTE}"
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ]
        response, metered, used_model = invoke(messages)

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
