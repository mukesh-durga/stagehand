"""Personal model-provider credentials (BYOK, Phase 45a).

Every endpoint is scoped to the signed-in user. Keys are accepted on create
and rotate only; no endpoint returns them.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.orm import Session

from app.api.authz import CurrentUser
from app.config import get_settings
from app.core.hardening import rate_limit
from app.db.postgres import get_db
from app.db.redis import get_redis
from app.services import provider_credentials as svc

router = APIRouter(prefix="/providers", tags=["providers"])

task_rate_limit = rate_limit("provider_tasks", lambda: get_settings().provider_task_rate_limit_per_minute)


class CredentialCreate(BaseModel):
    provider: str = Field(max_length=32)
    label: str = Field(max_length=60)
    api_key: SecretStr | None = None  # SecretStr: never echoed in reprs, logs or validation errors
    base_url: str | None = Field(default=None, max_length=300)
    default_models: dict[str, str | None] | None = None
    auto_route: bool = False
    daily_spend_limit_usd: Decimal | None = None


class CredentialUpdate(BaseModel):
    label: str | None = Field(default=None, max_length=60)
    default_models: dict[str, str | None] | None = None
    auto_route: bool | None = None
    daily_spend_limit_usd: Decimal | None = None


class CredentialRotate(BaseModel):
    api_key: SecretStr | None = None


class DiscoverRequest(BaseModel):
    # Probing sends a few tiny requests per model through *your* key: the
    # provider may charge for them, so it must be asked for explicitly.
    probe_models: list[str] = Field(default_factory=list, max_length=3)
    confirm_provider_charges: bool = False


def _fail(exc: svc.CredentialError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value is not None else None


@router.get("/catalog")
def provider_catalog(user: CurrentUser) -> list[dict[str, Any]]:
    return svc.catalog()


@router.get("/credentials")
def list_credentials(user: CurrentUser, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [svc.to_dict(c) for c in svc.list_for(db, user.id)]


@router.post("/credentials", status_code=status.HTTP_201_CREATED)
def create_credential(body: CredentialCreate, user: CurrentUser, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        cred = svc.create(db, user.id, provider=body.provider, label=body.label, api_key=_secret(body.api_key),
                          base_url=body.base_url, default_models=body.default_models, auto_route=body.auto_route,
                          daily_spend_limit_usd=body.daily_spend_limit_usd)
    except svc.CredentialError as exc:
        raise _fail(exc) from None
    return svc.to_dict(cred)


@router.get("/credentials/{credential_id}")
def get_credential(credential_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return svc.to_dict(svc.get(db, user.id, credential_id))
    except svc.CredentialError as exc:
        raise _fail(exc) from None


@router.patch("/credentials/{credential_id}")
def update_credential(credential_id: uuid.UUID, body: CredentialUpdate, user: CurrentUser,
                      db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        cred = svc.get(db, user.id, credential_id)
        return svc.to_dict(svc.update(db, cred, body.model_dump(exclude_unset=True)))
    except svc.CredentialError as exc:
        raise _fail(exc) from None


@router.post("/credentials/{credential_id}/rotate")
def rotate_credential(credential_id: uuid.UUID, body: CredentialRotate, user: CurrentUser,
                      db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return svc.to_dict(svc.rotate(db, svc.get(db, user.id, credential_id), _secret(body.api_key)))
    except svc.CredentialError as exc:
        raise _fail(exc) from None


@router.post("/credentials/{credential_id}/revoke")
def revoke_credential(credential_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return svc.to_dict(svc.revoke(db, svc.get(db, user.id, credential_id)))
    except svc.CredentialError as exc:
        raise _fail(exc) from None


@router.delete("/credentials/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_credential(credential_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> Response:
    try:
        svc.delete(db, svc.get(db, user.id, credential_id))
    except svc.CredentialError as exc:
        raise _fail(exc) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/credentials/{credential_id}/test", status_code=status.HTTP_202_ACCEPTED,
             dependencies=[Depends(task_rate_limit)])
def test_credential(credential_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db),
                    redis_client: Any = Depends(get_redis)) -> dict[str, Any]:
    """Queue a connectivity test (lists the provider's models; no generation,
    so no tokens are billed). The result lands on the credential's last_test."""
    try:
        cred = svc.get(db, user.id, credential_id)
        return {"task_id": svc.enqueue_task(db, redis_client, cred, "test"), "status": "queued"}
    except svc.CredentialError as exc:
        raise _fail(exc) from None


@router.post("/credentials/{credential_id}/discover", status_code=status.HTTP_202_ACCEPTED,
             dependencies=[Depends(task_rate_limit)])
def discover_models(credential_id: uuid.UUID, body: DiscoverRequest, user: CurrentUser,
                    db: Session = Depends(get_db), redis_client: Any = Depends(get_redis)) -> dict[str, Any]:
    """Queue model discovery: list models, and optionally probe up to three of
    them (text, structured output, images) through the user's own key."""
    if body.probe_models and not body.confirm_provider_charges:
        raise HTTPException(status_code=400, detail="Probing calls the provider with your key and may be "
                                                    "charged by them: set confirm_provider_charges.")
    try:
        for m in body.probe_models:
            svc.check_default_models({"light": m})  # model-name syntax check
        cred = svc.get(db, user.id, credential_id)
        task_id = svc.enqueue_task(db, redis_client, cred, "discover", {"probe_models": list(body.probe_models)})
        return {"task_id": task_id, "status": "queued"}
    except svc.CredentialError as exc:
        raise _fail(exc) from None
