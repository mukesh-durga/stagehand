"""Compare routing policies on REAL logged model outcomes (offline replay).

Every task was executed on both models (``run_models``), so each policy's choice
can be evaluated against the real quality, latency and tokens of the model it
picked (full-information logs). Policies learn only from ``explore`` tasks; all
headline quality numbers come from ``heldout`` tasks with the policy frozen.

Policies: always-cheap, always-strong, rule-based (category table fixed before
seeing results), UCB1 (the production scoring function), discounted UCB
(non-stationary variant), and a hindsight oracle used only as a regret reference.

Reward (all terms normalized to [0, 1] before weighting):
    reward = 0.7 * quality
           + 0.2 * (1 - min(1, latency_ms / LATENCY_REF_MS))
           + 0.1 * (1 - min(1, total_tokens / TOKEN_REF))
Local inference has no API price, so the resource term uses tokens (compute)
instead of dollars.

Usage: .venv/bin/python -m evals.routing_experiment --cheap qwen2.5:0.5b --strong qwen2.5:3b
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evals.dataset import build_tasks
from worker.ai.ucb_router import compute_ucb_score

RESULTS = Path(__file__).resolve().parent / "results"
SUCCESS_THRESHOLD = 0.75

# Fixed BEFORE looking at outcomes: "hard" categories go to the strong model.
RULE_TABLE = {
    "classification": "cheap",
    "tool_selection": "cheap",
    "summarization": "cheap",
    "json_generation": "cheap",
    "extraction": "strong",
    "reasoning": "strong",
    "tool_calling": "strong",
    "multi_step": "strong",
}


@dataclass(frozen=True)
class RewardConfig:
    w_quality: float = 0.7
    w_latency: float = 0.2
    w_resource: float = 0.1
    latency_ref_ms: float = 8000.0
    token_ref: float = 1000.0

    def __call__(self, o: dict[str, Any]) -> float:
        lat = 1 - min(1.0, o["latency_ms"] / self.latency_ref_ms)
        res = 1 - min(1.0, (o["input_tokens"] + o["output_tokens"]) / self.token_ref)
        return self.w_quality * o["quality"] + self.w_latency * lat + self.w_resource * res


# --- policies --------------------------------------------------------------------


class Policy:
    name = "policy"
    learns = False

    def choose(self, ctx: str, category: str) -> str:
        raise NotImplementedError

    def update(self, ctx: str, arm: str, reward: float) -> None:
        pass

    def exploit(self, ctx: str, category: str) -> str:
        return self.choose(ctx, category)


class Fixed(Policy):
    def __init__(self, arm: str) -> None:
        self.arm = arm
        self.name = f"always_{arm}"

    def choose(self, ctx: str, category: str) -> str:
        return self.arm


class Rule(Policy):
    name = "rule_based"

    def choose(self, ctx: str, category: str) -> str:
        return RULE_TABLE[category]


class UCB1(Policy):
    """Mirrors worker.ai.ucb_router.select_model: untried arms first (cheap
    before strong), then argmax of compute_ucb_score."""

    name = "ucb1"
    learns = True

    def __init__(self, c: float = 1.0) -> None:
        self.c = c
        self.n: dict[tuple[str, str], float] = defaultdict(float)
        self.s: dict[tuple[str, str], float] = defaultdict(float)

    def _avg(self, ctx: str, arm: str) -> float:
        return self.s[(ctx, arm)] / self.n[(ctx, arm)]

    def choose(self, ctx: str, category: str) -> str:
        for arm in ("cheap", "strong"):
            if self.n[(ctx, arm)] == 0:
                return arm
        total = self.n[(ctx, "cheap")] + self.n[(ctx, "strong")]
        return max(
            ("cheap", "strong"),
            key=lambda a: compute_ucb_score(self._avg(ctx, a), self.n[(ctx, a)], total, self.c),
        )

    def exploit(self, ctx: str, category: str) -> str:
        tried = [a for a in ("cheap", "strong") if self.n[(ctx, a)] > 0]
        if not tried:
            return "cheap"
        return max(tried, key=lambda a: self._avg(ctx, a))

    def update(self, ctx: str, arm: str, reward: float) -> None:
        self.n[(ctx, arm)] += 1
        self.s[(ctx, arm)] += reward


class DiscountedUCB(UCB1):
    """Discounted UCB (Garivier & Moulines 2011): old evidence decays by gamma
    per step, so the router can track models whose behavior changes."""

    learns = True

    def __init__(self, c: float = 1.0, gamma: float = 0.99) -> None:
        super().__init__(c)
        self.gamma = gamma
        self.name = f"discounted_ucb_g{gamma}"

    def update(self, ctx: str, arm: str, reward: float) -> None:
        for key in [k for k in self.n if k[0] == ctx]:
            self.n[key] *= self.gamma
            self.s[key] *= self.gamma
        super().update(ctx, arm, reward)

    def choose(self, ctx: str, category: str) -> str:
        for arm in ("cheap", "strong"):
            if self.n[(ctx, arm)] < 1e-9:
                return arm
        total = self.n[(ctx, "cheap")] + self.n[(ctx, "strong")]
        return max(
            ("cheap", "strong"),
            key=lambda a: self._avg(ctx, a)
            + self.c * math.sqrt(math.log(total + 1) / self.n[(ctx, a)]),
        )


# --- replay ----------------------------------------------------------------------------


def load_outcomes(cheap: str, strong: str) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for arm, model in (("cheap", cheap), ("strong", strong)):
        path = RESULTS / f"outcomes-{model.replace(':', '_').replace('/', '_')}.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        out[arm] = {r["task_id"]: r for r in rows}
    return out


def summarize(picks: list[tuple[str, str]], outcomes: dict, reward: RewardConfig) -> dict[str, Any]:
    obs = [outcomes[arm][tid] for tid, arm in picks]
    q = [o["quality"] for o in obs]
    lat = [o["latency_ms"] for o in obs]
    tok = [o["input_tokens"] + o["output_tokens"] for o in obs]
    return {
        "n": len(obs),
        "quality_mean": round(statistics.mean(q), 4),
        "success_rate": round(sum(x >= SUCCESS_THRESHOLD for x in q) / len(q), 4),
        "latency_ms_mean": round(statistics.mean(lat), 1),
        "latency_ms_p95": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 1),
        "tokens_mean": round(statistics.mean(tok), 1),
        "reward_mean": round(statistics.mean(reward(o) for o in obs), 4),
        "strong_share": round(sum(arm == "strong" for _, arm in picks) / len(picks), 4),
    }


def run_policy(
    make: Any,
    tasks: list[Any],
    outcomes: dict,
    reward: RewardConfig,
    *,
    seeds: int,
    contextual: bool = True,
    delay: int = 0,
    drop_rate: float = 0.0,
) -> dict[str, Any]:
    explore = [t for t in tasks if t.split == "explore"]
    heldout = [t for t in tasks if t.split == "heldout"]
    reps = []
    for seed in range(seeds):
        rng = random.Random(seed)
        pol = make()
        stream = explore[:]
        rng.shuffle(stream)
        pending: list[tuple[int, str, str, float]] = []
        regret = 0.0
        explore_picks = []
        for step, t in enumerate(stream):
            ctx = t.category if contextual else "global"
            arm = pol.choose(ctx, t.category)
            r = reward(outcomes[arm][t.id])
            best = max(reward(outcomes[a][t.id]) for a in ("cheap", "strong"))
            regret += best - r
            explore_picks.append((t.id, arm))
            if rng.random() >= drop_rate:  # missing evaluations never update the router
                pending.append((step + delay, ctx, arm, r))
            while pending and pending[0][0] <= step:  # delayed feedback
                _, c, a, rr = pending.pop(0)
                pol.update(c, a, rr)
        picks = [(t.id, pol.exploit(t.category if contextual else "global", t.category)) for t in heldout]
        reps.append({
            "heldout": summarize(picks, outcomes, reward),
            "explore_regret": round(regret, 3),
            "explore_strong_share": round(sum(a == "strong" for _, a in explore_picks) / len(explore_picks), 4),
            "heldout_by_category": {
                cat: summarize([p for p in picks if _cat(tasks, p[0]) == cat], outcomes, reward)
                for cat in sorted({t.category for t in heldout})
            },
        })
    return _mean_reps(reps)


def _cat(tasks: list[Any], tid: str) -> str:
    return next(t.category for t in tasks if t.id == tid)


def _mean_reps(reps: list[dict[str, Any]]) -> dict[str, Any]:
    def agg(vals: list[float]) -> dict[str, float]:
        return {"mean": round(statistics.mean(vals), 4),
                "stdev": round(statistics.stdev(vals), 4) if len(vals) > 1 else 0.0}

    keys = reps[0]["heldout"].keys()
    out = {"seeds": len(reps), "heldout": {k: agg([r["heldout"][k] for r in reps]) for k in keys}}
    out["explore_regret"] = agg([r["explore_regret"] for r in reps])
    out["explore_strong_share"] = agg([r["explore_strong_share"] for r in reps])
    cats = reps[0]["heldout_by_category"].keys()
    out["heldout_by_category"] = {
        c: {k: round(statistics.mean(r["heldout_by_category"][c][k] for r in reps), 4)
            for k in ("quality_mean", "strong_share", "latency_ms_mean")}
        for c in cats
    }
    return out


def oracle(tasks: list[Any], outcomes: dict, reward: RewardConfig) -> dict[str, Any]:
    heldout = [t for t in tasks if t.split == "heldout"]
    picks = [(t.id, max(("cheap", "strong"), key=lambda a: reward(outcomes[a][t.id]))) for t in heldout]
    return summarize(picks, outcomes, reward)


def nonstationary(outcomes: dict, tasks: list[Any], reward: RewardConfig, *, seeds: int,
                  passes: int = 3, change: str = "cheap_slowdown") -> dict[str, Any]:
    """Model behavior changes halfway through a long stream.

    ``cheap_slowdown``: the cheap model's latency x6 after the change point
    (e.g. resource contention). ``cheap_outage``: the cheap model fails (quality
    0) after the change point. Perturbations are applied to the logged outcomes
    and are synthetic by construction.
    """
    results = {}
    for make in (lambda: UCB1(), lambda: DiscountedUCB(gamma=0.99)):
        shares, tail_rewards = [], []
        for seed in range(seeds):
            rng = random.Random(1000 + seed)
            stream = [t for _ in range(passes) for t in rng.sample(tasks, len(tasks))]
            half = len(stream) // 2
            pol = make()
            after_strong = after_n = 0
            tail = []
            for i, t in enumerate(stream):
                arm = pol.choose(t.category, t.category)
                o = dict(outcomes[arm][t.id])
                if i >= half and arm == "cheap":
                    if change == "cheap_slowdown":
                        o["latency_ms"] *= 6
                    else:
                        o["quality"] = 0.0
                r = reward(o)
                pol.update(t.category, arm, r)
                if i >= half + len(tasks) // 2:  # after an adaptation window
                    after_n += 1
                    after_strong += arm == "strong"
                    tail.append(r)
            shares.append(after_strong / after_n)
            tail_rewards.append(statistics.mean(tail))
        results[make().name] = {
            "post_change_strong_share": round(statistics.mean(shares), 4),
            "post_change_reward_mean": round(statistics.mean(tail_rewards), 4),
        }
    return results


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cheap", required=True)
    ap.add_argument("--strong", required=True)
    ap.add_argument("--seeds", type=int, default=30)
    args = ap.parse_args()

    tasks = build_tasks()
    outcomes = load_outcomes(args.cheap, args.strong)
    missing = [t.id for t in tasks if t.id not in outcomes["cheap"] or t.id not in outcomes["strong"]]
    if missing:
        raise SystemExit(f"{len(missing)} tasks lack outcomes (run evals.run_models first): {missing[:5]}")
    reward = RewardConfig()

    policies = {
        "always_cheap": lambda: Fixed("cheap"),
        "always_strong": lambda: Fixed("strong"),
        "rule_based": lambda: Rule(),
        "ucb1": lambda: UCB1(),
        "discounted_ucb": lambda: DiscountedUCB(gamma=0.99),
    }
    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "models": {"cheap": args.cheap, "strong": args.strong},
        "reward": asdict(reward),
        "success_threshold": SUCCESS_THRESHOLD,
        "rule_table": RULE_TABLE,
        "policies": {},
    }
    for name, make in policies.items():
        seeds = args.seeds if make().learns else 1
        report["policies"][name] = run_policy(make, tasks, outcomes, reward, seeds=seeds)
    report["policies"]["ucb1_global_context"] = run_policy(
        lambda: UCB1(), tasks, outcomes, reward, seeds=args.seeds, contextual=False
    )
    report["oracle_heldout"] = oracle(tasks, outcomes, reward)
    report["feedback_robustness"] = {
        f"delay{d}_drop{int(p * 100)}": run_policy(
            lambda: UCB1(), tasks, outcomes, reward, seeds=args.seeds, delay=d, drop_rate=p
        )["heldout"]
        for d, p in ((0, 0.0), (10, 0.0), (40, 0.0), (0, 0.3), (0, 0.6))
    }
    report["nonstationary"] = {
        "cheap_slowdown_x6": nonstationary(outcomes, tasks, reward, seeds=args.seeds, change="cheap_slowdown"),
        "cheap_outage": nonstationary(outcomes, tasks, reward, seeds=args.seeds, change="cheap_outage"),
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "routing_experiment.json"
    path.write_text(json.dumps(report, indent=2) + "\n")

    s = report["policies"]["always_strong"]["heldout"]
    print(f"{'policy':24} quality  success  lat_ms   tokens  strong%  (heldout, mean of seeds)")
    for name, res in report["policies"].items():
        h = res["heldout"]
        print(f"{name:24} {h['quality_mean']['mean']:.3f}   {h['success_rate']['mean']:.3f}   "
              f"{h['latency_ms_mean']['mean']:7.0f}  {h['tokens_mean']['mean']:6.0f}  "
              f"{h['strong_share']['mean'] * 100:5.1f}")
    print(f"oracle (hindsight)       {report['oracle_heldout']['quality_mean']:.3f}")
    print(f"strong baseline quality {s['quality_mean']['mean']:.3f}; wrote {path}")


if __name__ == "__main__":
    main()
