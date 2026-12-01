"""Consistency check for the local LLM judge on real model outputs.

Judges every summarization output from both models (logged by the worker's
``evals.run_models``) with the API's real judge (two seeded samples each), and
reports: sample agreement (spread), and correlation with the reference-based
keyword-coverage score. The judge is a secondary signal; this quantifies how
much to trust it.

Usage (from apps/api, `ollama serve` running):
  JUDGE_MODEL=llama3.2:3b .venv/bin/python benchmarks/judge_consistency.py
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "worker"))  # read the dataset definitions

from evals.dataset import build_tasks  # noqa: E402

from app.services import judge  # noqa: E402

RESULTS = ROOT / "worker" / "evals" / "results"


def pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or statistics.pstdev(xs) == 0 or statistics.pstdev(ys) == 0:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs)
    return round(cov / (statistics.pstdev(xs) * statistics.pstdev(ys)), 3)


def main() -> None:
    tasks = {t.id: t for t in build_tasks() if t.category == "summarization"}
    rows = []
    for path in sorted(RESULTS.glob("outcomes-*.jsonl")):
        for line in path.read_text().splitlines():
            r = json.loads(line)
            if r["task_id"] in tasks:
                t = tasks[r["task_id"]]
                j = judge.judge(f"{t.system}\n\n{t.user}", r["text"])
                rows.append({"task": t.id, "model": r["model"], "reference_quality": r["quality"],
                             "judge_quality": j.quality, "scores": j.scores, "spread": j.spread})
                print(json.dumps(rows[-1]), flush=True)
    spreads = [r["spread"] for r in rows]
    report = {
        "judge_model": judge.get_settings().judge_model,
        "n": len(rows),
        "exact_agreement_rate": round(sum(s == 0 for s in spreads) / len(spreads), 3),
        "mean_spread": round(statistics.mean(spreads), 3),
        "pearson_judge_vs_reference": pearson(
            [r["judge_quality"] for r in rows], [r["reference_quality"] for r in rows]
        ),
        "judge_mean_by_model": {
            m: round(statistics.mean(r["judge_quality"] for r in rows if r["model"] == m), 3)
            for m in sorted({r["model"] for r in rows})
        },
        "reference_mean_by_model": {
            m: round(statistics.mean(r["reference_quality"] for r in rows if r["model"] == m), 3)
            for m in sorted({r["model"] for r in rows})
        },
        "rows": rows,
    }
    (RESULTS / "judge_consistency.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main()
