"""Bounded dynamic agent execution: the model selects and calls approved tools.

One agent step (``executionMode: "tools"``) runs this loop:

    model call (with tool definitions) -> decision
      decision = final answer           -> done
      decision = tool requests          -> validate each against the allowlist
                                           and the tool's input schema, execute,
                                           append observations -> next model call

Bounds: ``maxIterations`` (model calls), ``maxToolCalls``, an optional node
token cap, a wall-clock deadline, plus the run's budget, steps and runtime.
On hitting a bound, ``onLimit`` decides: ``final_answer`` (one last call with
no tools) or ``fail`` (AgentLimitError).

Durability. Progress is checkpointed (fenced) inside the step:
  1. after each model decision: the requested calls, with their ``call_index``;
  2. after each tool call: its observation.
On recovery the loop resumes from the saved state: completed calls are never
re-run, decided-but-unfinished calls are executed with the SAME call_index and
arguments (side effects deduplicate through their receipts), and only a model
call whose decision was not yet saved is repeated (at-least-once).

Tool calling. ``native`` uses provider tool calling (Ollama, the scripted mock).
``structured`` asks for a JSON action ({"action": "tool"|"final", ...}) and
validates it; Ollama enforces the JSON shape with ``format``. ``auto`` picks
native when the provider supports it.

Only operational data is stored and traced: tool requests, observations and the
final answer. Free-form assistant text that accompanies tool requests is not
kept, and no reasoning is requested.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from worker.engine.context import ExecutionContext
from worker.engine.errors import AgentLimitError, AgentPolicyError, EngineError
from worker.engine.nodes.tool_node import MAX_TOOL_INPUT_BYTES, run_tool_call
from worker.engine.run_store import LeaseLostError
from worker.tools.base import ToolExecutionError
from worker.tools.registry import ToolNotFoundError, get_tool
from worker.engine import untrusted

STATE_KEY = "agent"
MAX_OBSERVATION_CHARS = 4000
_FORCE_FINAL = (
    "Tool use is finished for this task. Using only the information above, give "
    "your final answer now. Do not request tools."
)


@dataclass(frozen=True)
class AgentLimits:
    max_iterations: int = 4
    max_tool_calls: int = 4
    max_total_tokens: int | None = None
    deadline_s: float = 120.0
    on_limit: str = "final_answer"  # or "fail"
    max_rejections: int = 2

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "AgentLimits":
        def bounded(key: str, default: int, hi: int) -> int:
            return max(1, min(hi, int(cfg.get(key) or default)))

        tokens = cfg.get("maxAgentTokens")
        return cls(
            max_iterations=bounded("maxIterations", 4, 12),
            max_tool_calls=bounded("maxToolCalls", 4, 20),
            max_total_tokens=int(tokens) if tokens else None,
            deadline_s=max(1.0, min(600.0, float(cfg.get("agentTimeoutMs") or 120_000) / 1000)),
            on_limit="fail" if cfg.get("onLimit") == "fail" else "final_answer",
        )


class _Action(BaseModel):
    """Structured-fallback action schema (validated; never evaluated)."""

    action: str = Field(pattern="^(tool|final)$")
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    answer: str | None = None


_ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["tool", "final"]},
        "tool": {"type": "string"},
        "arguments": {"type": "object"},
        "answer": {"type": "string"},
    },
    "required": ["action"],
}


def tool_definitions(names: list[str]) -> list[dict[str, Any]]:
    defs = []
    for name in names:
        tool = get_tool(name)
        schema = tool.input_model.model_json_schema()
        schema.pop("title", None)
        defs.append({"type": "function", "function": {
            "name": tool.name, "description": tool.description, "parameters": schema}})
    return defs


def _structured_instructions(defs: list[dict[str, Any]]) -> str:
    lines = [
        "You can use these tools. Reply with ONE JSON object and nothing else:",
        '  {"action": "tool", "tool": "<name>", "arguments": {...}}  to call a tool, or',
        '  {"action": "final", "answer": "<your answer>"}  when you can answer.',
        "Tools:",
    ]
    for d in defs:
        fn = d["function"]
        props = fn["parameters"].get("properties", {})
        args = ", ".join(f"{k}: {v.get('type', 'any')}" for k, v in props.items())
        lines.append(f"- {fn['name']}({args}): {fn['description']}")
    return "\n".join(lines)


def _observation(payload: Any) -> str:
    text = json.dumps(payload, default=str)
    return text if len(text) <= MAX_OBSERVATION_CHARS else text[:MAX_OBSERVATION_CHARS] + '..."(truncated)"'


def _decide(response: Any, mode: str) -> tuple[str, list[dict[str, Any]], str | None]:
    """-> (kind, tool_requests, final_text). kind: final | tools | invalid."""
    if mode == "native":
        calls = response.tool_calls or []
        if calls:
            return "tools", [{"name": c.get("name", ""), "arguments": c.get("arguments") or {}} for c in calls], None
        return "final", [], response.text or ""
    from worker.engine.nodes.agent_node import _parse_json  # local: avoid cycle

    data = _parse_json(response.text or "")
    try:
        act = _Action.model_validate(data)
    except ValidationError:
        return "invalid", [], None
    if act.action == "final":
        return "final", [], act.answer or ""
    if not act.tool:
        return "invalid", [], None
    return "tools", [{"name": act.tool, "arguments": act.arguments}], None


def run_agent_loop(
    *,
    node_id: str,
    context: ExecutionContext,
    node_input: Any,
    prompt: str,
    allowed_tools: list[str],
    limits: AgentLimits,
    mode: str,
    invoke: Callable[..., Any],
    native_supported: bool,
) -> dict[str, Any]:
    """Run the loop. ``invoke(messages, *, tools, fmt, iteration)`` performs one
    metered model call (retries, fallback, model trace events) and returns the
    ModelResponse."""
    emitter = context.emitter
    allowed = []
    for name in allowed_tools:
        try:
            tool = get_tool(name)
        except ToolNotFoundError:
            continue  # validated at save time; ignore stale names defensively
        allowed.append(tool.name)
    if mode == "auto":
        mode = "native" if native_supported else "structured"
    defs = tool_definitions(allowed)

    state = context.node_progress(node_id, STATE_KEY)
    resumed = state is not None
    if state is None:
        system = prompt
        if mode == "structured":
            system = f"{prompt}\n\n{_structured_instructions(defs)}"
        user = node_input if isinstance(node_input, str) else json.dumps(node_input, default=str)
        if untrusted.from_uploads(node_input):  # audit M-2
            user = untrusted.fence(user)
            system = f"{system}\n\n{untrusted.SYSTEM_NOTE}"
        state = {
            "v": 1, "mode": mode, "iteration": 0, "tool_calls": 0, "rejections": 0, "tokens": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "pending": [], "calls": [],
        }
    if emitter is not None and resumed:
        emitter.emit("agent_resumed", "running", node_id=node_id, metadata={
            "iteration": state["iteration"], "tool_calls": state["tool_calls"],
            "pending": [p["index"] for p in state["pending"]]})

    started = time.monotonic()
    termination = "final_answer"

    def save() -> None:
        context.save_node_progress(node_id, STATE_KEY, state)

    def execute_pending() -> None:
        while state["pending"]:
            req = state["pending"][0]
            obs = _run_request(req, context=context, node_id=node_id, allowed=allowed,
                               state=state, limits=limits)
            state["messages"].append({"role": "tool", "tool_name": req["name"], "content": _observation(obs)})
            state["pending"].pop(0)
            save()

    final_text: str | None = None
    while final_text is None:
        execute_pending()
        if context.cancel_event.is_set():
            from worker.engine.errors import RunCancelledError

            raise RunCancelledError("run cancelled during agent loop")
        out_of = _exhausted(state, limits, started)
        if out_of in ("tokens", "deadline") and limits.on_limit == "fail":
            raise AgentLimitError(f"agent {node_id}: {out_of} limit reached")
        if state["iteration"] >= limits.max_iterations:
            raise AgentLimitError(f"agent {node_id}: no final answer within {limits.max_iterations} model calls")
        last_call = state["iteration"] == limits.max_iterations - 1
        # Tool budget spent: always ask for the answer (no tools offered).
        # Last model call: answer now under "final_answer"; under "fail" the
        # model gets its tools and failing to finish is an error.
        force_final = bool(out_of) or (last_call and limits.on_limit == "final_answer")
        if force_final:
            termination = "limit_final_answer"
            messages = [*state["messages"], {"role": "user", "content": _FORCE_FINAL}]
            tools = None
            fmt = None
        else:
            messages = state["messages"]
            tools = defs if (mode == "native" and defs) else None
            fmt = _ACTION_SCHEMA if mode == "structured" else None

        response = invoke(messages, tools=tools, fmt=fmt, iteration=state["iteration"])
        state["iteration"] += 1
        state["tokens"] += int(response.input_tokens or 0) + int(response.output_tokens or 0)
        if force_final:
            kind, requests, text = "final", [], response.text or ""
            if mode == "structured":  # the model may still answer in the JSON shape
                k2, _, t2 = _decide(response, "structured")
                if k2 == "final":
                    text = t2 or text
        else:
            kind, requests, text = _decide(response, mode)
            if kind == "tools" and last_call:
                raise AgentLimitError(
                    f"agent {node_id}: still requesting tools after {limits.max_iterations} model calls")

        if kind == "final":
            final_text = text or ""
            if emitter is not None:
                emitter.emit("agent_step", "success", node_id=node_id, metadata={
                    "iteration": state["iteration"], "decision": "final", "mode": mode,
                    "forced": force_final})
            break
        if kind == "invalid":
            state["rejections"] += 1
            # Keep the (truncated) invalid reply so the model sees its own
            # attempt, then correct it.
            state["messages"].append({"role": "assistant", "content": (response.text or "")[:200]})
            state["messages"].append({"role": "user", "content":
                "Your reply was not a valid JSON action. Reply with exactly one JSON object as instructed."})
            if emitter is not None:
                emitter.emit("agent_step", "running", node_id=node_id, metadata={
                    "iteration": state["iteration"], "decision": "invalid_action", "mode": mode})
            if state["rejections"] > limits.max_rejections + 1:
                raise AgentLimitError(f"agent {node_id}: model kept producing invalid actions")
            save()
            continue

        # Decision: tool requests. Assign stable call indices, then persist the
        # decision BEFORE executing anything (see module docstring).
        assistant = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": r["name"], "arguments": r["arguments"]}} for r in requests]}
        state["messages"].append(assistant)
        for r in requests:
            state["pending"].append({"index": len(state["calls"]) + len(state["pending"]),
                                     "name": r["name"], "arguments": r["arguments"]})
        if emitter is not None:
            emitter.emit("agent_step", "running", node_id=node_id, metadata={
                "iteration": state["iteration"], "decision": "tool_calls", "mode": mode,
                "tools": [r["name"] for r in requests],
                "call_indices": [p["index"] for p in state["pending"]]})
        save()

    from worker.engine.nodes.agent_node import _parse_json

    answer_json = _parse_json(final_text or "")
    return {
        "text": final_text or "",
        "json": answer_json,
        "iterations": state["iteration"],
        "tool_calls": [
            {k: c.get(k) for k in ("index", "name", "arguments", "status", "summary")}
            for c in state["calls"]
        ],
        "termination": termination,
        "mode": mode,
        "tokens": state["tokens"],
        "resumed": resumed,
    }


def _exhausted(state: dict[str, Any], limits: AgentLimits, started: float) -> str | None:
    if state["tool_calls"] >= limits.max_tool_calls:
        return "tool_calls"
    if limits.max_total_tokens is not None and state["tokens"] >= limits.max_total_tokens:
        return "tokens"
    if time.monotonic() - started > limits.deadline_s:
        return "deadline"
    return None


def _run_request(
    req: dict[str, Any],
    *,
    context: ExecutionContext,
    node_id: str,
    allowed: list[str],
    state: dict[str, Any],
    limits: AgentLimits,
) -> dict[str, Any]:
    """Validate and execute one requested call; return the observation."""
    emitter = context.emitter
    name, args, index = req["name"], req.get("arguments") or {}, req["index"]
    record = {"index": index, "name": name, "arguments": args}

    def reject(reason: str, *, policy: bool) -> dict[str, Any]:
        record.update(status="rejected", summary=reason)
        state["calls"].append(record)
        if emitter is not None:
            emitter.emit("tool_request_rejected", "failed", node_id=node_id, tool_name=name[:100],
                         error_message=reason, metadata={"call_index": index, "policy": policy})
        if policy:
            state["rejections"] += 1
            if state["rejections"] > limits.max_rejections:
                raise AgentPolicyError(
                    f"agent {node_id}: repeated requests for tools outside its allowlist ({name!r})")
        return {"error": reason}

    if name not in allowed:
        return reject(f"tool {name!r} is not available to this agent; available: {allowed}", policy=True)
    if state["tool_calls"] >= limits.max_tool_calls:
        return reject("tool-call limit reached; give your final answer", policy=False)
    tool = get_tool(name)
    # Identical call already answered in this step: reuse, don't repeat.
    for prev in state["calls"]:
        if prev.get("name") == name and prev.get("arguments") == args and prev.get("status") == "ok":
            state["tool_calls"] += 1
            record.update(status="ok", summary="duplicate request: earlier result reused",
                          observation=prev.get("observation"))
            state["calls"].append(record)
            return prev.get("observation") or {}
    state["tool_calls"] += 1
    try:
        if len(json.dumps(args, default=str)) > MAX_TOOL_INPUT_BYTES:
            raise ToolExecutionError(f"{name}: arguments exceed {MAX_TOOL_INPUT_BYTES} bytes")
        tool_input = tool.validate_input(args)
    except ToolExecutionError as exc:
        record.update(status="invalid_arguments", summary=str(exc)[:300])
        state["calls"].append(record)
        if emitter is not None:
            emitter.emit_tool_failed(node_id, name, str(exc))
        return {"error": f"invalid arguments: {str(exc)[:300]}"}
    try:
        out = run_tool_call(tool, tool_input, context, node_id, call_index=index,
                            extra_meta={"agent_call": True})
    except (LeaseLostError, EngineError):
        raise  # lease loss, cancellation, budget, reconciliation: stop the step
    except Exception as exc:  # noqa: BLE001 - a failed call is an observation, not a crash
        # Permanent tool errors, exhausted transient retries, timeouts: the model
        # sees the error and may try something else (still bounded).
        record.update(status="failed", summary=str(exc)[:300])
        state["calls"].append(record)
        return {"error": str(exc)[:300]}
    result = out["result"]
    record.update(status="ok", summary=_observation(result)[:300], observation=result,
                  receipt_id=out.get("receipt_id"))
    state["calls"].append(record)
    return result
