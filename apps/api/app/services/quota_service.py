"""Daily quotas in the API: runs and uploads, and the quota view (Phase 45b).

The worker enforces the inference-side metrics with the same ledger
(``worker.quota_ledger``). Limits come from settings; admins are exempt from
per-user limits when ``QUOTA_EXEMPT_ADMINS`` is on, never from the global ones.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import quota_ledger as ledger
from app.core.quota_ledger import QuotaExceededError

__all__ = ["QuotaExceededError", "charge_new_run", "charge_upload", "check_global_storage", "status", "scopes"]

OPTIONS = [
    {"id": "wait", "label": "Wait for the daily reset (00:00 UTC)."},
    {"id": "own_provider", "label": "Connect your own model provider key (Settings > Models and providers); "
                                    "calls on it are billed by that provider and do not use Stagehand's model quota."},
    {"id": "self_host", "label": "Run Stagehand yourself with Docker Compose (docs/deployment/self-hosting.md); "
                                 "you choose the limits."},
]


def _role(db: Session, owner_id: uuid.UUID | None) -> str | None:
    if owner_id is None:
        return None
    from app.db.models.user import User

    return db.scalar(select(User.role).where(User.id == owner_id))


def scopes(db: Session, owner_id: uuid.UUID | None, metric: str) -> list[tuple[str, int | None]]:
    s = get_settings()
    if not s.quota_enabled:
        return []
    out: list[tuple[str, int | None]] = []
    if owner_id is not None and not (s.quota_exempt_admins and _role(db, owner_id) == "admin"):
        out.append((f"user:{owner_id}", getattr(s, f"quota_user_{metric}")))
    out.append(("global", getattr(s, f"quota_global_{metric}")))
    return out


def charge_new_run(db: Session, owner_id: uuid.UUID | None) -> None:
    """Count one new run (create, replay, webhook). Raises QuotaExceededError."""
    sc = scopes(db, owner_id, "runs")
    if sc:
        ledger.charge(db, reservation_id=f"run:{uuid.uuid4()}", metric="runs", amount=1, scopes=sc)


def charge_upload(db: Session, owner_id: uuid.UUID, size_bytes: int) -> None:
    sc = scopes(db, owner_id, "upload_bytes")
    if sc:
        ledger.charge(db, reservation_id=f"upload:{uuid.uuid4()}", metric="upload_bytes", amount=size_bytes,
                      scopes=sc)


def check_global_storage(db: Session, incoming_bytes: int) -> None:
    """Platform-wide stored bytes (all tenants) stay under the configured cap."""
    s = get_settings()
    if not s.quota_enabled:
        return
    from app.db.models.artifact import Artifact

    total = db.scalar(select(func.coalesce(func.sum(Artifact.size_bytes), 0)).where(
        Artifact.deleted_at.is_(None))) or 0
    if total + incoming_bytes > s.quota_global_storage_bytes:
        raise QuotaExceededError("upload_bytes", "global", s.quota_global_storage_bytes, int(total),
                                 ledger.reset_at())


def status(db: Session, owner_id: uuid.UUID) -> dict[str, Any]:
    """What the usage page shows: per-user and platform use today, by metric."""
    s = get_settings()
    day = ledger.today()
    mine = ledger.usage(db, f"user:{owner_id}", day)
    platform = ledger.usage(db, "global", day)
    exempt = bool(s.quota_exempt_admins and _role(db, owner_id) == "admin")
    metrics = []
    for metric, label in ledger.METRICS.items():
        if metric == "byok_spend_microusd":
            continue
        u = mine.get(metric, {"used": 0, "reserved": 0})
        g = platform.get(metric, {"used": 0, "reserved": 0})
        limit = getattr(s, f"quota_user_{metric}")
        glimit = getattr(s, f"quota_global_{metric}")
        metrics.append({
            "metric": metric, "label": label, "used": u["used"], "in_flight": u["reserved"],
            "limit": None if exempt else limit,
            "remaining": None if exempt else max(0, limit - u["used"] - u["reserved"]),
            "platform_used_ratio": round((g["used"] + g["reserved"]) / glimit, 4) if glimit else None,
        })
    from app.db.models.provider_credential import ProviderCredential

    creds = []
    for c in db.scalars(select(ProviderCredential).where(ProviderCredential.owner_id == owner_id)):
        spent = ledger.usage(db, f"credential:{c.id}", day).get("byok_spend_microusd", {"used": 0, "reserved": 0})
        creds.append({"credential_id": str(c.id), "label": c.label, "provider": c.provider,
                      "estimated_spend_today_usd": round(spent["used"] / 1e6, 6),
                      "in_flight_usd": round(spent["reserved"] / 1e6, 6),
                      "daily_spend_limit_usd": float(c.daily_spend_limit_usd)
                      if c.daily_spend_limit_usd is not None else None})
    return {
        "enabled": s.quota_enabled, "day": day.isoformat(), "resets_at": ledger.reset_at(day).isoformat(),
        "reset_rule": "Daily quotas reset at 00:00 UTC.", "exempt_from_user_limits": exempt,
        "metrics": metrics, "provider_credentials": creds,
        "notes": [
            "Stagehand-hosted models run locally on the platform's hardware: they have no per-call charge, "
            "and the daily limits keep the shared hardware available to everyone.",
            "Spend on your own provider keys is estimated by Stagehand from token counts; the provider's "
            "invoice is authoritative. The daily spend limit you set is enforced by Stagehand before each call, "
            "not by the provider.",
        ],
        "options_when_exhausted": OPTIONS,
    }
