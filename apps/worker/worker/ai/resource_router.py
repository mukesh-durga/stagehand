"""Capability- and resource-aware model routing (Phase 45c).

A step's candidates come from two resource pools:

* **free**: Stagehand-hosted models in this worker's capability registry
  (local Ollama; the mock in tests). No per-call charge; daily quotas apply.
* **byok**: the run owner's own provider credentials. A credential is
  *authorised* for a step only when the step names it (``credentialId``) or
  the step's resource mode is ``byok_only``/``auto`` and the user switched on
  ``auto_route`` for that credential. Nothing else ever spends a user's money.

``plan`` filters every candidate by capability first (a BYOK model's
capabilities beyond plain text count only if that model passed a probe run
through the user's own key), then by resource mode, then orders them:

* ``free_only``  hosted models only (the default, and the old behaviour);
* ``byok_only``  authorised credentials only;
* ``auto``       hosted models first; authorised credentials after them, used
                 when no hosted model can serve the step, its model is
                 unavailable, or the hosted-model quota is exhausted.

Callers try candidates in order, moving on only for "this candidate cannot
serve" errors (model unavailable, hosted quota exhausted); a credential that
fails is never replaced by the platform's own keys, and a BYOK spend limit
stops the step. Decisions are traced without credentials.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from worker.ai import capabilities as caps
from worker.ai import capability_router

MODES = ("free_only", "byok_only", "auto")
# Roles a credential's default models fill, by what the step needs.
_ROLE_FOR = {"image_understanding": "vision", "embedding": "embedding"}


@dataclass
class Candidate:
    resource: str  # free | byok
    model: str
    provider: str
    build: Callable[[], Any]  # returns a ModelProvider
    capability_states: dict[str, str] = field(default_factory=dict)
    credential_id: str | None = None
    label: str | None = None

    def describe(self) -> dict[str, Any]:
        out = {"resource": self.resource, "model": self.model, "provider": self.provider}
        if self.credential_id:
            out["provider_connection_id"] = self.credential_id
        return out


@dataclass
class Plan:
    mode: str
    required: list[str]
    candidates: list[Candidate]
    excluded: dict[str, str]

    def report(self) -> dict[str, Any]:
        first = self.candidates[0] if self.candidates else None
        return {"resource_mode": self.mode, "required_capabilities": self.required,
                "eligible_models": [c.describe() for c in self.candidates], "excluded_models": self.excluded,
                "selected_model": first.model if first else None,
                "selected_resource": first.resource if first else None,
                "capability_states": first.capability_states if first else {}}


def _credentials(owner_id: str | None, credential_id: str | None) -> list[Any]:
    from sqlalchemy import select

    from worker import artifacts
    from worker.models import ProviderCredential

    if not owner_id:
        return []
    with artifacts.session_factory() as db:
        stmt = select(ProviderCredential).where(ProviderCredential.owner_id == uuid.UUID(owner_id))
        if credential_id:
            stmt = stmt.where(ProviderCredential.id == uuid.UUID(str(credential_id)))
        rows = list(db.scalars(stmt.order_by(ProviderCredential.created_at)))
        return [(str(r.id), r.label, r.provider, r.status, r.auto_route, dict(r.default_models or {}),
                 dict(r.models_json or {})) for r in rows]


def _byok_states(models_json: dict[str, Any], model: str, required: list[str]) -> tuple[dict[str, str], list[str]]:
    probe = ((models_json.get("probes") or {}).get(model) or {}).get("results") or {}
    states, missing = {}, []
    for cap in required:
        if cap == "text_generation":
            states[cap] = "verified" if probe.get(cap, {}).get("passed") else "declared"
            continue  # the user chose this model for text; plain text needs no probe
        if probe.get(cap, {}).get("passed"):
            states[cap] = "verified"
        else:
            states[cap] = "failed" if cap in probe else "unprobed"
            missing.append(f"{cap}={states[cap]}")
    return states, missing


def byok_candidates(owner_id: str | None, required: list[str], *, credential_id: str | None, pinned: str | None,
                    explicit: bool) -> tuple[list[Candidate], dict[str, str]]:
    from worker.ai.providers import byok

    cands, excluded = [], {}
    role = next((_ROLE_FOR[c] for c in required if c in _ROLE_FOR), "strong")
    for cid, label, provider, status, auto_route, defaults, models_json in _credentials(owner_id, credential_id):
        key = f"byok:{label}"  # not "credential:": trace redaction masks such keys
        if status != "active":
            excluded[key] = f"credential is {status}"
            continue
        if not explicit and not auto_route:
            excluded[key] = "automatic use not enabled for this credential"
            continue
        if "embedding" in required:
            excluded[key] = "embeddings through personal providers are not supported in this release"
            continue
        model = pinned or defaults.get(role) or (defaults.get("light") if role == "strong" else None)
        if not model:
            excluded[key] = f"no {role} model set on the credential"
            continue
        states, missing = _byok_states(models_json, model, required)
        if missing:
            excluded[f"{key}/{model}"] = "lacks " + ", ".join(missing) + " (run discovery with a probe)"
            continue
        cands.append(Candidate("byok", model, f"byok_{provider}",
                               build=lambda c=cid: byok.provider_for(c, owner_id), capability_states=states,
                               credential_id=cid, label=label))
    if explicit and credential_id and not cands and not excluded:
        excluded[f"byok:{credential_id}"] = "not found for this workflow's owner"
    return cands, excluded


def free_candidates(required: list[str], *, pinned: str | None, prefer_role: str | None) -> tuple[list[Candidate], dict[str, str]]:
    from worker.ai.model_router import get_provider

    try:
        first = capability_router.select(required, pinned=pinned, prefer_role=prefer_role)
    except capability_router.CapabilityError as exc:
        excluded = dict(exc.report.get("excluded_models") or {})
        if pinned:  # keep the precise reason for a pinned model
            excluded.setdefault(f"pinned:{pinned}", str(exc).split(" Required:")[0])
        return [], excluded
    entries = {e.model: e for e in caps.registry()}
    ordered = [first.model] + ([] if pinned else [m for m in first.eligible if m != first.model])
    out = [Candidate("free", m, entries[m].provider, build=get_provider,
                     capability_states={c: entries[m].state(c) or "" for c in required}) for m in ordered]
    return out, dict(first.excluded)


def plan(required: list[str], *, mode: str, owner_id: str | None, credential_id: str | None = None,
         pinned: str | None = None, prefer_role: str | None = None) -> Plan:
    if credential_id:  # the step names a credential: that credential only
        cands, excluded = byok_candidates(owner_id, required, credential_id=credential_id, pinned=pinned,
                                          explicit=True)
        result = Plan("credential", required, cands, excluded)
    else:
        if mode not in MODES:
            raise capability_router.CapabilityError(f"unknown resource mode {mode!r} (use {', '.join(MODES)})")
        free, fx = free_candidates(required, pinned=pinned, prefer_role=prefer_role) \
            if mode != "byok_only" else ([], {})
        mine, bx = byok_candidates(owner_id, required, credential_id=None, pinned=None, explicit=False) \
            if mode != "free_only" else ([], {})
        result = Plan(mode, required, free + mine, {**fx, **bx})
    if not result.candidates:
        considered = ", ".join(f"{k} ({v})" for k, v in result.excluded.items()) or "nothing registered"
        raise capability_router.CapabilityError(
            f"No authorised model can serve this step (resource mode {result.mode}). Required: "
            f"{', '.join(required)}. Considered: {considered}.", result.report())
    return result
