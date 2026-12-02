"""WebSocket live trace streaming.

WS /ws/runs/{run_id} replays and streams a run's trace events from the Redis list
`run:{run_id}:events` (written by the worker in Milestone 7). Events already present
when a client connects are sent first (catch-up), then new events are streamed as
they arrive. The connection closes once a terminal event (run_completed/run_failed)
is delivered.
"""

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from sqlalchemy import select

from app.core import trace_fields
from app.db.models.run import WorkflowRun
from app.db.models.user import AuthSession
from app.db.models.workflow import Workflow
from app.services import auth_service
from app.services.exceptions import InvalidTokenError
from app.db.postgres import get_db
from app.db.redis import get_async_redis, run_events_key

logger = logging.getLogger(__name__)

router = APIRouter()

_POLL_INTERVAL_SECONDS = 0.3
_TERMINAL_EVENTS = {"run_completed", "run_failed", "run_cancelled", "run_needs_reconciliation"}
_TERMINAL_STATUSES = {"completed", "failed", "cancelled", "dead_lettered", "needs_reconciliation"}
# With no new live events for this many polls, consult Postgres: the live list
# may be gone (expired, Redis restarted) or the run may have ended without a
# terminal event (dead-lettered). Without this the socket polls forever.
_STATUS_CHECK_EVERY = 10


SESSION_RECHECK_SECONDS = 30.0


def _session_active(db: Session, session_id: uuid.UUID) -> bool:
    try:
        s = db.get(AuthSession, session_id, populate_existing=True)
        return s is not None and s.revoked_at is None and s.expires_at > datetime.now(timezone.utc)
    finally:
        db.commit()  # release the pooled connection between checks


def _run_status(db: Session, run_id: uuid.UUID) -> str | None:
    try:
        status = db.execute(select(WorkflowRun.status).where(WorkflowRun.id == run_id)).scalar()
        db.commit()  # end the read transaction: never hold a pooled connection idle
        return status
    except Exception:  # noqa: BLE001 - status checks are advisory
        logger.debug("run status check failed", exc_info=True)
        db.rollback()
        return None


@router.websocket("/ws/runs/{run_id}")
async def ws_run_trace(
    websocket: WebSocket,
    run_id: uuid.UUID,
    db: Session = Depends(get_db),
    redis_client: aioredis.Redis = Depends(get_async_redis),
) -> None:
    # Authenticate and authorize BEFORE accepting: the browser sends the token
    # as a subprotocol ("bearer", "<jwt>") so it never appears in URLs/logs.
    protocols = [
        p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",") if p.strip()
    ]
    token = protocols[1] if len(protocols) >= 2 and protocols[0] == "bearer" else None
    if token is None:
        await websocket.close(code=4401)  # handshake rejected (HTTP 403)
        return
    try:
        user = auth_service.get_user_from_token(db, token)
        session_id = uuid.UUID(auth_service.decode(token)["sid"])
    except InvalidTokenError:
        await websocket.close(code=4401)
        return
    owner = db.execute(
        select(Workflow.owner_id)
        .join(WorkflowRun, WorkflowRun.workflow_id == Workflow.id)
        .where(WorkflowRun.id == run_id)
    ).scalar()
    if owner is None or owner != user.id:
        await websocket.close(code=4404)  # missing or not yours: indistinguishable
        return
    # Release the pooled connection for the (possibly long) stream: the session
    # would otherwise sit idle-in-transaction, and ~pool_size open sockets would
    # starve every REST request. Audit finding A-API-1.
    db.commit()

    is_admin = user.role == "admin"
    await websocket.accept(subprotocol="bearer")
    # Reconnect catch-up: the client passes how many events it already has.
    try:
        sent = max(0, int(websocket.query_params.get("after", "0")))
    except ValueError:
        sent = 0
    await websocket.send_json({"type": "connected", "run_id": str(run_id), "after": sent})

    key = run_events_key(str(run_id))
    # A stream can outlive its access token (15 min) but not its session: it is
    # re-checked every SESSION_RECHECK_SECONDS, so sign-out/revocation also
    # closes open sockets (within that interval).
    next_session_check = time.monotonic() + SESSION_RECHECK_SECONDS
    idle_polls = 0
    terminal_seen = 0
    try:
        while True:
            if time.monotonic() >= next_session_check:
                next_session_check = time.monotonic() + SESSION_RECHECK_SECONDS
                if not _session_active(db, session_id):
                    await websocket.send_json({"type": "end", "run_id": str(run_id), "status": None,
                                               "reason": "session ended"})
                    await websocket.close(code=4401)
                    return
            try:
                length = await redis_client.llen(key)
            except Exception:  # noqa: BLE001 - tolerate transient Redis errors
                logger.debug("redis llen failed; retrying", exc_info=True)
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)
                continue

            if length > sent:
                idle_polls = terminal_seen = 0
                items = await redis_client.lrange(key, sent, length - 1)
                for raw in items:
                    sent += 1
                    try:
                        event = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(event, dict):
                        event["metadata_json"] = trace_fields.for_viewer(
                            event.get("metadata_json"), admin=is_admin)
                    await websocket.send_json(event)
                    if event.get("event_type") in _TERMINAL_EVENTS:
                        await websocket.close()
                        return
            else:
                idle_polls += 1
                if idle_polls >= _STATUS_CHECK_EVERY:
                    idle_polls = 0
                    status = _run_status(db, run_id)
                    # Two consecutive terminal observations with no new events:
                    # the worker commits the terminal state before emitting the
                    # terminal event, so one observation can race it.
                    terminal_seen = terminal_seen + 1 if status in _TERMINAL_STATUSES else 0
                    if terminal_seen >= 2:
                        await websocket.send_json(
                            {"type": "end", "run_id": str(run_id), "status": status,
                             "reason": "run finished; no further live events"}
                        )
                        await websocket.close()
                        return

            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
    except WebSocketDisconnect:
        return
    except Exception:  # noqa: BLE001 - never crash the server on a socket error
        logger.warning("websocket trace stream error", exc_info=True)
        try:
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass
