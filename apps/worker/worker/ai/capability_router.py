"""Capability-first model selection (Phase 41, extended for resource routing in 45c).

Selection runs in two stages, in this order:

1. **Filter.** Keep only models whose registry entry *has* every required
   capability (``verified``; ``simulated`` only on the mock provider) and is
   available on this worker. Every excluded model is listed with the reason.
2. **Choose.** Among the survivors, apply the node's policy: a pinned model,
   then the configured role order (e.g. the ``vision`` role), then the rest.

If nothing survives, ``CapabilityError`` says what was required, what was
considered and why each was rejected. Inputs are never dropped to make a
model "fit": a node that needs images fails rather than calling a text model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from worker.ai import capabilities as caps
from worker.config import get_settings


class CapabilityError(Exception):
    """No eligible model for the required capabilities. Permanent for the run."""

    def __init__(self, message: str, report: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.report = report or {}


@dataclass
class Selection:
    model: str
    provider: str
    entry: caps.ModelEntry
    required: list[str]
    eligible: list[str]
    excluded: dict[str, str] = field(default_factory=dict)
    reason: str = ""

    def report(self) -> dict[str, Any]:
        """Trace metadata for ``capability_filtered``: no credentials, no content."""
        return {
            "required_capabilities": self.required,
            "eligible_models": self.eligible,
            "excluded_models": self.excluded,
            "selected_model": self.model,
            "selected_provider": self.provider,
            "capability_states": {c: self.entry.state(c) for c in self.required},
            "reason": self.reason,
        }


def _allow_simulated() -> bool:
    return (get_settings().model_provider or "auto").lower() in ("mock", "auto")


def _why_not(entry: caps.ModelEntry, required: list[str], allow_simulated: bool) -> str | None:
    if entry.kind != "model":
        return "processor, not a model"
    if not entry.available:
        return "not available on this worker"
    missing = []
    for c in required:
        if not entry.has(c, allow_simulated=allow_simulated):
            missing.append(f"{c}={entry.state(c) or 'absent'}")
    return ("lacks " + ", ".join(missing)) if missing else None


def select(required: list[str], *, pinned: str | None = None, prefer_role: str | None = None,
           exclude: set[str] | None = None, entries: list[caps.ModelEntry] | None = None) -> Selection:
    """Pick a model that has every ``required`` capability."""
    entries = caps.registry() if entries is None else entries
    allow_sim = _allow_simulated()
    exclude = {m.removesuffix(":latest") for m in (exclude or set())}
    excluded: dict[str, str] = {}
    eligible: list[caps.ModelEntry] = []
    for e in entries:
        if e.kind != "model":
            continue
        if e.model.removesuffix(":latest") in exclude:
            excluded[e.model] = "already tried in this call"
            continue
        why = _why_not(e, required, allow_sim)
        if why:
            excluded[e.model] = why
        else:
            eligible.append(e)

    def fail(msg: str) -> CapabilityError:
        considered = ", ".join(f"{m} ({r})" for m, r in excluded.items()) or "no models registered"
        return CapabilityError(f"{msg} Required: {', '.join(required)}. Considered: {considered}.",
                               {"required_capabilities": required, "eligible_models": [e.model for e in eligible],
                                "excluded_models": excluded, "pinned_model": pinned})

    if pinned:
        base = pinned.removesuffix(":latest")
        hit = next((e for e in eligible if e.model.removesuffix(":latest") == base), None)
        if hit is None:
            reason = next((r for m, r in excluded.items() if m.removesuffix(":latest") == base),
                          "not registered on this worker")
            raise fail(f"Pinned model {pinned} cannot serve this step: {reason}.")
        chosen, why = hit, "pinned by the node configuration"
    else:
        if not eligible:
            raise fail("No available model has the required capabilities.")
        role_hits = [e for e in eligible if prefer_role and prefer_role in e.roles]
        if role_hits:
            chosen, why = role_hits[0], f"configured {prefer_role} model"
        else:
            # No configured model for the role: the one with the fewest input
            # modalities, so a text step does not load a larger vision model.
            chosen = min(eligible, key=lambda e: (len(e.input_modalities), e.model))
            why = f"no configured {prefer_role} model; smallest eligible modality set" if prefer_role \
                else "smallest eligible modality set"
    return Selection(model=chosen.model, provider=chosen.provider, entry=chosen, required=list(required),
                     eligible=[e.model for e in eligible], excluded=excluded, reason=why)
