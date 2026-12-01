"""Online validation of the production routing feedback loop (real processes).

    POST /workflows/{id}/run  ->  worker (adaptive agent, UCB reads model_routing_stats)
      -> real Ollama inference -> POST /runs/{id}/eval (reference-based quality)
      -> routing_service updates model_routing_stats -> next run's decision

One workflow per task category gives each category its own route key (the
production key is workflow:version:node). Uses held-out tasks in a seeded order.
This validates the integrated loop; the offline replay (routing_experiment)
provides the statistically meaningful policy comparison.

Usage (from apps/worker; Postgres/Redis up, `ollama serve` running):
  .venv/bin/python -m evals.online_validation --cheap qwen2.5:0.5b --strong qwen2.5:3b --per-category 15
"""

from __future__ import annotations

import argparse
import json
import os
import random
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from evals.dataset import build_tasks

WORKER_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = WORKER_ROOT.parent / "api"
RESULTS = Path(__file__).resolve().parent / "results"
CATEGORIES = {"classification": "classification", "tool_selection": "classification"}


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _req(method: str, url: str, body: Any = None, token: str | None = None) -> tuple[int, Any]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cheap", required=True)
    ap.add_argument("--strong", required=True)
    ap.add_argument("--per-category", type=int, default=15)
    args = ap.parse_args()

    stream = f"online:{uuid.uuid4().hex[:8]}"
    env = dict(os.environ)
    env.update({
        "MODEL_PROVIDER": "ollama", "CHEAP_MODEL_NAME": args.cheap, "STRONG_MODEL_NAME": args.strong,
        # Routing feedback reads routing_decision events from the trace store,
        # which the worker writes to ClickHouse in local mode.
        "RUN_STREAM_KEY": stream, "RUN_CONSUMER_GROUP": f"{stream}:g",
        "SWEEP_INTERVAL_SECONDS": "86400", "RATE_LIMIT_ENABLED": "false",
    })
    port = _port()
    base = f"http://127.0.0.1:{port}"
    api = subprocess.Popen([str(API_ROOT / ".venv/bin/python"), "-m", "uvicorn", "app.main:app",
                            "--port", str(port), "--log-level", "warning"], cwd=str(API_ROOT), env=env)
    worker = subprocess.Popen([sys.executable, "-m", "worker.main"], cwd=str(WORKER_ROOT), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    log: list[dict[str, Any]] = []
    try:
        for _ in range(80):
            try:
                if _req("GET", f"{base}/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)
        email = f"online-{uuid.uuid4().hex[:6]}@example.com"
        _, auth = _req("POST", f"{base}/auth/signup", {"name": "eval", "email": email, "password": "online-eval-pass-1"})
        token = (auth or {}).get("access_token") if isinstance(auth, dict) else None

        tasks = [t for t in build_tasks() if t.category in CATEGORIES]
        rng = random.Random(7)
        for cat in sorted({t.category for t in tasks}):
            pool = [t for t in tasks if t.category == cat]
            sample = rng.sample(pool, min(args.per_category, len(pool)))
            graph = {
                "nodes": [
                    {"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
                    {"id": "agent", "type": "agent", "position": {"x": 200, "y": 0}, "config": {
                        "modelPolicy": "adaptive", "prompt": sample[0].system, "maxTokens": 12,
                        "temperature": 0, "maxRetries": 1}},
                    {"id": "out", "type": "output", "position": {"x": 400, "y": 0}, "config": {}},
                ],
                "edges": [{"id": "1", "source": "in", "target": "agent"},
                          {"id": "2", "source": "agent", "target": "out"}],
            }
            status, wf = _req("POST", f"{base}/workflows", {"name": f"online-{cat}", "graph": graph}, token)
            assert status == 201, (status, wf)
            for i, t in enumerate(sample):
                status, run = _req("POST", f"{base}/workflows/{wf['id']}/run",
                                   {"input": {"text": t.user}}, token)
                assert status == 201, (status, run)
                for _ in range(600):
                    _, run = _req("GET", f"{base}/runs/{run['id']}", None, token)
                    if run["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.2)
                _, evals = _req("POST", f"{base}/runs/{run['id']}/eval",
                                {"expected_label": t.expected, "labels": t.meta["labels"]}, token)
                _, trace = _req("GET", f"{base}/runs/{run['id']}/trace", None, token)
                decision = next((e for e in trace if e["event_type"] == "routing_decision"), {})
                q = next((e["quality_score"] for e in evals if e["eval_type"] == "classification"), None)
                rec = {"category": cat, "step": i, "task": t.id, "status": run["status"],
                       "model": decision.get("model_name"),
                       "reason": (decision.get("metadata_json") or {}).get("reason"),
                       "quality": q, "latency_ms": run.get("total_latency_ms")}
                log.append(rec)
                print(json.dumps(rec), flush=True)
            _req("DELETE", f"{base}/workflows/{wf['id']}", None, token)
    finally:
        for p in (worker, api):
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()

    RESULTS.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"cheap": args.cheap, "strong": args.strong, "runs": log, "by_category": {}}
    for cat in sorted({r["category"] for r in log}):
        rows = [r for r in log if r["category"] == cat]
        late = rows[len(rows) // 2:]
        summary["by_category"][cat] = {
            "n": len(rows),
            "quality_mean": round(sum(r["quality"] or 0 for r in rows) / len(rows), 3),
            "second_half_strong_share": round(sum(r["model"] == args.strong for r in late) / max(1, len(late)), 3),
            "completed": sum(r["status"] == "completed" for r in rows),
        }
    (RESULTS / "online_validation.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary["by_category"], indent=2))


if __name__ == "__main__":
    main()
