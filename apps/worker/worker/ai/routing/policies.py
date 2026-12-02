"""Routing policies: which model an adaptive agent step calls (Phase 18).

A policy turns per-model statistics (``Arm``) into a ``Decision``. Statistics
are loaded per (route_key, policy) by ``store.load_arms``; how they are
aggregated depends on the policy's ``view``:

  all         every observation, equally weighted            (UCB1)
  window      the last ``window`` observations of the route  (sliding-window UCB)
  discounted  weight gamma**age, age 0 = newest observation  (discounted UCB)

The UCB family handles the situations a production router meets:

* Cold start. A model with no observations and nothing pending is tried
  first, in candidate order (cheap before strong).
* Delayed rewards. Rewards arrive when a run is evaluated, possibly much
  later. Decisions still awaiting a reward count as ``pending``. They add to
  the arm's count in the exploration bonus, but not to its mean, so a burst
  of concurrent runs does not send every request to the same arm while its
  feedback is outstanding (all pending: the optimistic mean is 1.0).
* Failed inference earns reward 0, recorded immediately (``store``).
* Model availability. A model that recently reported "unavailable" is
  skipped until its cooldown expires. Unavailability is not a reward: an
  outage says nothing about answer quality. If every model is unavailable,
  all are considered again.
* Drift and workload shifts. The window and discounted views forget old
  evidence. An arm that has dropped out of the window looks untried again,
  so it is re-explored.

The always-* and rule policies do not learn. Their decisions are still
recorded, so they can be compared with the learning policies.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from worker.engine import conditions

POLICY_TYPES = ("ucb1", "discounted_ucb", "sliding_window_ucb", "rule", "always_cheap", "always_strong")
MAX_RULES = 20


@dataclass
class Arm:
    n: float = 0.0          # observations (weighted for discounted, windowed for SW)
    mean: float = 0.0       # mean reward over those observations
    pending: int = 0        # decided, reward not yet known (within the pending TTL)
    unavailable: bool = False


@dataclass(frozen=True)
class Decision:
    model: str
    reason: str
    scores: dict[str, float] = field(default_factory=dict)


class Policy:
    name = "policy"
    view = "all"
    learns = False

    def params(self) -> dict[str, Any]:
        return {}

    def select(self, arms: dict[str, Arm], candidates: list[str], labels: dict[str, str],
               features: Any = None) -> Decision:
        raise NotImplementedError


class Fixed(Policy):
    def __init__(self, label: str) -> None:
        self.label = label
        self.name = f"always_{label}"

    def select(self, arms, candidates, labels, features=None) -> Decision:
        return Decision(labels[self.label], f"fixed: always {self.label}")


class Rule(Policy):
    """First matching rule wins; ``default`` otherwise. Conditions use the
    router-node condition language, evaluated against the step's input."""

    name = "rule"

    def __init__(self, rules: list[dict[str, Any]], default: str = "cheap") -> None:
        self.rules = rules
        self.default = default

    def params(self) -> dict[str, Any]:
        return {"rules": self.rules, "default": self.default}

    def select(self, arms, candidates, labels, features=None) -> Decision:
        label, why = self.default, "rule: default"
        for i, rule in enumerate(self.rules):
            if conditions.evaluate(rule["when"], features):
                label, why = rule["model"], f"rule: #{i + 1} matched"
                break
        model = labels.get(label, label)
        if arms.get(model, Arm()).unavailable:
            others = [m for m in candidates if m != model and not arms.get(m, Arm()).unavailable]
            if others:
                return Decision(others[0], f"{why}; {model} unavailable, using {others[0]}")
        return Decision(model, why)


class UCB1(Policy):
    name = "ucb1"
    view = "all"
    learns = True

    def __init__(self, exploration: float = 1.0) -> None:
        self.c = exploration

    def params(self) -> dict[str, Any]:
        return {"exploration": self.c}

    def select(self, arms, candidates, labels, features=None) -> Decision:
        stats = {m: arms.get(m, Arm()) for m in candidates}
        available = [m for m in candidates if not stats[m].unavailable]
        note = ""
        if not available:
            available, note = list(candidates), " (all models reported unavailable; trying all)"
        elif len(available) < len(candidates):
            skipped = [m for m in candidates if m not in available]
            note = f" (skipped unavailable: {', '.join(skipped)})"

        fresh = [m for m in available if stats[m].n <= 1e-9 and stats[m].pending == 0]
        if fresh:
            return Decision(fresh[0], f"exploration: '{fresh[0]}' untried{note}")

        total = sum(stats[m].n + stats[m].pending for m in available)
        scores: dict[str, float] = {}
        for m in available:
            a = stats[m]
            count = a.n + a.pending
            mean = a.mean if a.n > 1e-9 else 1.0  # optimistic until the first reward arrives
            scores[m] = round(mean + self.c * math.sqrt(math.log(total + 1) / count), 6)
        best = max(available, key=lambda m: scores[m])  # ties: candidate order
        greedy = max(available, key=lambda m: (stats[m].mean if stats[m].n > 1e-9 else -1.0))
        kind = "exploit" if best == greedy else "explore"
        return Decision(best, f"UCB ({kind}): highest exploration-adjusted reward{note}", scores)


class DiscountedUCB(UCB1):
    """Garivier & Moulines (2011): evidence of age k weighs gamma**k."""

    name = "discounted_ucb"
    view = "discounted"

    def __init__(self, exploration: float = 1.0, gamma: float = 0.95) -> None:
        super().__init__(exploration)
        self.gamma = gamma

    def params(self) -> dict[str, Any]:
        return {"exploration": self.c, "gamma": self.gamma}

    def horizon(self) -> int:
        """Observations older than this weigh < 1e-4 and are not loaded."""
        return min(5000, max(1, math.ceil(math.log(1e-4) / math.log(self.gamma))))


class SlidingWindowUCB(UCB1):
    """UCB over the route's last ``window`` observations."""

    name = "sliding_window_ucb"
    view = "window"

    def __init__(self, exploration: float = 1.0, window: int = 50) -> None:
        super().__init__(exploration)
        self.window = window

    def params(self) -> dict[str, Any]:
        return {"exploration": self.c, "window": self.window}


class PolicyConfigError(ValueError):
    pass


def build_policy(config: dict[str, Any] | None, *, default_type: str = "ucb1",
                 default_exploration: float = 1.0) -> Policy:
    """Build a policy from an agent step's ``routingPolicy`` config.

    The API validates the same shape when a workflow is saved; this check
    runs again at execution time."""
    cfg = dict(config or {})
    kind = cfg.get("type") or default_type
    if kind not in POLICY_TYPES:
        raise PolicyConfigError(f"unknown routing policy {kind!r}")
    c = _num(cfg, "exploration", default_exploration, 0.0, 10.0)
    if kind == "ucb1":
        return UCB1(c)
    if kind == "discounted_ucb":
        gamma = _num(cfg, "gamma", 0.95, 0.5, 0.9999)
        if gamma >= 1:
            raise PolicyConfigError("gamma must be < 1")
        return DiscountedUCB(c, gamma)
    if kind == "sliding_window_ucb":
        return SlidingWindowUCB(c, int(_num(cfg, "window", 50, 2, 10_000)))
    if kind == "rule":
        rules = cfg.get("rules") or []
        if not isinstance(rules, list) or len(rules) > MAX_RULES:
            raise PolicyConfigError(f"rules must be a list of at most {MAX_RULES}")
        for r in rules:
            if not isinstance(r, dict) or "when" not in r or not isinstance(r.get("model"), str):
                raise PolicyConfigError("each rule needs 'when' (a condition) and 'model'")
            try:
                conditions.validate(r["when"])
            except conditions.ConditionError as exc:
                raise PolicyConfigError(f"invalid rule condition: {exc}") from exc
        return Rule(rules, str(cfg.get("default") or "cheap"))
    return Fixed("cheap" if kind == "always_cheap" else "strong")


def _num(cfg: dict[str, Any], key: str, default: float, lo: float, hi: float) -> float:
    v = cfg.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= v <= hi):
        raise PolicyConfigError(f"{key} must be a number in [{lo}, {hi}]")
    return float(v)


def compute_ucb_score(average_reward: float, pulls: float, total_pulls: float,
                      exploration_weight: float = 1.0) -> float:
    """The UCB1 score used above (no pending decisions)."""
    return average_reward + exploration_weight * math.sqrt(math.log(total_pulls + 1) / pulls)
