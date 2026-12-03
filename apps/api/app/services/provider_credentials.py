"""Bring-your-own-key provider credentials (Phase 45a).

* A key is sealed for the workers on arrival (``app.core.sealedbox``); the API
  keeps only the ciphertext and a four-character hint. No endpoint returns
  the key, and the API process cannot decrypt it.
* Every query is scoped to the owner; another user's credential id answers
  "not found".
* Connectivity tests and model discovery need the key, so they run in a
  worker: the API queues a task holding ids only (never the key).
* Revoking wipes the ciphertext; a revoked credential can be used again only
  by rotating in a new key. Workers re-check status and ownership on every
  call, so queued, retried, recovered and replayed runs cannot use a revoked
  or foreign credential.

Charges for calls made with a credential go to the user's provider account.
Stagehand never buys, resells or marks up provider usage.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import sealedbox
from app.db.models.provider_credential import ProviderCredential

logger = logging.getLogger(__name__)

# What each provider needs. Official endpoints are fixed: a user cannot point
# an "openai" credential at another host.
CATALOG: dict[str, dict[str, Any]] = {
    "openai": {"name": "OpenAI", "base_url": "https://api.openai.com/v1", "custom_base_url": False,
               "key_required": True, "billing": "Charged by OpenAI to your account."},
    "anthropic": {"name": "Anthropic", "base_url": "https://api.anthropic.com/v1", "custom_base_url": False,
                  "key_required": True, "billing": "Charged by Anthropic to your account."},
    "gemini": {"name": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta",
               "custom_base_url": False, "key_required": True,
               "billing": "Charged by Google to your account (free-tier limits are Google's)."},
    "openai_compatible": {"name": "OpenAI-compatible endpoint", "base_url": None, "custom_base_url": True,
                          "key_required": False,
                          "billing": "Charged (if at all) by whoever operates the endpoint."},
}
ROLES = ("light", "strong", "vision", "embedding")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}")
_KEY = re.compile(r"[\x21-\x7e]{8,512}")  # printable ASCII, no spaces
_METADATA = {"169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254"}


class CredentialError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class CredentialNotFoundError(CredentialError):
    def __init__(self) -> None:
        super().__init__("Credential not found", 404)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _public_key() -> str:
    key = get_settings().credential_public_key
    if not get_settings().byok_enabled:
        raise CredentialError("Personal provider credentials are disabled on this deployment.", 503)
    if not key:
        raise CredentialError("This deployment has not configured credential storage "
                              "(CREDENTIAL_PUBLIC_KEY); personal provider keys cannot be saved.", 503)
    return key


def is_loopback_name(host: str) -> bool:
    """Names that resolve to this machine (audit B-6: "localhost." and
    "ip6-localhost" used to pass the loopback gate)."""
    h = host.lower().rstrip(".")
    return h in ("localhost", "ip6-localhost", "ip6-loopback") or h.endswith(".localhost")


def check_base_url(url: str | None, provider: str) -> str | None:
    """Static checks; the worker re-checks every resolved address at connect time."""
    spec = CATALOG[provider]
    if not spec["custom_base_url"]:
        if url not in (None, "", spec["base_url"]):
            raise CredentialError(f"{spec['name']} credentials always use {spec['base_url']}.")
        return None
    if not url:
        raise CredentialError("An OpenAI-compatible credential needs a base URL, e.g. https://host/v1.")
    s = get_settings()
    if len(url) > 300:
        raise CredentialError("Base URL is too long.")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise CredentialError("Base URL must be an http(s) URL with a host.")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise CredentialError("Base URL must not contain credentials, a query or a fragment.")
    loopback = is_loopback_name(host)
    try:
        ip = ipaddress.ip_address(host)
        loopback = ip.is_loopback
        if str(ip) in _METADATA or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            raise CredentialError("Base URL points at a non-routable or metadata address.")
        if ip.is_private and not loopback:
            raise CredentialError("Base URL points at a private network address.")
    except ValueError:
        pass
    if loopback and not s.byok_allow_loopback_endpoints:
        raise CredentialError("Endpoints on the server itself are only allowed on self-hosted installs "
                              "(BYOK_ALLOW_LOOPBACK_ENDPOINTS).")
    if parts.scheme == "http" and not loopback:
        raise CredentialError("Base URL must use https.")
    allowed = [h.strip().lower() for h in s.byok_compatible_allowed_hosts.split(",") if h.strip()]
    if allowed and host not in allowed and not loopback:
        raise CredentialError(f"Host {host} is not in this deployment's allowed endpoint list.")
    return url.rstrip("/")


def _check_key(api_key: str | None, provider: str) -> str:
    key = (api_key or "").strip()
    if not key and not CATALOG[provider]["key_required"]:
        return ""
    if not _KEY.fullmatch(key):
        raise CredentialError("API key must be 8-512 printable characters without spaces.")
    return key


def check_default_models(value: Any) -> dict[str, str]:
    if value in (None, {}):
        return {}
    if not isinstance(value, dict) or set(value) - set(ROLES):
        raise CredentialError(f"default_models takes the roles {', '.join(ROLES)}.")
    out = {}
    for role, model in value.items():
        if model in (None, ""):
            continue
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            raise CredentialError(f"default_models.{role} must be a model name.")
        out[role] = model
    return out


def _seal(cred: ProviderCredential, api_key: str) -> None:
    pub = _public_key()
    cred.ciphertext = sealedbox.seal(api_key, pub, sealedbox.aad_for(cred.owner_id, cred.id, cred.provider,
                                                                     cred.base_url))
    cred.key_id = sealedbox.key_id(pub)
    cred.secret_hint = ("…" + api_key[-4:]) if len(api_key) >= 12 else ("set" if api_key else "none")


def create(db: Session, owner_id: uuid.UUID, *, provider: str, label: str, api_key: str | None,
           base_url: str | None = None, default_models: Any = None, auto_route: bool = False,
           daily_spend_limit_usd: Decimal | None = None) -> ProviderCredential:
    if provider not in CATALOG:
        raise CredentialError(f"Unknown provider {provider!r}; supported: {', '.join(CATALOG)}.")
    _public_key()
    label = (label or "").strip()
    if not 1 <= len(label) <= 60:
        raise CredentialError("Label must be 1-60 characters.")
    count = db.scalar(select(func.count()).select_from(ProviderCredential).where(
        ProviderCredential.owner_id == owner_id))
    if (count or 0) >= get_settings().byok_max_credentials_per_user:
        raise CredentialError("You have reached the limit of stored provider credentials.", 409)
    cred = ProviderCredential(id=uuid.uuid4(), owner_id=owner_id, provider=provider, label=label,
                              base_url=check_base_url(base_url, provider), status="active",
                              default_models=check_default_models(default_models), models_json={},
                              auto_route=bool(auto_route), daily_spend_limit_usd=_limit(daily_spend_limit_usd))
    _seal(cred, _check_key(api_key, provider))
    db.add(cred)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise CredentialError("You already have a credential with this label.", 409) from None
    db.refresh(cred)
    logger.info("provider credential created", extra={"credential_id": str(cred.id), "provider": provider})
    return cred


def _limit(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        d = Decimal(str(value))
    except Exception:  # noqa: BLE001
        raise CredentialError("daily_spend_limit_usd must be a number.") from None
    if not Decimal("0") <= d <= Decimal("100000"):
        raise CredentialError("daily_spend_limit_usd must be between 0 and 100000.")
    return d


def list_for(db: Session, owner_id: uuid.UUID) -> list[ProviderCredential]:
    return list(db.scalars(select(ProviderCredential).where(ProviderCredential.owner_id == owner_id)
                           .order_by(ProviderCredential.created_at)))


def get(db: Session, owner_id: uuid.UUID, credential_id: uuid.UUID) -> ProviderCredential:
    cred = db.get(ProviderCredential, credential_id)
    if cred is None or cred.owner_id != owner_id:
        raise CredentialNotFoundError()
    return cred


def update(db: Session, cred: ProviderCredential, changes: dict[str, Any]) -> ProviderCredential:
    if "label" in changes and changes["label"] is not None:
        label = str(changes["label"]).strip()
        if not 1 <= len(label) <= 60:
            raise CredentialError("Label must be 1-60 characters.")
        cred.label = label
    if "default_models" in changes and changes["default_models"] is not None:
        cred.default_models = check_default_models(changes["default_models"])
    if "auto_route" in changes and changes["auto_route"] is not None:
        cred.auto_route = bool(changes["auto_route"])
    if "daily_spend_limit_usd" in changes:
        cred.daily_spend_limit_usd = _limit(changes["daily_spend_limit_usd"])
    cred.updated_at = _now()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise CredentialError("You already have a credential with this label.", 409) from None
    db.refresh(cred)
    return cred


def rotate(db: Session, cred: ProviderCredential, api_key: str | None) -> ProviderCredential:
    """Replace the key (also re-activates a revoked credential)."""
    _seal(cred, _check_key(api_key, cred.provider))
    cred.status, cred.revoked_at, cred.rotated_at, cred.updated_at = "active", None, _now(), _now()
    cred.last_test_status = cred.last_test_detail = None
    cred.last_test_at = None
    db.commit()
    db.refresh(cred)
    logger.info("provider credential rotated", extra={"credential_id": str(cred.id)})
    return cred


def revoke(db: Session, cred: ProviderCredential) -> ProviderCredential:
    """Stop all use now and destroy the stored key material."""
    cred.status, cred.revoked_at, cred.updated_at = "revoked", _now(), _now()
    cred.ciphertext = b"\x00"
    cred.secret_hint = "revoked"
    db.commit()
    db.refresh(cred)
    logger.info("provider credential revoked", extra={"credential_id": str(cred.id)})
    return cred


def delete(db: Session, cred: ProviderCredential) -> None:
    db.delete(cred)
    db.commit()
    logger.info("provider credential deleted", extra={"credential_id": str(cred.id)})


def enqueue_task(db: Session, redis_client: Any, cred: ProviderCredential, op: str,
                 params: dict[str, Any] | None = None) -> str:
    """Ask a worker to test the credential or discover its models. The task
    carries ids and options only; the worker opens the key itself."""
    if cred.status != "active":
        raise CredentialError("This credential is revoked; rotate in a new key first.", 409)
    task_id = uuid.uuid4().hex
    payload = {"task_id": task_id, "op": op, "credential_id": str(cred.id), "owner_id": str(cred.owner_id),
               "params": params or {}, "requested_at": _now().isoformat()}
    redis_client.lpush(get_settings().provider_task_queue_key, json.dumps(payload))
    cred.last_test_status = "pending" if op == "test" else cred.last_test_status
    cred.updated_at = _now()
    db.commit()
    return task_id


def to_dict(cred: ProviderCredential) -> dict[str, Any]:
    """Public view: never the key or ciphertext."""
    spec = CATALOG.get(cred.provider, {})
    return {
        "id": str(cred.id), "provider": cred.provider, "provider_name": spec.get("name", cred.provider),
        "label": cred.label, "base_url": cred.base_url or spec.get("base_url"), "secret_hint": cred.secret_hint,
        "status": cred.status, "default_models": cred.default_models or {}, "models": cred.models_json or {},
        "auto_route": cred.auto_route,
        "daily_spend_limit_usd": float(cred.daily_spend_limit_usd) if cred.daily_spend_limit_usd is not None
        else None,
        "spend_limit_note": "Enforced by Stagehand before each call; your provider's own billing limits are separate.",
        "billing": spec.get("billing"),
        "last_test": {"status": cred.last_test_status, "detail": cred.last_test_detail,
                      "latency_ms": cred.last_test_latency_ms,
                      "at": cred.last_test_at.isoformat() if cred.last_test_at else None},
        "created_at": cred.created_at.isoformat() if cred.created_at else None,
        "rotated_at": cred.rotated_at.isoformat() if cred.rotated_at else None,
        "revoked_at": cred.revoked_at.isoformat() if cred.revoked_at else None,
    }


def catalog() -> list[dict[str, Any]]:
    s = get_settings()
    return [{"provider": k, **v, "available": bool(s.byok_enabled and s.credential_public_key)}
            for k, v in CATALOG.items()]


def check_graph_credentials(db: Session, graph: Any, owner_id: uuid.UUID | None) -> None:
    """Steps may only name their owner's own credentials (re-checked by the
    worker at every call, which also enforces revocation)."""
    from app.services.exceptions import GraphValidationError

    for node in getattr(graph, "nodes", None) or []:
        ref = (node.config or {}).get("credentialId")
        if ref in (None, ""):
            continue
        try:
            cid = uuid.UUID(str(ref))
        except ValueError:
            raise GraphValidationError(f"Step '{node.id}': credentialId must be a credential id.") from None
        cred = db.get(ProviderCredential, cid)
        if owner_id is None or cred is None or cred.owner_id != owner_id:
            raise GraphValidationError(f"Step '{node.id}' uses a provider credential that is not yours.")
