"""Adaptive model routing for agent steps (Phase 18).

``choose`` picks the model for an adaptive step and records the decision;
``finish`` records what happened. Policies: ``policies``; persistence and
statistics: ``store``; reward: ``reward``. See docs/routing.md.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from worker.ai.providers.base import ModelRateLimitError
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.ai.routing import store
from worker.ai.routing.policies import Arm, Decision, Policy, build_policy
from worker.engine.errors import BudgetExceededError, RunCancelledError
from worker.engine.run_store import LeaseLostError

__all__ = ["RoutedChoice", "choose", "finish", "classify_failure"]

logger = logging.getLogger(__name__)


@dataclass
class RoutedChoice:
    model: str
    policy: Policy
    route_key: str
    candidates: list[str]
    decision: Decision
    arms: dict[str, Arm]
    reused: bool = False
    recorded: bool = False
    started: float = field(default_factory=time.monotonic)


def _persistable(context: Any) -> bool:
    return store._uuid(context.run_id) is not None and (
        context.store is not None or context.db is not None)


def choose(context: Any, node_id: str, config: dict[str, Any], node_input: Any,
           settings: Any, cheap: str, strong: str) -> RoutedChoice:
    policy = build_policy(config.get("routingPolicy"), default_type=settings.routing_policy,
                          default_exploration=settings.ucb_exploration_weight)
    candidates = [cheap] if cheap == strong else [cheap, strong]
    labels = {"cheap": cheap, "strong": strong}
    route_key = f"{context.workflow_id}:{context.workflow_version_id}:{node_id}"
    arms = context.db_call(lambda db: store.load_arms(
        db, route_key, policy, candidates, pending_ttl_s=settings.routing_pending_ttl_s,
        unavailable_cooldown_s=settings.routing_unavailable_cooldown_s))
    decision = policy.select(arms, candidates, labels, node_input)
    choice = RoutedChoice(decision.model, policy, route_key, candidates, decision, arms)
    if _persistable(context):
        model, reused = context.db_write(lambda db: store.record_decision(
            db, run_id=context.run_id, node_id=node_id, workflow_id=context.workflow_id,
            workflow_version_id=context.workflow_version_id, route_key=route_key, policy=policy,
            candidates=candidates, decision=decision))
        choice.model, choice.reused, choice.recorded = model, reused, True
    return choice


def classify_failure(exc: BaseException) -> str:
    """Outcome of a step whose selected model did not produce the answer."""
    if isinstance(exc, (BudgetExceededError, LeaseLostError, RunCancelledError)):
        return "aborted"  # not the model's doing: no reward
    if isinstance(exc, (ModelNotAvailableError, ModelRateLimitError)):
        return "unavailable"  # an availability signal, not a quality signal
    return "failed"


def finish(context: Any, node_id: str, choice: RoutedChoice, outcome: str,
           answered_by: str | None) -> None:
    if not choice.recorded or choice.reused and outcome == "aborted":
        return
    usage = context.node_usage.get(node_id, {})
    latency_ms = int((time.monotonic() - choice.started) * 1000)
    try:
        context.db_write(lambda db: store.record_outcome(
            db, run_id=context.run_id, node_id=node_id, outcome=outcome, answered_by=answered_by,
            latency_ms=latency_ms, input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            cost_usd=float(usage.get("cost_usd", 0.0))))
    except Exception:  # noqa: BLE001 - best effort; see below
        # Lost lease: the new owner records its own attempt. DB trouble: the
        # step's own bookkeeping fails next and is classified there; this
        # decision stays pending and stops counting after the pending TTL.
        logger.warning("could not record routing outcome for %s/%s", context.run_id, node_id,
                       exc_info=True)
