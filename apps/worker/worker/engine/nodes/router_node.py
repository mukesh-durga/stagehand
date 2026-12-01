"""Router node — conditional control flow (distinct from adaptive MODEL routing).

Config:
    {"branches": [{"id": "billing", "label": "Billing", "condition": {...}}, ...],
     "default": "other",            # optional branch id used when nothing matches
     "mode": "first_match"}         # or "all_matches" (fan out to every match)

Outgoing edges carry ``sourceHandle`` = a branch id (or the default id). The
scheduler activates edges of selected branches and skips everything reachable
only through unselected ones. Conditions are evaluated against the router's
input (see ``engine.conditions``); nothing is executed as code.

A router without ``branches`` keeps the original pass-through behavior (all
outgoing edges active), so pre-existing workflows are unaffected.
"""

from __future__ import annotations

from typing import Any

from worker.engine.conditions import ConditionError, evaluate, validate
from worker.engine.context import ExecutionContext
from worker.engine.errors import EngineError
from worker.engine.nodes.base import NodeExecutor


class RouterConfigError(EngineError):
    """Malformed router configuration (bad branches or conditions)."""


class RouterNoMatchError(EngineError):
    """No branch matched and no default branch is configured."""


def parse_branches(config: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None, str]:
    branches = config.get("branches") or []
    default = config.get("default") or None
    mode = config.get("mode") or "first_match"
    if mode not in ("first_match", "all_matches"):
        raise RouterConfigError(f"unknown router mode {mode!r}")
    ids = [b.get("id") for b in branches]
    if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
        raise RouterConfigError("branch ids must be unique non-empty strings")
    for b in branches:
        try:
            validate(b.get("condition"))
        except ConditionError as exc:
            raise RouterConfigError(f"branch {b.get('id')!r}: {exc}") from exc
    return branches, default, mode


class RouterNode(NodeExecutor):
    node_type = "router"

    def execute(
        self, node: dict[str, Any], context: ExecutionContext, node_input: Any
    ) -> Any:
        config = node.get("config") or {}
        if not config.get("branches"):
            return {
                "type": "router_output",
                "node_id": node["id"],
                "mode": "pass_through",
                "selected": None,  # None = every outgoing edge stays active
                "input": node_input,
            }
        branches, default, mode = parse_branches(config)
        evaluations = {b["id"]: evaluate(b["condition"], node_input) for b in branches}
        matched = [b["id"] for b in branches if evaluations[b["id"]]]
        if mode == "first_match":
            matched = matched[:1]
        default_used = False
        if not matched:
            if default is None:
                raise RouterNoMatchError(
                    f"router {node['id']!r}: no branch matched and no default is configured"
                )
            matched, default_used = [default], True
        if context.emitter is not None:
            context.emitter.emit_branch_selected(
                node["id"], selected=matched, evaluations=evaluations, default_used=default_used
            )
        return {
            "type": "router_output",
            "node_id": node["id"],
            "mode": mode,
            "selected": matched,
            "evaluations": evaluations,
            "default_used": default_used,
            "input": node_input,  # routers are transparent for data
        }
