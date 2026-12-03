"""Inbound webhooks: an external system starts a workflow run (Phase 25).

Protocol (the sender signs every delivery):

    POST /hooks/{endpoint_id}
    X-Stagehand-Event-Id:   sender's unique id for this event (≤ 200 chars)
    X-Stagehand-Timestamp:  unix seconds
    X-Stagehand-Signature:  v1=<hex HMAC-SHA256(secret, "<timestamp>.<raw body>")>
    body: a JSON object → the run's input

* **Authentication** is the signature. The secret is shown once to the
  workflow owner, and is derived as HMAC(WEBHOOK_SIGNING_KEY,
  "<endpoint id>:<nonce>"); nothing secret is stored. Rotating changes the nonce.
* **Replay protection:** the timestamp must be within
  ``WEBHOOK_TOLERANCE_SECONDS``; a replay inside that window is a duplicate.
* **Idempotency:** the delivery row (unique per endpoint and event id) commits
  in the same transaction as the run, so a redelivered event returns the run it
  already started and never starts a second one.
* **Admission:** webhook runs pass the same admission limits as any run; a
  full queue answers 429 + Retry-After, and the sender retries.
* Unknown endpoint, bad signature and stale timestamp all answer 401 with the
  same body (no oracle).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.run import WorkflowRun
from app.db.models.webhook import WebhookDelivery, WebhookEndpoint
from app.db.models.workflow import Workflow
from app.services import run_service


class WebhookAuthError(Exception):
    """Unknown endpoint, bad signature or stale timestamp (-> 401)."""


class WebhookPayloadError(Exception):
    """Body too large or not a JSON object (-> 400/413)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class WebhooksDisabledError(Exception):
    """No signing key in production (-> 503)."""


def _signing_key() -> bytes:
    s = get_settings()
    if s.webhook_signing_key:
        return s.webhook_signing_key.encode()
    if s.app_env == "production":
        raise WebhooksDisabledError("set WEBHOOK_SIGNING_KEY to enable webhooks")
    # Development: a separate key derived from the JWT secret (domain-separated).
    return hmac.new(s.jwt_secret_key.encode(), b"stagehand-webhooks-v1", hashlib.sha256).digest()


def secret_for(endpoint: WebhookEndpoint) -> str:
    mac = hmac.new(_signing_key(), f"{endpoint.id}:{endpoint.secret_nonce}".encode(), hashlib.sha256)
    return "whsec_" + mac.hexdigest()


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return "v1=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def get_endpoint(db: Session, workflow_id: uuid.UUID) -> WebhookEndpoint | None:
    return db.scalar(select(WebhookEndpoint).where(WebhookEndpoint.workflow_id == workflow_id))


def enable_or_rotate(db: Session, workflow_id: uuid.UUID) -> tuple[WebhookEndpoint, str, bool]:
    """Create the endpoint, or rotate its secret. Returns (endpoint, secret, rotated)."""
    _signing_key()  # fail before writing anything when disabled
    endpoint = get_endpoint(db, workflow_id)
    rotated = endpoint is not None
    if endpoint is None:
        endpoint = WebhookEndpoint(workflow_id=workflow_id, secret_nonce=secrets.token_hex(16))
        db.add(endpoint)
    else:
        endpoint.secret_nonce = secrets.token_hex(16)
        endpoint.rotated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(endpoint)
    return endpoint, secret_for(endpoint), rotated


def disable(db: Session, workflow_id: uuid.UUID) -> bool:
    endpoint = get_endpoint(db, workflow_id)
    if endpoint is None:
        return False
    db.delete(endpoint)
    db.commit()
    return True


@dataclass
class Accepted:
    run_id: uuid.UUID
    duplicate: bool


def _verify(endpoint: WebhookEndpoint | None, event_id: str, timestamp: str, signature: str, body: bytes) -> None:
    s = get_settings()
    if endpoint is None or not event_id or len(event_id) > 200:
        raise WebhookAuthError()
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        raise WebhookAuthError() from None
    if abs(time.time() - ts) > s.webhook_tolerance_seconds:
        raise WebhookAuthError()
    expected = sign(secret_for(endpoint), timestamp, body)
    # Several signatures may be sent (e.g. during rotation): any valid one passes.
    if not any(hmac.compare_digest(expected, candidate.strip()) for candidate in signature.split(",")):
        raise WebhookAuthError()


def receive(db: Session, redis_client: redis.Redis, endpoint_id: str, *, event_id: str, timestamp: str,
            signature: str, body: bytes) -> Accepted:
    s = get_settings()
    _signing_key()
    if len(body) > s.webhook_max_body_bytes:
        raise WebhookPayloadError(f"body exceeds {s.webhook_max_body_bytes} bytes", 413)
    try:
        endpoint = db.get(WebhookEndpoint, uuid.UUID(endpoint_id))
    except ValueError:
        endpoint = None
    _verify(endpoint, event_id, timestamp, signature, body)  # before parsing anything
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise WebhookPayloadError("body is not JSON") from exc
    if not isinstance(payload, dict):
        raise WebhookPayloadError("body must be a JSON object")

    prior = db.scalar(select(WebhookDelivery).where(WebhookDelivery.endpoint_id == endpoint.id,
                                                   WebhookDelivery.event_id == event_id))
    if prior is not None and prior.run_id is not None:
        return Accepted(prior.run_id, duplicate=True)

    workflow = db.get(Workflow, endpoint.workflow_id)
    if workflow is None or workflow.current_version_id is None:
        raise WebhookAuthError()
    from app.services.artifact_service import (
        ArtifactReferenceError,
        check_artifact_modalities,
        validate_run_artifacts,
    )

    try:  # a signed payload may name the owner's artifacts, checked like any run input
        validate_run_artifacts(db, workflow.owner_id, payload)
        check_artifact_modalities(db, workflow.owner_id, payload,
                                  run_service._graph_of(db, workflow.current_version_id))
    except ArtifactReferenceError as exc:
        raise WebhookPayloadError(str(exc)) from exc
    run_service._admit(db, workflow.id, workflow.owner_id)  # may raise QueueFullError (429)
    from app.services import quota_service

    quota_service.charge_new_run(db, workflow.owner_id)  # may raise QuotaExceededError (429)
    run = WorkflowRun(workflow_id=workflow.id, workflow_version_id=workflow.current_version_id, status="queued",
                      input_json=payload, run_config_json=run_service._resolve_run_config(None))
    db.add(run)
    db.flush()
    db.add(WebhookDelivery(endpoint_id=endpoint.id, event_id=event_id, run_id=run.id))
    try:
        db.commit()  # run + delivery together, or neither
    except IntegrityError:
        # A concurrent delivery of the same event won the race.
        db.rollback()
        prior = db.scalar(select(WebhookDelivery).where(WebhookDelivery.endpoint_id == endpoint.id,
                                                       WebhookDelivery.event_id == event_id))
        if prior is None or prior.run_id is None:
            raise
        return Accepted(prior.run_id, duplicate=True)
    db.refresh(run)
    run_service._dispatch_run(db, redis_client, run, run.run_config_json or {}, None)
    return Accepted(run.id, duplicate=False)
