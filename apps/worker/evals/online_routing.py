"""ONLINE routing experiment (Phase 18): real inference, real policy updates.

Every step runs a real Stagehand agent step (``execute_graph``) on local
Ollama. The step's routing decision is made by the production policy from
statistics in the real ``routing_decisions`` table. Its outcome and the
reference-scored quality are written back through the production store, and
the next step's decision reads them. No logged answer is reused.

Workload: one agent step serves a stream that shifts from "easy" categories,
where the small model is about as good and faster (extraction,
json_generation, summarization), to "hard" ones, where the larger model is
much better (tool_calling, reasoning). There are 40 tasks per phase, sampled
once (seed 7). Each seed shuffles the order within each phase; every learning
policy sees the same orders.

Policies and parameters were fixed BEFORE this run, from the simulation
matched to this horizon (evals/results/routing_sim.json, "matched"):
  ucb1 c=0.5 (Phase 18 default), ucb1 c=1 (previous default),
  sliding_window_ucb W=20 c=0.5, discounted_ucb gamma=0.95 c=0.5.
Baselines: always_cheap, always_strong, and rule (the offline experiment's
category table, fixed before results). Their decisions do not depend on the
order, so they run once over the task set.

Isolation: each (policy, seed) uses its own workflow id, so its own route key.
Regret uses the per-task rewards measured by the always_* runs as
counterfactuals (temperature 0; latency varies run to run, noted).

Usage (from apps/worker; Postgres up, ``ollama serve`` running):
  .venv/bin/python -m evals.online_routing --seeds 3
Rows are appended to evals/results/online_routing_rows.jsonl (resumable: rerun
the same command). ``--fresh`` starts over and also deletes the experiment's
decision rows, so a rerun cannot inherit statistics. The summary goes to
evals/results/online_routing.json.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from evals.dataset import build_tasks
from evals.routing_experiment import RULE_TABLE
from evals.scorers import SCORERS
from worker.ai.routing import store
from worker.ai.routing.reward import RewardConfig
from worker.config import get_settings
from worker.db import SessionLocal
from worker.engine.budget import BudgetLedger
from worker.engine.context import ExecutionContext
from worker.engine.orchestrator import execute_graph
from worker.engine.trace_emitter import TraceEmitter
from worker.models import RoutingDecision

RESULTS = Path(__file__).resolve().parent / "results"
ROWS = RESULTS / "online_routing_rows.jsonl"
EASY = ("extraction", "json_generation", "summarization")
HARD = ("tool_calling", "reasoning")
PER_PHASE = 40
NAMESPACE = uuid.UUID("5f1d3a4e-18a0-4c39-9d3e-0b6f6c1f8a18")

LEARNING = {
    "ucb1_c0.5": {"type": "ucb1", "exploration": 0.5},
    "ucb1_c1": {"type": "ucb1", "exploration": 1.0},
    "sliding_w20_c0.5": {"type": "sliding_window_ucb", "window": 20, "exploration": 0.5},
    "discounted_g0.95_c0.5": {"type": "discounted_ucb", "gamma": 0.95, "exploration": 0.5},
}
BASELINES = {
    "always_cheap": {"type": "always_cheap"},
    "always_strong": {"type": "always_strong"},
    "rule": {"type": "rule", "default": "cheap", "rules": [{
        "when": {"field": "task_type", "op": "in",
                 "value": sorted(c for c, arm in RULE_TABLE.items() if arm == "strong")},
        "model": "strong"}]},
}


def task_set() -> tuple[list[Any], list[Any]]:
    tasks = [t for t in build_tasks() if t.scorer != "workflow"]
    rng = random.Random(7)
    easy = rng.sample([t for t in tasks if t.category in EASY], PER_PHASE)
    hard = rng.sample([t for t in tasks if t.category in HARD], PER_PHASE)
    return easy, hard


def stream(seed: int | None) -> list[Any]:
    easy, hard = task_set()
    if seed is None:
        return easy + hard
    rng = random.Random(seed)
    return rng.sample(easy, len(easy)) + rng.sample(hard, len(hard))


def graph(task: Any, policy: dict[str, Any]) -> dict[str, Any]:
    cfg = {"modelPolicy": "adaptive", "routingPolicy": policy, "prompt": task.system,
           "inputTemplate": "{{question}}", "temperature": 0, "maxTokens": task.max_tokens,
           "maxRetries": 0, "timeoutMs": 120_000}
    if task.format is not None:
        cfg["responseFormat"] = task.format
    return {"nodes": [{"id": "in", "type": "input", "config": {}},
                      {"id": "ag", "type": "agent", "config": cfg},
                      {"id": "out", "type": "output", "config": {}}],
            "edges": [{"id": "1", "source": "in", "target": "ag"},
                      {"id": "2", "source": "ag", "target": "out"}]}


def run_step(name: str, policy: dict[str, Any], seed: int | None, step: int, task: Any,
             reward: RewardConfig) -> dict[str, Any]:
    wf = uuid.uuid5(NAMESPACE, f"{name}|{seed}")
    run_id = uuid.uuid4()
    with SessionLocal() as db:
        ctx = ExecutionContext(
            run_id=str(run_id), workflow_id=str(wf), workflow_version_id=str(wf),
            input={"task_type": task.category, "question": task.user}, run_config={},
            max_steps=10, max_runtime_seconds=300, max_cost_usd=0.0,
            emitter=TraceEmitter(str(run_id), str(wf), str(wf)), budget=BudgetLedger(), db=db,
        )
        start = time.monotonic()
        error = None
        try:
            execute_graph(graph(task, policy), ctx, ctx.emitter)
        except Exception as exc:  # noqa: BLE001 - a failed step is an observation
            error = f"{type(exc).__name__}: {exc}"
        wall_ms = int((time.monotonic() - start) * 1000)
        text = str((ctx.node_outputs.get("ag") or {}).get("text") or "")
        quality = SCORERS[task.scorer](text, task.expected, task.meta)[0] if not error else 0.0
        store.record_quality(db, run_id, quality, reward)  # the eval step (API does the same)
        db.commit()
        row = db.scalars(select(RoutingDecision).where(RoutingDecision.run_id == run_id)).one()
        return {
            "policy": name, "seed": seed, "step": step, "phase": "hard" if task.category in HARD else "easy",
            "task": task.id, "category": task.category, "model": row.selected_model,
            "reason": row.reason, "outcome": row.outcome, "quality": quality, "reward": row.reward,
            "latency_ms": row.latency_ms, "wall_ms": wall_ms,
            "tokens": (row.input_tokens or 0) + (row.output_tokens or 0), "error": error,
        }


def _reset(seeds: int) -> None:
    """Route keys are derived from (policy, seed), so a rerun must not inherit
    the previous run's statistics from Postgres."""
    from sqlalchemy import text

    keys = [f"{n}|None" for n in BASELINES] + [f"{n}|{s}" for s in range(seeds) for n in LEARNING]
    with SessionLocal() as db:
        db.execute(text("DELETE FROM routing_decisions WHERE workflow_id = ANY(:w)"),
                   {"w": [uuid.uuid5(NAMESPACE, k) for k in keys]})
        db.commit()
    ROWS.unlink(missing_ok=True)


def _done() -> set[tuple[str, Any, int]]:
    if not ROWS.exists():
        return set()
    return {(r["policy"], r["seed"], r["step"]) for r in map(json.loads, ROWS.read_text().splitlines())}


def execute(seeds: int) -> None:
    settings = get_settings()
    reward = RewardConfig.from_settings(settings)
    done = _done()
    from worker.ai.providers.ollama_provider import OllamaProvider

    warm = OllamaProvider(settings.ollama_base_url, timeout_s=300)
    for model in (settings.cheap_model_name, settings.strong_model_name):  # load before timing
        warm.generate(model=model, messages=[{"role": "user", "content": "hi"}], max_tokens=1)
    plan: list[tuple[str, dict[str, Any], int | None]] = [(n, p, None) for n, p in BASELINES.items()]
    plan += [(n, p, s) for s in range(seeds) for n, p in LEARNING.items()]
    RESULTS.mkdir(parents=True, exist_ok=True)
    with ROWS.open("a") as fh:
        for name, policy, seed in plan:
            for step, task in enumerate(stream(seed)):
                if (name, seed, step) in done:
                    continue
                row = run_step(name, policy, seed, step, task, reward)
                fh.write(json.dumps(row) + "\n")
                fh.flush()
            print(f"done {name} seed={seed}", flush=True)


# --- analysis ---------------------------------------------------------------------------


def _adapt(models: list[str], change: int, best: str, window: int = 10, share: float = 0.8) -> int | None:
    for end in range(change + window, len(models) + 1):
        if sum(m == best for m in models[end - window:end]) / window >= share:
            return end - change
    return None


def summarize(cheap: str, strong: str) -> dict[str, Any]:
    rows = [json.loads(line) for line in ROWS.read_text().splitlines()]
    cf = {(r["policy"], r["task"]): r for r in rows if r["policy"] in ("always_cheap", "always_strong")}

    def best_reward(task: str) -> float:
        return max(cf[("always_cheap", task)]["reward"], cf[("always_strong", task)]["reward"])

    groups: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault((r["policy"], r["seed"]), []).append(r)
    per_run = []
    for (name, seed), rs in groups.items():
        rs.sort(key=lambda r: r["step"])
        if len(rs) < 2 * PER_PHASE:
            continue
        models = [r["model"] for r in rs]
        lat = sorted(r["latency_ms"] or 0 for r in rs)
        per_run.append({
            "policy": name, "seed": seed,
            "reward_mean": statistics.mean(r["reward"] or 0.0 for r in rs),
            "quality_mean": statistics.mean(r["quality"] for r in rs),
            "success_rate": sum(r["quality"] >= 0.75 for r in rs) / len(rs),
            "latency_ms_mean": statistics.mean(lat), "latency_ms_p95": lat[int(0.95 * (len(lat) - 1))],
            "tokens_total": sum(r["tokens"] for r in rs),
            "wall_s_total": sum(r["wall_ms"] for r in rs) / 1000,
            # engine + routing overhead per step: statistics query, decision
            # insert, graph orchestration (wall time minus the routed step)
            "overhead_ms_median": statistics.median(r["wall_ms"] - (r["latency_ms"] or 0) for r in rs),
            "strong_share_easy": sum(m == strong for m in models[:PER_PHASE]) / PER_PHASE,
            "strong_share_hard": sum(m == strong for m in models[PER_PHASE:]) / PER_PHASE,
            "exploration_decisions": sum(("explore" in r["reason"]) or ("untried" in r["reason"]) for r in rs),
            "regret_vs_per_task_best": sum(best_reward(r["task"]) - (r["reward"] or 0.0) for r in rs),
            "adaptation_steps": _adapt(models, PER_PHASE, strong),
            "failed_or_unavailable": sum(r["outcome"] != "completed" for r in rs),
        })
    out: dict[str, Any] = {}
    for name in [*BASELINES, *LEARNING]:
        runs = [r for r in per_run if r["policy"] == name]
        if not runs:
            continue
        agg: dict[str, Any] = {"runs": len(runs)}
        for k in runs[0]:
            if k in ("policy", "seed"):
                continue
            vals = [r[k] for r in runs if r[k] is not None]
            if not vals:
                agg[k] = None
                continue
            agg[k] = {"mean": round(statistics.mean(vals), 4),
                      "min": round(min(vals), 4), "max": round(max(vals), 4)}
        agg["never_adapted"] = sum(r["adaptation_steps"] is None for r in runs)
        out[name] = agg
    return {"per_policy": out, "per_run": per_run}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--cheap", default="qwen2.5:0.5b")
    ap.add_argument("--strong", default="qwen2.5:3b")
    ap.add_argument("--summarize-only", action="store_true")
    ap.add_argument("--fresh", action="store_true",
                    help="delete this experiment's decision rows and the rows file, then start over")
    args = ap.parse_args()
    if args.fresh:
        _reset(args.seeds)
    settings = get_settings()
    settings.model_provider = "ollama"
    settings.cheap_model_name, settings.strong_model_name = args.cheap, args.strong
    if not args.summarize_only:
        execute(args.seeds)
    summary = summarize(args.cheap, args.strong)
    (RESULTS / "online_routing.json").write_text(json.dumps({
        "kind": "ONLINE (real Ollama inference; production policy, store and reward)",
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "models": {"cheap": args.cheap, "strong": args.strong}, "seeds": args.seeds,
        "tasks_per_phase": PER_PHASE, "easy_categories": EASY, "hard_categories": HARD,
        "policies": {**BASELINES, **LEARNING}, **summary,
    }, indent=2))
    for name, agg in summary["per_policy"].items():
        print(name, json.dumps({k: (v["mean"] if isinstance(v, dict) else v) for k, v in agg.items()}))


if __name__ == "__main__":
    main()
