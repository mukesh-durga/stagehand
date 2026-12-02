"""Why did the local judge correlate only 0.14 with the reference score? (Phase 19)

The original check (judge_consistency.py) judged 24 natural summaries. Almost
all were good: reference quality 0.5–1.0, judge 5/5 on most. With both
signals near their ceilings, correlation is uninformative (range restriction),
and n = 24 is small.

This investigation builds summaries whose quality ORDER is known by
construction, from each summarization task's own source text:

  full        source sentences that cover every reference keyword, within the word limit
  verbose     the whole source, twice (exceeds the word limit)
  half        sentences covering about half of the keywords
  wrong_fact  "full" with every number changed (fluent, but factually wrong)
  generic     "The text discusses several topics and their implications."
  off_topic   the "full" summary of a DIFFERENT task

Expected order (best first): full; then verbose and half; then wrong_fact;
then generic and off_topic. For each scorer (the reference keyword scorer
and each judge model) it reports:
- the mean score per variant;
- AUC of "full" vs each degraded variant (1.0 = always ranks full higher;
  0.5 = chance);
- Spearman correlation with the known severity;
- Pearson correlation of judge vs reference over the natural outputs AND over
  the constructed ones, with 95% bootstrap intervals.

Usage (from apps/api, ``ollama serve`` running):
  .venv/bin/python benchmarks/judge_investigation.py --judges llama3.2:3b qwen2.5:3b
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "worker"))  # dataset + reference scorer

from evals.dataset import build_tasks  # noqa: E402
from evals.scorers import score_summary  # noqa: E402

from app.services import judge  # noqa: E402

RESULTS = ROOT / "worker" / "evals" / "results"
SEVERITY = {"full": 0, "verbose": 1, "half": 1, "wrong_fact": 2, "generic": 3, "off_topic": 3}


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def _cover(sentences: list[str], keywords: list[str], max_words: int, target: int) -> str:
    """Greedy: add sentences that cover new keywords until ``target`` are covered."""
    chosen, covered = [], set()
    for s in sorted(sentences, key=lambda s: -sum(k.lower() in s.lower() for k in keywords)):
        new = {k for k in keywords if k.lower() in s.lower()} - covered
        if not new:
            continue
        if len(" ".join(chosen + [s]).split()) > max_words and chosen:
            break
        chosen.append(s)
        covered |= new
        if len(covered) >= target:
            break
    return " ".join(chosen)


def _wrong(text: str) -> str:
    return re.sub(r"\d+", lambda m: str(int(m.group()) * 2 + 7), text)


def variants(tasks: list) -> list[dict]:
    rows = []
    fulls = {}
    for t in tasks:
        kw, mw = t.expected["keywords"], t.expected["max_words"]
        sents = _sentences(t.user)
        fulls[t.id] = _cover(sents, kw, mw, len(kw))
    ids = [t.id for t in tasks]
    for i, t in enumerate(tasks):
        kw, mw = t.expected["keywords"], t.expected["max_words"]
        sents = _sentences(t.user)
        texts = {
            "full": fulls[t.id],
            "verbose": f"{t.user} {t.user}",
            "half": _cover(sents, kw, mw, max(1, len(kw) // 2)),
            "wrong_fact": _wrong(fulls[t.id]),
            "generic": "The text discusses several topics and their implications.",
            "off_topic": fulls[ids[(i + 1) % len(ids)]],
        }
        for name, text in texts.items():
            rows.append({"task": t.id, "variant": name, "severity": SEVERITY[name], "text": text,
                         "reference": score_summary(text, t.expected, {})[0]})
    return rows


def auc(pos: list[float], neg: list[float]) -> float:
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return round(wins / (len(pos) * len(neg)), 3)


def _rank(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2
        i = j + 1
    return ranks


def pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or statistics.pstdev(xs) == 0 or statistics.pstdev(ys) == 0:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs)
    return cov / (statistics.pstdev(xs) * statistics.pstdev(ys))


def spearman(xs: list[float], ys: list[float]) -> float | None:
    return pearson(_rank(xs), _rank(ys))


def boot_corr(xs: list[float], ys: list[float], fn, reps: int = 2000) -> dict:
    rng = random.Random(0)
    n, vals = len(xs), []
    for _ in range(reps):
        idx = [rng.randrange(n) for _ in range(n)]
        v = fn([xs[i] for i in idx], [ys[i] for i in idx])
        if v is not None:
            vals.append(v)
    vals.sort()
    point = fn(xs, ys)
    return {"r": None if point is None else round(point, 3), "n": n,
            "lo": round(vals[int(0.025 * len(vals))], 3) if vals else None,
            "hi": round(vals[int(0.975 * len(vals)) - 1], 3) if vals else None}


def analyse(rows: list[dict], key: str) -> dict:
    out = {"mean_by_variant": {v: round(statistics.mean(r[key] for r in rows if r["variant"] == v), 3)
                               for v in SEVERITY}}
    full = [r[key] for r in rows if r["variant"] == "full"]
    out["auc_full_vs"] = {v: auc(full, [r[key] for r in rows if r["variant"] == v])
                          for v in SEVERITY if v != "full"}
    out["spearman_with_severity"] = boot_corr([-r["severity"] for r in rows], [r[key] for r in rows], spearman)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--judges", nargs="+", default=["llama3.2:3b"])
    args = ap.parse_args()
    tasks = [t for t in build_tasks() if t.category == "summarization"]
    rows = variants(tasks)
    natural = []
    for path in sorted(RESULTS.glob("outcomes-*.jsonl")):
        for line in path.read_text().splitlines():
            r = json.loads(line)
            if r["category"] == "summarization":
                natural.append({"task": r["task_id"], "model": r["model"], "text": r["text"],
                                "reference": r["quality"]})
    by_id = {t.id: t for t in tasks}
    settings = judge.get_settings()
    report: dict = {"n_tasks": len(tasks), "variants": list(SEVERITY), "judges": {}}
    report["reference_scorer"] = analyse(rows, "reference")
    for jm in args.judges:
        settings.judge_model = jm
        for r in rows + natural:
            t = by_id[r["task"]]
            j = judge.judge(f"{t.system}\n\n{t.user}", r["text"])
            r[jm] = j.quality
            r[f"{jm}_spread"] = j.spread
            print(jm, r["task"], r.get("variant", "natural"), r["reference"], j.quality, flush=True)
        report["judges"][jm] = {
            **analyse(rows, jm),
            "pearson_vs_reference_constructed": boot_corr([r["reference"] for r in rows], [r[jm] for r in rows], pearson),
            "pearson_vs_reference_natural": boot_corr([r["reference"] for r in natural], [r[jm] for r in natural], pearson),
            "natural_score_distribution": {str(q): sum(r[jm] == q for r in natural)
                                           for q in sorted({r[jm] for r in natural})},
            "sample_disagreement_rate": round(statistics.mean(r[f"{jm}_spread"] > 0 for r in rows + natural), 3),
        }
    report["natural_reference_distribution"] = {str(round(q, 3)): sum(r["reference"] == q for r in natural)
                                                for q in sorted({r["reference"] for r in natural})}
    report["rows"] = rows
    report["natural_rows"] = natural
    (RESULTS / "judge_investigation.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k not in ("rows", "natural_rows")}, indent=2))


if __name__ == "__main__":
    main()
