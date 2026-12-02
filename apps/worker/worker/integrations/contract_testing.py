"""Reusable contract checks for tools, connectors and model providers.

Use them in a plugin's own tests::

    from worker.integrations.contract_testing import check_provider_contract, check_tool_contract
    check_tool_contract(MyTool())
    check_provider_contract(MyProvider(...), model="my-model")

Structural checks need nothing running. ``check_provider_contract`` makes one
real ``generate`` call.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel

from worker.ai.providers.base import ModelProvider, ModelResponse
from worker.tools.base import Tool

PROVIDER_CONTRACT = "stagehand.provider/v1"
TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")  # also valid as an OpenAI/Ollama function name
_VALID = {
    "natural": {"not_needed"},
    "transactional": {"not_needed"},
    "key": {"not_needed", "lookup"},
    "none": {"lookup", "manual"},
}


class ContractViolation(AssertionError):
    pass


def _fail(subject: str, problem: str) -> None:
    raise ContractViolation(f"{subject}: {problem}")


def check_tool_contract(tool: Tool) -> None:
    name = getattr(tool, "name", "")
    if not TOOL_NAME.fullmatch(name or ""):
        _fail(repr(name), "tool names are lowercase identifiers (≤ 64 chars)")
    if not (getattr(tool, "description", "") or "").strip():
        _fail(name, "needs a description (the model reads it)")
    for attr in ("input_model", "output_model"):
        model = getattr(tool, attr, None)
        if not (isinstance(model, type) and issubclass(model, BaseModel)):
            _fail(name, f"{attr} must be a Pydantic model")
    if tool.idempotency not in _VALID:
        _fail(name, f"unknown idempotency {tool.idempotency!r}")
    if tool.reconciliation not in _VALID[tool.idempotency]:
        _fail(name, f"reconciliation {tool.reconciliation!r} does not fit idempotency {tool.idempotency!r}")
    if not tool.side_effect and tool.idempotency != "natural":
        _fail(name, "read-only tools are 'natural'")
    if tool.side_effect and tool.idempotency == "natural":
        _fail(name, "a side-effecting tool must say how repeats are made safe")
    if tool.reconciliation == "lookup" and type(tool).reconcile is Tool.reconcile:
        _fail(name, "reconciliation 'lookup' needs reconcile()")
    if tool.side_effect and type(tool).execute_effect is Tool.execute_effect:
        _fail(name, "side-effecting tools implement execute_effect()")
    if not tool.side_effect and type(tool).execute is Tool.execute:
        _fail(name, "read-only tools implement execute()")
    if not 100 <= int(tool.timeout_ms) <= 600_000:
        _fail(name, "timeout_ms must be in [100, 600000]")
    if not 0 <= int(tool.max_retries) <= 5:
        _fail(name, "max_retries must be in [0, 5]")
    request = getattr(tool, "request_timeout_ms", None)
    if request is not None and int(request) > int(tool.timeout_ms):
        _fail(name, "request_timeout_ms must not exceed timeout_ms (the engine would abandon the call first)")
    try:
        json.dumps(tool.describe())
    except (TypeError, ValueError) as exc:
        _fail(name, f"describe() is not JSON-serialisable: {exc}")


def check_provider_contract(provider: ModelProvider, *, model: str, **generate_kwargs: Any) -> ModelResponse:
    """One real call; checks the response carries what budgets and traces need."""
    kind = getattr(provider, "kind", "")
    if not kind or kind == "unknown":
        _fail(type(provider).__name__, "set 'kind' (selects pricing and concurrency limits)")
    if getattr(provider, "contract", PROVIDER_CONTRACT) != PROVIDER_CONTRACT:
        _fail(kind, f"unsupported contract {provider.contract!r}")
    resp = provider.generate(model=model, messages=[{"role": "user", "content": "Reply with the word ok."}],
                             max_tokens=8, **generate_kwargs)
    if not isinstance(resp, ModelResponse):
        _fail(kind, "generate() must return ModelResponse")
    if not resp.model_name:
        _fail(kind, "model_name is required (traces, routing, pricing)")
    if resp.input_tokens < 0 or resp.output_tokens < 0 or resp.latency_ms < 0:
        _fail(kind, "token counts and latency are non-negative")
    if resp.estimated_cost_usd < 0:
        _fail(kind, "cost is non-negative")
    if not resp.usage_reported and (resp.input_tokens or resp.output_tokens):
        _fail(kind, "usage_reported=False means the counts are estimates; leave them 0 or report usage")
    if not resp.cost_source:
        _fail(kind, "cost_source says where the price came from (worker.ai.pricing)")
    if resp.tool_calls is not None:
        for call in resp.tool_calls:
            if not isinstance(call.get("name"), str) or not isinstance(call.get("arguments"), dict):
                _fail(kind, "tool_calls are [{name: str, arguments: dict}]")
    return resp
