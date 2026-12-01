"""Run every eval task on each local model and log real outcomes (Ollama).

For each (model, task): real inference at temperature 0 with a fixed seed,
measured wall-clock latency, provider-reported tokens, and a deterministic
reference score. Multi-step tasks run through the real Stagehand engine
(agent -> calculator tool -> output). Results are appended to
``evals/results/outcomes-<model>.jsonl`` and the run is resumable.

Usage (from apps/worker, with `ollama serve` running):
  .venv/bin/python -m evals.run_models --models qwen2.5:0.5b qwen2.5:3b
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from evals.dataset import Task, build_tasks
from evals.scorers import SCORERS
from worker.ai.providers.ollama_provider import OllamaProvider
from worker.config import get_settings
from worker.engine.budget import BudgetLedger
from worker.engine.context import ExecutionContext
from worker.engine.nodes import agent_node
from worker.engine.orchestrator import execute_graph
from worker.engine.trace_emitter import TraceEmitter

RESULTS = Path(__file__).resolve().parent / "results"
SEED = 7


def _workflow_graph() -> dict[str, Any]:
    schema = {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}
    return {
        "nodes": [
            {"id": "in", "type": "input", "config": {}},
            {"id": "plan", "type": "agent", "config": {
                "modelPolicy": "cheap", "maxRetries": 0, "maxTokens": 96, "temperature": 0,
                "responseFormat": schema,
                "prompt": ("Write ONE arithmetic expression (numbers and + - * / ( ) only) that "
                           "computes the answer to the user's question. Reply with JSON only: "
                           '{"expression": "<expression>"}'),
            }},
            {"id": "calc", "type": "tool", "config": {"toolName": "calculator", "expression": "{{json.expression}}"}},
            {"id": "out", "type": "output", "config": {}},
        ],
        "edges": [
            {"id": "1", "source": "in", "target": "plan"},
            {"id": "2", "source": "plan", "target": "calc"},
            {"id": "3", "source": "calc", "target": "out"},
        ],
    }


def run_direct(provider: OllamaProvider, model: str, task: Task) -> dict[str, Any]:
    start = time.monotonic()
    resp = provider.generate(
        model=model, messages=task.messages(), temperature=0.0,
        max_tokens=task.max_tokens, format=task.format, seed=SEED,
    )
    latency = int((time.monotonic() - start) * 1000)
    quality, fmt, detail = SCORERS[task.scorer](resp.text, task.expected, task.meta)
    return {"text": resp.text, "quality": quality, "format_ok": fmt, "detail": detail,
            "latency_ms": latency, "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens, "calls": 1}


def run_workflow(provider: OllamaProvider, model: str, task: Task) -> dict[str, Any]:
    settings = get_settings()
    settings.cheap_model_name = model  # the "cheap" policy resolves to the model under test
    agent_node.get_provider = lambda s=None: provider  # type: ignore[assignment]
    ctx = ExecutionContext(
        run_id=f"eval-{task.id}", workflow_id="eval", workflow_version_id="eval",
        input={"question": task.user}, run_config={}, max_steps=10, max_runtime_seconds=180,
        max_cost_usd=0.0, emitter=TraceEmitter("eval", "eval", "eval"), budget=BudgetLedger(),
        max_concurrency=1,
    )
    ctx.input = {"question": task.user}
    start = time.monotonic()
    try:
        out = execute_graph(_workflow_graph(), ctx, ctx.emitter)
        error = None
    except Exception as exc:  # noqa: BLE001 - a failed run scores 0
        out, error = None, f"{type(exc).__name__}: {exc}"
    latency = int((time.monotonic() - start) * 1000)
    quality, fmt, detail = SCORERS["workflow"](out, task.expected, task.meta)
    usage = ctx.node_usage.get("plan", {})
    return {"text": json.dumps(out, default=str)[:500], "quality": quality, "format_ok": fmt,
            "detail": {**detail, "error": error}, "latency_ms": latency,
            "input_tokens": int(usage.get("input_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)), "calls": int(usage.get("calls", 0))}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--limit", type=int, default=None, help="first N tasks (smoke)")
    ap.add_argument("--base-url", default=get_settings().ollama_base_url)
    args = ap.parse_args()

    tasks = build_tasks()
    if args.limit:
        tasks = tasks[: args.limit]
    provider = OllamaProvider(args.base_url, timeout_s=300)
    RESULTS.mkdir(parents=True, exist_ok=True)
    for model in args.models:
        if not provider.is_available(model):
            raise SystemExit(f"model {model!r} is not available in Ollama (ollama pull {model})")
        path = RESULTS / f"outcomes-{model.replace(':', '_').replace('/', '_')}.jsonl"
        done = set()
        if path.exists():
            done = {json.loads(line)["task_id"] for line in path.read_text().splitlines() if line.strip()}
        # Warm-up: the first call loads the model into memory; don't time it.
        provider.generate(model=model, messages=[{"role": "user", "content": "hi"}], max_tokens=1)
        with path.open("a") as fh:
            for i, task in enumerate(tasks):
                if task.id in done:
                    continue
                try:
                    res = (run_workflow if task.scorer == "workflow" else run_direct)(provider, model, task)
                except Exception as exc:  # noqa: BLE001 - provider failure scores 0, recorded
                    res = {"text": "", "quality": 0.0, "format_ok": False, "latency_ms": 0,
                           "input_tokens": 0, "output_tokens": 0, "calls": 0,
                           "detail": {"error": f"{type(exc).__name__}: {exc}"}}
                record = {"task_id": task.id, "category": task.category, "difficulty": task.difficulty,
                          "split": task.split, "model": model, **res}
                fh.write(json.dumps(record, default=str) + "\n")
                fh.flush()
                print(f"[{model}] {i + 1}/{len(tasks)} {task.id} q={res['quality']:.2f} "
                      f"{res['latency_ms']}ms", flush=True)


if __name__ == "__main__":
    main()
