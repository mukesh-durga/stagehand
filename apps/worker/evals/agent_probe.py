"""Can the installed local models drive a dynamic tool-calling agent? (Phase 16)

Runs a small, fixed task set through the REAL engine (input -> agent with
``executionMode: tools`` -> output) on local Ollama models, once with native
tool calling and once with the validated structured-JSON fallback. Every agent
is offered the same three read-only tools (calculator, kb_search,
order_lookup), so choosing correctly matters, and two tasks need no tool at
all, which measures over-calling.

Per (model, mode, task) it records: whether the run finished, the termination
reason, the tools actually called, whether the expected tool set was used
(exactly / at least), unnecessary and invalid calls, whether the answer
contains the reference facts, model calls, tokens and wall-clock latency.

This is a capability probe on 8 tasks, not a benchmark: small n, one seed.
Results: ``evals/results/agent_probe.json``.

Usage (from apps/worker, with ``ollama serve`` running):
  .venv/bin/python -m evals.agent_probe --models qwen2.5:0.5b qwen2.5:3b llama3.2:3b
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from worker.ai.providers.ollama_provider import OllamaProvider
from worker.config import get_settings
from worker.engine.budget import BudgetLedger
from worker.engine.context import ExecutionContext
from worker.engine.nodes import agent_node
from worker.engine.orchestrator import execute_graph
from worker.engine.trace_emitter import TraceEmitter

RESULTS = Path(__file__).resolve().parent / "results" / "agent_probe.json"
TOOLS = ["calculator", "kb_search", "order_lookup"]
PROMPT = (
    "You are a customer-support agent. Use a tool only when you need information "
    "you do not have: kb_search for company policy, order_lookup for an order's "
    "status, calculator for arithmetic. Answer concisely."
)


@dataclass(frozen=True)
class ProbeTask:
    id: str
    question: str
    expected_tools: frozenset[str]
    must_contain: tuple[str, ...]  # case-insensitive facts the answer must state


TASKS = [
    ProbeTask("order_status", "What is the status of order A-1001?",
              frozenset({"order_lookup"}), ("shipped",)),
    ProbeTask("policy_annual", "Within how many days can an annual plan be fully refunded?",
              frozenset({"kb_search"}), ("30",)),
    ProbeTask("policy_rate_limit", "How many API requests per minute are allowed per key?",
              frozenset({"kb_search"}), ("600",)),
    ProbeTask("arithmetic", "What is 37 * 43 + 12?", frozenset({"calculator"}), ("1603",)),
    ProbeTask("two_orders", "Which costs more in total, order A-1003 or order A-1005?",
              # the order id alone is in the question; require the looked-up total
              frozenset({"order_lookup"}), ("A-1005", "310.75")),
    ProbeTask("order_and_policy",
              "Order A-1003 arrived damaged. What is its status, and how many days do I have to report it?",
              frozenset({"order_lookup", "kb_search"}), ("delivered", "7")),
    ProbeTask("no_tool_greeting", "Say hello to the customer in one short sentence.",
              frozenset(), ()),
    ProbeTask("no_tool_rewrite", "Rewrite this politely: 'send me my money now'.",
              frozenset(), ()),
]


def _graph(mode: str) -> dict[str, Any]:
    return {
        "nodes": [
            {"id": "in", "type": "input", "config": {}},
            {"id": "ag", "type": "agent", "config": {
                "modelPolicy": "cheap", "prompt": PROMPT, "executionMode": "tools",
                "allowedTools": TOOLS, "toolCallMode": mode, "maxIterations": 4,
                "maxToolCalls": 4, "onLimit": "final_answer", "maxRetries": 0,
                "temperature": 0, "maxTokens": 256, "timeoutMs": 120_000,
            }},
            {"id": "out", "type": "output", "config": {}},
        ],
        "edges": [{"id": "1", "source": "in", "target": "ag"},
                  {"id": "2", "source": "ag", "target": "out"}],
    }


def _agent_output(out: Any) -> dict[str, Any]:
    """Find the agent node's output inside the output node's payload."""
    if isinstance(out, dict):
        if out.get("type") == "agent_output":
            return out
        for v in out.values():
            found = _agent_output(v)
            if found:
                return found
    return {}


def run_one(provider: OllamaProvider, model: str, mode: str, task: ProbeTask) -> dict[str, Any]:
    settings = get_settings()
    settings.cheap_model_name = model
    agent_node.get_provider = lambda s=None: provider  # type: ignore[assignment]
    ctx = ExecutionContext(
        run_id=f"probe-{task.id}", workflow_id="probe", workflow_version_id="probe",
        input={"question": task.question}, run_config={}, max_steps=10, max_runtime_seconds=600,
        max_cost_usd=0.0, emitter=TraceEmitter("probe", "probe", "probe"), budget=BudgetLedger(),
        max_concurrency=1,
    )
    start = time.monotonic()
    error = None
    try:
        out = execute_graph(_graph(mode), ctx, ctx.emitter)
    except Exception as exc:  # noqa: BLE001 - a failed run is a recorded outcome
        out, error = None, f"{type(exc).__name__}: {exc}"
    latency = int((time.monotonic() - start) * 1000)

    agent = _agent_output(out)
    meta = agent.get("agent") or {}
    calls = meta.get("tool_calls") or []
    ok_calls = [c for c in calls if c.get("status") == "ok"]
    used = {c["name"] for c in ok_calls}
    text = str(agent.get("text") or "")
    events = ctx.emitter.events
    usage = ctx.node_usage.get("ag", {})
    return {
        "model": model, "mode": mode, "task": task.id,
        "completed": error is None,
        "error": error,
        "termination": meta.get("termination"),
        "tools_used": sorted(used),
        "expected_tools": sorted(task.expected_tools),
        "exact_tool_set": used == set(task.expected_tools),
        "covers_expected": set(task.expected_tools) <= used,
        "unnecessary_calls": sum(1 for c in ok_calls if c["name"] not in task.expected_tools),
        "invalid_or_rejected": sum(1 for c in calls if c.get("status") != "ok"),
        "invalid_actions": sum(1 for e in events if e.event_type == "agent_step"
                               and (e.metadata_json or {}).get("decision") == "invalid_action"),
        "answer_correct": all(s.lower() in text.lower() for s in task.must_contain) if text else False,
        "model_calls": int(usage.get("calls", 0)),
        "input_tokens": int(usage.get("input_tokens", 0)),
        "output_tokens": int(usage.get("output_tokens", 0)),
        "latency_ms": latency,
        "answer": text[:1000],
    }


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for key in sorted({(r["model"], r["mode"]) for r in rows}):
        rs = [r for r in rows if (r["model"], r["mode"]) == key]
        tool_rs = [r for r in rs if r["expected_tools"]]
        none_rs = [r for r in rs if not r["expected_tools"]]
        out.append({
            "model": key[0], "mode": key[1], "n": len(rs),
            "completed": sum(r["completed"] for r in rs),
            "covers_expected_tools": f"{sum(r['covers_expected'] for r in tool_rs)}/{len(tool_rs)}",
            "exact_tool_set": f"{sum(r['exact_tool_set'] for r in rs)}/{len(rs)}",
            "no_tool_tasks_without_calls": f"{sum(not r['tools_used'] for r in none_rs)}/{len(none_rs)}",
            "answer_correct_tool_tasks": f"{sum(r['answer_correct'] for r in tool_rs)}/{len(tool_rs)}",
            "unnecessary_calls": sum(r["unnecessary_calls"] for r in rs),
            "invalid_or_rejected_calls": sum(r["invalid_or_rejected"] for r in rs),
            "invalid_actions": sum(r["invalid_actions"] for r in rs),
            "median_latency_ms": sorted(r["latency_ms"] for r in rs)[len(rs) // 2],
            "mean_model_calls": round(sum(r["model_calls"] for r in rs) / len(rs), 2),
        })
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--modes", nargs="+", default=["native", "structured"])
    ap.add_argument("--base-url", default=get_settings().ollama_base_url)
    ap.add_argument("--rescore", action="store_true",
                    help="re-apply the answer checks to the saved answers (no model calls)")
    args = ap.parse_args()

    if args.rescore:
        data = json.loads(RESULTS.read_text())
        checks = {t.id: t.must_contain for t in TASKS}
        for r in data["rows"]:
            text = r["answer"]
            r["answer_correct"] = bool(text) and all(c.lower() in text.lower() for c in checks[r["task"]])
        data["summary"] = summarize(data["rows"])
        RESULTS.write_text(json.dumps(data, indent=2))
        for s in data["summary"]:
            print(json.dumps(s))
        return

    provider = OllamaProvider(args.base_url, timeout_s=300)
    rows: list[dict[str, Any]] = []
    for model in args.models:
        if not provider.is_available(model):
            raise SystemExit(f"model {model!r} is not available in Ollama")
        provider.generate(model=model, messages=[{"role": "user", "content": "hi"}], max_tokens=1)
        for mode in args.modes:
            for task in TASKS:
                row = run_one(provider, model, mode, task)
                rows.append(row)
                print(f"[{model} {mode}] {task.id}: tools={row['tools_used']} "
                      f"correct={row['answer_correct']} term={row['termination']} "
                      f"{row['latency_ms']}ms {row['error'] or ''}", flush=True)
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps({
        "description": "Phase 16 dynamic tool-calling probe: 8 tasks, temperature 0, one run each.",
        "tools_offered": TOOLS, "summary": summarize(rows), "rows": rows,
    }, indent=2))
    for s in summarize(rows):
        print(json.dumps(s))


if __name__ == "__main__":
    main()
