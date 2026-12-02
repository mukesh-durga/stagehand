"""The routing reward: one definition for production, replay and online experiments.

Audit A-EV-5: the offline experiments and production used different rewards
(per-call vs whole-run latency; tokens vs cost / run budget). Now every
consumer computes the reward of ONE routed step from that step's own
measurements, normalized by fixed reference constants:

    quality  in [0, 1]       reference-based eval score of the run
    latency  = 1 - min(1, latency_ms / latency_ref_ms)
    resource = 1 - min(1, cost_usd / cost_ref_usd)   when the step had a price
               1 - min(1, tokens / token_ref)        otherwise (local models)
    reward   = 0.7 * quality + 0.2 * latency + 0.1 * resource

Fixed references (not the run's budget) keep the scale stable: the same step
earns the same reward whatever budget the run happened to have. A step whose
call failed earns 0.

The API (which adds quality when a run is evaluated) has its own copy of this
function. Both are checked against ``infra/reward_vectors.json``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


@dataclass(frozen=True)
class RewardConfig:
    w_quality: float = 0.7
    w_latency: float = 0.2
    w_resource: float = 0.1
    latency_ref_ms: float = 8000.0
    token_ref: float = 1000.0
    cost_ref_usd: float = 0.01

    @classmethod
    def from_settings(cls, settings: Any) -> RewardConfig:
        return cls(
            latency_ref_ms=float(getattr(settings, "reward_latency_ref_ms", 8000.0)),
            token_ref=float(getattr(settings, "reward_token_ref", 1000.0)),
            cost_ref_usd=float(getattr(settings, "reward_cost_ref_usd", 0.01)),
        )

    def __call__(self, quality: float, latency_ms: float, tokens: float, cost_usd: float = 0.0) -> float:
        latency = 1 - min(1.0, max(0.0, latency_ms) / self.latency_ref_ms)
        if cost_usd and cost_usd > 0:
            resource = 1 - min(1.0, cost_usd / self.cost_ref_usd)
        else:
            resource = 1 - min(1.0, max(0.0, tokens) / self.token_ref)
        reward = self.w_quality * _clamp(quality) + self.w_latency * latency + self.w_resource * resource
        return round(_clamp(reward), 6)


FAILED_REWARD = 0.0
