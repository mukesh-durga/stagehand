"""SIMULATED workloads for the production routing policies (Phase 18).

No model is called. Each step draws a quality outcome from a known
distribution, so expected rewards, regret and adaptation times are exact.
Labelled "simulated" everywhere; online results come from
``evals/online_routing.py`` and offline replay from ``evals/routing_experiment.py``.

What is production code here: the policy classes (``worker.ai.routing.policies``),
the statistics aggregation (``store.aggregate``, the function the SQL store
uses for window/discounted views), the reward function, and the pending and
unavailable semantics. What is modelled: per-model success probabilities and
fixed latencies/tokens.

Scenarios (T steps, two models; "best" = higher expected reward):
  stationary   strong better throughout
  shift        cheap best (equal quality, faster) for T/2 steps, then the
               workload turns hard and strong is best; task_type feature changes too
  late_shift   the same shift after a long history: 2.5T steps, change at 70%
  drift        cheap quality decays linearly; strong becomes best part-way
  outage       strong best, but unavailable for steps [0.375T, 0.575T)
  delayed      stationary, rewards arrive ``delay`` steps after the decision
               (with and without pending-awareness, an ablation)
  cold_burst   the first ``burst`` decisions are made before any reward arrives
  matched      the online experiment's workload (easy -> hard at 50%) at its
               own horizon, from logged per-category quality and latency

Usage: .venv/bin/python -m evals.routing_sim --seeds 30 --steps 400
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from worker.ai.routing.policies import (
    Arm,
    DiscountedUCB,
    Fixed,
    Policy,
    Rule,
    SlidingWindowUCB,
    UCB1,
)
from worker.ai.routing.reward import RewardConfig
from worker.ai.routing.store import aggregate

RESULTS = Path(__file__).resolve().parent / "results" / "routing_sim.json"
C, S = "cheap", "strong"
LABELS = {"cheap": C, "strong": S}
REWARD = RewardConfig()
# fixed per-model costs (local-model-like): cheap is faster and smaller
LAT = {C: 300.0, S: 1500.0}
TOK = {C: 150.0, S: 180.0}
COOLDOWN = 10  # steps a model is skipped after reporting unavailable
# "matched": the online experiment's workload at its own scale. Mean quality and
# median latency per phase from evals/results/outcomes-*.jsonl (qwen2.5 0.5b = cheap,
# 3b = strong). easy = extraction + json_generation + summarization;
# hard = tool_calling + reasoning. Used to fix the online policy parameters
# BEFORE the online run.
MATCHED = {
    "easy": {"quality": {C: 0.94, S: 0.93}, "latency_ms": {C: 210.0, S: 660.0}},
    "hard": {"quality": {C: 0.16, S: 0.74}, "latency_ms": {C: 100.0, S: 1500.0}},
}


@dataclass
class Scenario:
    name: str
    steps: int
    delay: int = 0
    burst: int = 0
    change: float = 0.5  # where the workload turns hard (shift scenarios)

    def hard(self, t: int) -> bool:
        return self.name in ("shift", "late_shift", "matched") and t >= int(self.change * self.steps)

    def lat(self, model: str, t: int) -> float:
        if self.name == "matched":  # medians from the logged outcomes (see MATCHED)
            return MATCHED["hard" if self.hard(t) else "easy"]["latency_ms"][model]
        return LAT[model]

    def p(self, model: str, t: int) -> float:
        """P(quality = 1) for a model at step t."""
        T = self.steps
        if self.name == "matched":
            return MATCHED["hard" if self.hard(t) else "easy"]["quality"][model]
        if self.name in ("shift", "late_shift"):
            hard = t >= int(self.change * T)
            return {C: 0.3 if hard else 0.9, S: 0.9}[model]
        if self.name == "drift":
            return 0.9 - 0.6 * t / T if model == C else 0.8
        return {C: 0.6, S: 0.85}[model]

    def down(self, model: str, t: int) -> bool:
        T = self.steps
        return self.name == "outage" and model == S and int(0.375 * T) <= t < int(0.575 * T)

    def feature(self, t: int) -> dict[str, str]:
        return {"task_type": "hard" if self.hard(t) else "easy"}

    def expected(self, model: str, t: int) -> float:
        if self.down(model, t):
            return 0.0
        p = self.p(model, t)
        lat = self.lat(model, t)
        return p * REWARD(1.0, lat, TOK[model]) + (1 - p) * REWARD(0.0, lat, TOK[model])


def make_policies(scenario: str) -> dict[str, Any]:
    if scenario == "matched":  # short horizon: short memories
        pols = {"always_cheap": lambda: Fixed("cheap"), "always_strong": lambda: Fixed("strong")}
        for c in (0.5, 1.0):
            pols[f"ucb1_c{c:g}"] = lambda c=c: UCB1(c)
            for g in (0.8, 0.9, 0.95):
                pols[f"discounted_g{g}_c{c:g}"] = lambda g=g, c=c: DiscountedUCB(c, g)
            for w in (10, 20, 30):
                pols[f"sliding_w{w}_c{c:g}"] = lambda w=w, c=c: SlidingWindowUCB(c, w)
        pols["rule"] = lambda: Rule([{"when": {"field": "task_type", "op": "eq", "value": "hard"},
                                      "model": "strong"}], default="cheap")
        return pols
    pols: dict[str, Any] = {
        "always_cheap": lambda: Fixed("cheap"),
        "always_strong": lambda: Fixed("strong"),
        "ucb1_c0.25": lambda: UCB1(0.25),
        "ucb1_c0.5": lambda: UCB1(0.5),
        "ucb1_c1": lambda: UCB1(1.0),
    }
    for c in (0.5, 1.0):
        for g in (0.95, 0.98, 0.99):
            pols[f"discounted_g{g}_c{c:g}"] = lambda g=g, c=c: DiscountedUCB(c, g)
        for w in (50, 100, 200):
            pols[f"sliding_w{w}_c{c:g}"] = lambda w=w, c=c: SlidingWindowUCB(c, w)
    if scenario in ("shift", "late_shift"):
        pols["rule"] = lambda: Rule([{"when": {"field": "task_type", "op": "eq", "value": "hard"},
                                      "model": "strong"}], default="cheap")
    return pols


class MemoryStore:
    """In-memory stand-in for routing_decisions with the same semantics."""

    def __init__(self) -> None:
        self.obs: list[tuple[str, float]] = []   # newest LAST
        self.sums = {C: [0.0, 0.0], S: [0.0, 0.0]}
        self.pending = {C: 0, S: 0}
        self.unavailable_until = {C: -1, S: -1}

    def arms(self, policy: Policy, t: int, pending_aware: bool) -> dict[str, Arm]:
        if isinstance(policy, (SlidingWindowUCB, DiscountedUCB)):
            arms = aggregate(self.obs[::-1], policy, [C, S])
        else:  # 'all' view: running sums give the same n and mean as aggregate()
            arms = {m: Arm(n=n, mean=s / n if n else 0.0) for m, (n, s) in self.sums.items()}
        for m in (C, S):
            arms[m].pending = self.pending[m] if pending_aware else 0
            arms[m].unavailable = t < self.unavailable_until[m]
        return arms

    def observe(self, model: str, reward: float) -> None:
        self.obs.append((model, reward))
        self.sums[model][0] += 1
        self.sums[model][1] += reward


def run_once(sc: Scenario, make: Any, seed: int, pending_aware: bool = True) -> dict[str, Any]:
    rng = random.Random(seed)
    pol = make()
    st = MemoryStore()
    queue: deque[tuple[int, str, float]] = deque()  # (due step, model, reward)
    picks, rewards, regret = [], [], 0.0
    for t in range(sc.steps):
        while queue and queue[0][0] <= t:
            _, m, r = queue.popleft()
            st.pending[m] -= 1
            st.observe(m, r)
        in_burst = t < sc.burst
        model = pol.select(st.arms(pol, t, pending_aware), [C, S], LABELS, sc.feature(t)).model
        best = max(sc.expected(C, t), sc.expected(S, t))
        regret += best - sc.expected(model, t)
        picks.append(model)
        if sc.down(model, t):
            st.unavailable_until[model] = t + COOLDOWN  # an availability signal, not a reward
            rewards.append(0.0)
            continue
        q = 1.0 if rng.random() < sc.p(model, t) else 0.0
        r = REWARD(q, sc.lat(model, t), TOK[model])
        rewards.append(r)
        due = t + sc.delay if not in_burst else sc.burst
        st.pending[model] += 1
        queue.append((due, model, r))
        queue = deque(sorted(queue))
    return {"picks": picks, "rewards": rewards, "regret": regret}


def adaptation_steps(picks: list[str], change: int, best_after: str, window: int = 20,
                     share: float = 0.8) -> int | None:
    """Steps after ``change`` until the rolling share of the new best model
    first reaches ``share`` (None if it never does)."""
    for end in range(change + window, len(picks) + 1):
        if sum(p == best_after for p in picks[end - window:end]) / window >= share:
            return end - change
    return None


def _ci(vals: list[float]) -> dict[str, float]:
    m = statistics.mean(vals)
    half = 1.96 * statistics.stdev(vals) / math.sqrt(len(vals)) if len(vals) > 1 else 0.0
    return {"mean": round(m, 4), "ci95": round(half, 4)}


def evaluate(sc: Scenario, seeds: int, pending_aware: bool = True) -> dict[str, Any]:
    out = {}
    for name, make in make_policies(sc.name).items():
        runs = [run_once(sc, make, 1000 + s, pending_aware) for s in range(seeds)]
        T = sc.steps
        best = [max((C, S), key=lambda m: sc.expected(m, t)) for t in range(T)]
        row: dict[str, Any] = {
            "reward_mean": _ci([statistics.mean(r["rewards"]) for r in runs]),
            "regret": _ci([r["regret"] for r in runs]),
            "strong_share": _ci([sum(p == S for p in r["picks"]) / T for r in runs]),
            "suboptimal_pick_rate": _ci([sum(p != b for p, b in zip(r["picks"], best)) / T for r in runs]),
        }
        if sc.name in ("shift", "late_shift", "drift", "matched"):
            change = (int(sc.change * T) if sc.name != "drift"
                      else next(t for t in range(T) if best[t] == S))
            ad = [adaptation_steps(r["picks"], change, S) for r in runs]
            done = [a for a in ad if a is not None]
            row["adaptation_steps"] = _ci(done) if done else None
            row["never_adapted"] = sum(a is None for a in ad)
        if sc.name == "outage":
            lo, hi = int(0.375 * T), int(0.575 * T)
            row["outage_failed_calls"] = _ci([sum(sc.down(p, t) for t, p in enumerate(r["picks"][lo:hi], lo))
                                              for r in runs])
        if sc.burst:
            row["burst_strong_share"] = _ci([sum(p == S for p in r["picks"][: sc.burst]) / sc.burst
                                             for r in runs])
        out[name] = row
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=30)
    ap.add_argument("--steps", type=int, default=400)
    ap.add_argument("--matched-steps", type=int, default=60)
    ap.add_argument("--matched-seeds", type=int, default=200)
    args = ap.parse_args()
    T = args.steps
    scenarios = {
        "matched": (Scenario("matched", args.matched_steps), True),
        "stationary": (Scenario("stationary", T), True),
        "shift": (Scenario("shift", T), True),
        "late_shift": (Scenario("late_shift", int(2.5 * T), change=0.7), True),
        "drift": (Scenario("drift", T), True),
        "outage": (Scenario("outage", T), True),
        "delayed_d20": (Scenario("stationary_delayed", T, delay=20), True),
        "delayed_d20_no_pending": (Scenario("stationary_delayed", T, delay=20), False),
        "cold_burst_16": (Scenario("stationary_burst", T, burst=16), True),
        "cold_burst_16_no_pending": (Scenario("stationary_burst", T, burst=16), False),
    }
    results = {}
    for key, (sc, aware) in scenarios.items():
        results[key] = evaluate(sc, args.matched_seeds if key == "matched" else args.seeds, aware)
        print(key, json.dumps({k: (v["reward_mean"]["mean"], v["regret"]["mean"])
                               for k, v in results[key].items()}), flush=True)
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps({
        "kind": "SIMULATED (no model calls; known outcome distributions)",
        "steps": T, "seeds": args.seeds, "matched_steps": args.matched_steps,
        "matched_seeds": args.matched_seeds, "matched_workload": MATCHED,
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reward": "0.7*q + 0.2*(1-lat/8000) + 0.1*(1-tokens/1000); unavailable step = 0",
        "model_costs": {"latency_ms": LAT, "tokens": TOK}, "cooldown_steps": COOLDOWN,
        "ci": "mean +- 1.96*sd/sqrt(seeds) (normal approximation)",
        "results": results,
    }, indent=2))
    print(f"wrote {RESULTS}")


if __name__ == "__main__":
    main()
