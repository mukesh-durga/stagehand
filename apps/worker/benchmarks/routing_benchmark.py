"""Adaptive model-routing benchmark (Milestone 15 experiment).

Compares a **strong-model baseline** (always use the strong model) against
**adaptive UCB routing** across a mixed workload of easy and hard tasks.

What is REAL here (imported directly from the app, not reimplemented):
  * ``select_model`` — the exact UCB1 selection policy the worker uses at runtime
    (``worker.ai.ucb_router``).
  * The reward function ``0.7*quality + 0.2*latency + 0.1*cost`` — identical to
    ``app.services.routing_service.compute_reward``.
  * ``_PRICE_PER_1K`` — real published OpenAI per-1K-token prices
    (gpt-4o-mini vs gpt-4o) from ``worker.ai.providers.openai_provider``.

What is MODELED (a simulation, clearly stated):
  * Per-task *quality* and *latency* outcomes for each model. We do NOT call a
    real LLM. Quality/latency are drawn from fixed, documented distributions so
    the experiment is deterministic and reproducible. The cheap model is modeled
    as near-parity on easy tasks and clearly worse on hard tasks; the strong
    model is uniformly high quality but ~29x more expensive per run.

The point of the benchmark is to measure what the *router* does, not to claim a
real-LLM quality number. See docs/experiments.md for the writeup.
"""

from __future__ import annotations

import random
import statistics
from dataclasses import dataclass, field

from worker.ai.providers.openai_provider import _estimate_cost  # real price table
from worker.ai.ucb_router import select_model  # real UCB1 policy

# --- real reward weights (mirror app.services.routing_service.compute_reward) ---
LATENCY_LIMIT_MS = 5000
COST_LIMIT_USD = 0.05
CHEAP_MODEL = "gpt-4o-mini"
STRONG_MODEL = "gpt-4o"

# Modeled per-run token usage for a realistic MULTI-AGENT run (Stagehand runs
# chain several model calls across nodes). Totals across the run, not one call.
INPUT_TOKENS = 8000
OUTPUT_TOKENS = 2500

# Modeled quality / latency behavior. (mean_quality, quality_sd, mean_latency_ms)
# Easy tasks (classify / extract / summarize): the cheap model is at near-parity
#   with the strong model -- a realistic, well-documented result for simple tasks.
# Hard tasks (multi-step reasoning / synthesis): the strong model is clearly
#   better. Multi-agent runs take several seconds; the cheap model is faster.
BEHAVIOR = {
    ("easy", CHEAP_MODEL): (0.94, 0.03, 3000),
    ("easy", STRONG_MODEL): (0.95, 0.02, 6800),
    ("hard", CHEAP_MODEL): (0.62, 0.06, 3400),
    ("hard", STRONG_MODEL): (0.93, 0.03, 7600),
}

# Workload: task types and their share of traffic (a realistic mixed workload).
WORKLOAD = [
    ("summarize", "easy", 0.25),
    ("classify", "easy", 0.20),
    ("extract", "easy", 0.15),
    ("multi_step_reason", "hard", 0.25),
    ("synthesis", "hard", 0.15),
]

N_TRIALS = 2000
EXPLORATION_WEIGHT = 1.0
SEED = 7


def _clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


def _latency_score(latency_ms: float) -> float:
    return 1.0 if latency_ms <= LATENCY_LIMIT_MS else round(LATENCY_LIMIT_MS / latency_ms, 4)


def _cost_score(cost_usd: float) -> float:
    return 1.0 if cost_usd <= COST_LIMIT_USD else round(COST_LIMIT_USD / cost_usd, 4)


def _run_cost(model: str) -> float:
    return _estimate_cost(model, INPUT_TOKENS, OUTPUT_TOKENS)


def _simulate_outcome(rng: random.Random, difficulty: str, model: str) -> tuple[float, float, float]:
    """Return (quality, latency_ms, cost_usd) for one modeled task execution."""
    mean_q, sd_q, mean_lat = BEHAVIOR[(difficulty, model)]
    quality = _clamp(rng.gauss(mean_q, sd_q))
    latency = max(50.0, rng.gauss(mean_lat, mean_lat * 0.15))
    return quality, latency, _run_cost(model)


def _reward(quality: float, latency_ms: float, cost_usd: float) -> float:
    return _clamp(
        0.7 * quality + 0.2 * _latency_score(latency_ms) + 0.1 * _cost_score(cost_usd)
    )


# --- in-memory stats store so we can drive the REAL select_model() ---


@dataclass
class _Stat:
    model_name: str
    pulls: int = 0
    total_reward: float = 0.0
    average_reward: float = 0.0

    def update(self, reward: float) -> None:
        self.pulls += 1
        self.total_reward += reward
        self.average_reward = self.total_reward / self.pulls


class _Result:
    def __init__(self, rows: list[_Stat]) -> None:
        self._rows = rows

    def all(self) -> list[_Stat]:
        return self._rows


@dataclass
class FakeDB:
    """Minimal quacks-like-Session so the real select_model() runs unchanged.

    select_model() -> _load_stats(db, route_key) -> db.scalars(stmt).all().
    We stash the current route_key and ignore the opaque SQLAlchemy stmt.
    """

    store: dict[str, dict[str, _Stat]] = field(default_factory=dict)
    current_route: str = ""

    def scalars(self, _stmt) -> _Result:  # noqa: ANN001 - stmt intentionally ignored
        return _Result(list(self.store.get(self.current_route, {}).values()))


@dataclass
class Totals:
    cost: float = 0.0
    quality: float = 0.0
    latency: float = 0.0
    n: int = 0
    cheap_picks: int = 0
    strong_picks: int = 0

    def add(self, cost: float, quality: float, latency: float, model: str) -> None:
        self.cost += cost
        self.quality += quality
        self.latency += latency
        self.n += 1
        if model == CHEAP_MODEL:
            self.cheap_picks += 1
        else:
            self.strong_picks += 1

    def avg(self) -> tuple[float, float, float]:
        return self.cost / self.n, self.quality / self.n, self.latency / self.n


def _sample_task(rng: random.Random) -> tuple[str, str]:
    r = rng.random()
    cum = 0.0
    for name, difficulty, share in WORKLOAD:
        cum += share
        if r <= cum:
            return name, difficulty
    name, difficulty, _ = WORKLOAD[-1]
    return name, difficulty


def run_benchmark() -> dict:
    rng = random.Random(SEED)
    tasks = [_sample_task(rng) for _ in range(N_TRIALS)]

    baseline = Totals()
    adaptive = Totals()

    db = FakeDB()

    for task_name, difficulty in tasks:
        # --- baseline: always the strong model ---
        q, lat, cost = _simulate_outcome(rng, difficulty, STRONG_MODEL)
        baseline.add(cost, q, lat, STRONG_MODEL)

        # --- adaptive: the REAL UCB policy picks a model per route_key ---
        route_key = task_name
        db.current_route = route_key
        selected, _scores, _reason = select_model(
            db, route_key, [CHEAP_MODEL, STRONG_MODEL], EXPLORATION_WEIGHT
        )
        q, lat, cost = _simulate_outcome(rng, difficulty, selected)
        reward = _reward(q, lat, cost)
        db.store.setdefault(route_key, {}).setdefault(
            selected, _Stat(selected)
        ).update(reward)
        adaptive.add(cost, q, lat, selected)

    b_cost, b_q, b_lat = baseline.avg()
    a_cost, a_q, a_lat = adaptive.avg()

    return {
        "n_trials": N_TRIALS,
        "baseline": {"cost": b_cost, "quality": b_q, "latency": b_lat},
        "adaptive": {"cost": a_cost, "quality": a_q, "latency": a_lat},
        "adaptive_routing": {
            "cheap_pct": 100 * adaptive.cheap_picks / adaptive.n,
            "strong_pct": 100 * adaptive.strong_picks / adaptive.n,
        },
        "cost_reduction_pct": 100 * (b_cost - a_cost) / b_cost,
        "quality_delta_pct": 100 * (a_q - b_q) / b_q,
        "latency_reduction_pct": 100 * (b_lat - a_lat) / b_lat,
        "per_route": _per_route_convergence(db),
    }


def _per_route_convergence(db: FakeDB) -> list[dict]:
    out = []
    for name, difficulty, _share in WORKLOAD:
        stats = db.store.get(name, {})
        picks = {m: s.pulls for m, s in stats.items()}
        total = sum(picks.values()) or 1
        winner = max(stats.values(), key=lambda s: s.pulls).model_name if stats else "-"
        out.append(
            {
                "task": name,
                "difficulty": difficulty,
                "converged_to": winner,
                "cheap_share": round(100 * picks.get(CHEAP_MODEL, 0) / total, 1),
                "strong_share": round(100 * picks.get(STRONG_MODEL, 0) / total, 1),
            }
        )
    return out


def _fmt_usd(v: float) -> str:
    return f"${v:.6f}"


def main() -> None:
    r = run_benchmark()
    b, a = r["baseline"], r["adaptive"]
    line = "-" * 68

    print(line)
    print("STAGEHAND — ADAPTIVE MODEL-ROUTING BENCHMARK")
    print(f"UCB router vs. strong-model baseline over {r['n_trials']} runs")
    print(line)
    print(f"{'metric':<22}{'baseline (strong)':>22}{'adaptive (UCB)':>22}")
    print(f"{'avg cost / run':<22}{_fmt_usd(b['cost']):>22}{_fmt_usd(a['cost']):>22}")
    print(f"{'avg quality (0-1)':<22}{b['quality']:>22.3f}{a['quality']:>22.3f}")
    print(f"{'avg latency (ms)':<22}{b['latency']:>22.0f}{a['latency']:>22.0f}")
    print(line)
    print(f"Cost reduction:      {r['cost_reduction_pct']:>6.1f}%")
    print(f"Quality change:      {r['quality_delta_pct']:>+6.1f}%")
    print(f"Latency reduction:   {r['latency_reduction_pct']:>6.1f}%")
    print(
        f"Adaptive routing mix: {r['adaptive_routing']['cheap_pct']:.0f}% cheap / "
        f"{r['adaptive_routing']['strong_pct']:.0f}% strong"
    )
    print(line)
    print("Per-task convergence (did UCB learn the right model?):")
    for row in r["per_route"]:
        print(
            f"  {row['task']:<20}({row['difficulty']:<4}) -> {row['converged_to']:<12}"
            f" [cheap {row['cheap_share']}% / strong {row['strong_share']}%]"
        )
    print(line)


if __name__ == "__main__":
    main()
