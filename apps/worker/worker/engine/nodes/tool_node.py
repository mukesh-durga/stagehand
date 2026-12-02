"""Tool node — validated, policy-driven tool execution with receipts for side effects.

* Inputs are built from the upstream output plus explicit node config, then
  validated against the tool's input schema (invalid input is permanent).
* Config values may reference upstream fields with ``{{path.to.field}}``
  templates (dotted lookup only; nothing is evaluated).
* Read-only tools retry transient errors only; permanent errors fail at once.
* Side-effecting tools run through the receipt guard (``tools.receipts``) and
  require a durable execution context (lease + run store).
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from worker.engine.context import ExecutionContext
from worker.engine.errors import (
    IdempotencyConflictError,
    ReconciliationRequiredError,
    RunCancelledError,
)
from worker.engine.nodes.base import NodeExecutor
from worker.engine.retry_manager import RetryManager, RetryPolicy
from worker.engine.run_store import LeaseLostError
from worker.integrations.policy import authorize_tool
from worker.tools.base import ToolExecutionError, ToolInputError
from worker.tools.receipts import invoke_side_effect
from worker.tools.registry import ToolNotFoundError, get_tool

MAX_TOOL_INPUT_BYTES = 16_000
_TEMPLATE = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")
# Config keys that are node settings, never tool input.
_NODE_SETTINGS = {"toolName", "tool_name", "maxRetries", "timeoutMs", "timeout_ms", "label"}


def _summary(text: str, limit: int = 200) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + "…"


def _lookup(data: Any, path: str) -> Any:
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return ""
    return cur


def render(value: Any, node_input: Any) -> Any:
    """Substitute ``{{path}}`` references with upstream values (no evaluation).

    Strings, and strings nested in dicts/lists, are rendered."""
    if isinstance(value, dict):
        return {k: render(v, node_input) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, node_input) for v in value]
    if not isinstance(value, str):
        return value
    whole = _TEMPLATE.fullmatch(value.strip())
    if whole:
        return _lookup(node_input, whole.group(1))
    return _TEMPLATE.sub(lambda m: str(_lookup(node_input, m.group(1))), value)


def _build_tool_input(config: dict[str, Any], node_input: Any, fields: set[str]) -> dict[str, Any]:
    """Upstream output merged with explicit config (config wins), templated."""
    data: dict[str, Any] = dict(node_input) if isinstance(node_input, dict) else {"value": node_input}
    for key, value in config.items():
        if key in _NODE_SETTINGS or value is None:
            continue
        if key in fields or key in ("expression", "query", "input"):
            data[key] = render(value, node_input)
    return data


class ToolNode(NodeExecutor):
    node_type = "tool"

    def execute(
        self, node: dict[str, Any], context: ExecutionContext, node_input: Any
    ) -> Any:
        config = node.get("config") or {}
        node_id = node["id"]
        tool_name = config.get("toolName") or config.get("tool_name") or ""
        emitter = context.emitter

        # Unknown tool is a configuration error — not retryable.
        try:
            tool = get_tool(tool_name)
        except ToolNotFoundError as exc:
            if emitter is not None:
                emitter.emit_tool_failed(node_id, tool_name, str(exc))
            raise

        max_retries = min(int(config.get("maxRetries", tool.max_retries)), 5)
        timeout_ms = int(config.get("timeoutMs") or config.get("timeout_ms") or tool.timeout_ms)

        fields = set(tool.input_model.model_fields)
        try:
            raw_input = _build_tool_input(config, node_input, fields)
            # Inputs may be rendered from model output: bound them before use.
            if len(json.dumps(raw_input, default=str)) > MAX_TOOL_INPUT_BYTES:
                raise ToolInputError(
                    f"{tool_name}: input exceeds {MAX_TOOL_INPUT_BYTES} bytes"
                )
            tool_input = tool.validate_input(raw_input)
        except ToolExecutionError as exc:
            if emitter is not None:
                emitter.emit_tool_failed(node_id, tool_name, str(exc))
            raise

        result = run_tool_call(
            tool, tool_input, context, node_id, max_retries=max_retries, timeout_ms=timeout_ms
        )["result"]

        return {
            "type": "tool_output",
            "node_id": node_id,
            "tool_name": tool_name,
            "result": result,
        }


def run_tool_call(
    tool: Any,
    tool_input: dict[str, Any],
    context: ExecutionContext,
    node_id: str,
    *,
    call_index: int = 0,
    max_retries: int | None = None,
    timeout_ms: int | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one validated tool call with retries, receipts and trace events.

    Shared by tool nodes (``call_index`` 0) and dynamic agent loops (one
    ``call_index`` per logical call, stable across recovery).
    """
    emitter = context.emitter
    tool_name = tool.name
    try:
        authorize_tool(tool, context)  # account-restricted connections (Phase 25)
    except ToolExecutionError as exc:
        if emitter is not None:
            emitter.emit_tool_failed(node_id, tool_name, str(exc))
        raise
    max_retries = min(int(tool.max_retries if max_retries is None else max_retries), 5)
    timeout_ms = int(timeout_ms or tool.timeout_ms)
    meta = {
        "side_effect": tool.side_effect,
        "idempotency": tool.idempotency,
        "input_summary": _summary(str(tool_input)),
        "call_index": call_index,
        **(extra_meta or {}),
    }

    def on_attempt(attempt: int) -> None:
        if emitter is not None:
            emitter.emit_tool_called(node_id, tool_name, metadata={**meta, "attempt": attempt})

    def on_retry(attempt: int, exc: BaseException, delay_ms: int) -> None:
        if emitter is not None:
            emitter.emit_retry_scheduled(
                node_id,
                attempt=attempt,
                max_retries=max_retries,
                reason=str(exc),
                next_delay_ms=delay_ms,
                tool_name=tool_name,
            )

    receipt: dict[str, Any] = {}
    if tool.side_effect:
        if context.store is None or context.lease is None:
            raise ToolExecutionError(
                f"{tool_name} has side effects and requires durable execution (a run lease)"
            )

        def operation() -> dict[str, Any]:
            if context.cancel_event.is_set():
                raise RunCancelledError("run cancelled before side effect")
            guarded = invoke_side_effect(
                tool,
                tool_input,
                store=context.store,
                lease=context.lease,
                run_id=context.run_id,
                node_id=node_id,
                call_index=call_index,
            )
            receipt.update(id=guarded.receipt_id, reused=guarded.reused,
                           input_changed=guarded.input_changed)
            return guarded.result
    else:

        def operation() -> dict[str, Any]:
            if context.cancel_event.is_set():
                raise RunCancelledError("run cancelled before tool call")
            return tool.validate_output(tool.execute(tool_input))

    # A transactional side effect runs inside a fenced DB transaction that holds
    # the store lock and the receipt's row lock. A thread-level timeout would
    # abandon that transaction, which could still commit later (audit A-TL-4).
    # It runs inline instead, bounded inside Postgres by statement_timeout.
    inline = tool.side_effect and tool.idempotency == "transactional"
    rm = RetryManager(
        RetryPolicy(max_retries=max_retries, timeout_ms=0 if inline else timeout_ms),
        # Only read-only tools are interrupted on cancel. A side effect in flight
        # runs to its own timeout and records what actually happened: cutting
        # it off would make its outcome unknown (and need a human).
        cancel_event=None if tool.side_effect else context.cancel_event,
        on_attempt=on_attempt,
        on_retry=on_retry,
        # Permanent errors and safety stops are never retried.
        non_retryable=(
            ToolExecutionError,
            ReconciliationRequiredError,
            IdempotencyConflictError,
            LeaseLostError,
            RunCancelledError,
        ),
        retry_budget=context.retry_budget,
    )

    start = time.monotonic()
    try:
        result = rm.run(operation)
    except ReconciliationRequiredError as exc:
        if emitter is not None:
            emitter.emit_tool_reconciliation_required(
                node_id, tool_name, receipt_id=exc.receipt_id, reason=str(exc)
            )
        raise
    except Exception as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        if emitter is not None:
            emitter.emit_tool_failed(node_id, tool_name, str(exc), latency_ms=latency_ms)
        raise

    latency_ms = int((time.monotonic() - start) * 1000)
    if emitter is not None:
        if receipt.get("reused"):
            emitter.emit_tool_receipt_reused(
                node_id, tool_name, receipt_id=receipt["id"],
                input_changed=bool(receipt.get("input_changed")),
            )
        emitter.emit_tool_completed(
            node_id,
            tool_name,
            latency_ms=latency_ms,
            metadata={
                **meta,
                "result_summary": _summary(str(result)),
                "receipt_id": receipt.get("id"),
                "receipt_reused": bool(receipt.get("reused")),
            },
        )
    return {
        "result": result,
        "receipt_id": receipt.get("id"),
        "receipt_reused": bool(receipt.get("reused")),
    }
