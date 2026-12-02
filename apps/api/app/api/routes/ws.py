"""WebSocket live trace streaming.

WS /ws/runs/{run_id} replays and streams a run's trace events from the Redis list
``run:{run_id}:events``. Events already in the list are sent first (catch-up),
then new events as they arrive.

Delivery contract (Phase 22):

- Each event carries ``stream_offset``, its index in the list. A client that
  reconnects with ``?after=<last offset + 1>`` resumes without gaps.
- Delivery is at-least-once: clients de-duplicate by ``event_id``.
- If the list is recreated (it expired, or Redis restarted), the stored offset
  no longer points into the same list. The server notices, because the element
  before the offset is no longer the last one it sent. It then sends
  ``{"type": "stream_reset"}`` and restarts from 0. Events that existed only in
  the old list remain in the trace store (``GET /runs/{id}/trace``).
- ``run_needs_reconciliation`` pauses a run; it is not terminal. If the run is
  still paused, the server sends ``{"type": "paused"}`` and closes. The client
  reconnects after the run is resumed. On a replay, the server streams past
  that event when later events follow it.
- The socket closes after a terminal event, or with ``{"type": "end"}`` when
  the run is finished but its terminal event is not in the live list.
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
_TERMINAL_EVENTS = {"run_completed", "run_failed", "run_cancelled"}
_PAUSE_EVENT = "run_needs_reconciliation"
_PAUSED_STATUS = "needs_reconciliation"
_TERMINAL_STATUSES = {"completed", "failed", "cancelled", "dead_lettered"}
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


def _event_id(raw: str | bytes) -> str | None:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value.get("event_id") if isinstance(value, dict) else None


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
    finished_seen = 0
    # The raw element at index sent-1, used to detect a recreated list. On a
    # reconnect, the client names the last event it holds instead.
    last_raw: str | bytes | None = None
    expected_last_id = websocket.query_params.get("last_event_id") if sent > 0 else None

    async def pause_or_end(status: str | None, reason: str) -> None:
        kind = "paused" if status == _PAUSED_STATUS else "end"
        await websocket.send_json({"type": kind, "run_id": str(run_id), "status": status,
                                   "after": sent, "reason": reason})
        await websocket.close()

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
                items = (await redis_client.lrange(key, max(0, sent - 1), length - 1)
                         if length > sent else [])
            except Exception:  # noqa: BLE001 - tolerate transient Redis errors
                logger.debug("redis read failed; retrying", exc_info=True)
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)
                continue

            if sent > 0 and length > sent:
                anchor, items = items[0], items[1:]
                if last_raw is not None:
                    recreated = anchor != last_raw
                else:
                    recreated = expected_last_id is not None and _event_id(anchor) != expected_last_id
                if recreated:
                    length = sent - 1  # same length or longer, different contents
                last_raw = anchor
            if length < sent:
                # The list was recreated (expired, Redis restarted). Restart from
                # 0; the client de-duplicates and backfills from the trace store.
                await websocket.send_json({"type": "stream_reset", "run_id": str(run_id), "after": 0})
                sent, last_raw, idle_polls = 0, None, 0
                continue

            if items:
                idle_polls = finished_seen = 0
                for index, raw in enumerate(items):
                    offset = sent
                    sent += 1
                    last_raw = raw
                    try:
                        event = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    event["metadata_json"] = trace_fields.for_viewer(event.get("metadata_json"), admin=is_admin)
                    event["stream_offset"] = offset
                    await websocket.send_json(event)
                    event_type = event.get("event_type")
                    if event_type in _TERMINAL_EVENTS:
                        await websocket.close()
                        return
                    if event_type == _PAUSE_EVENT and index == len(items) - 1:
                        # Paused, unless the run was already resumed (a replay of
                        # an old pause, with the resumed events not yet listed).
                        status = _run_status(db, run_id)
                        if status == _PAUSED_STATUS:
                            await pause_or_end(status, "run paused for reconciliation")
                            return
            else:
                idle_polls += 1
                if idle_polls >= _STATUS_CHECK_EVERY:
                    idle_polls = 0
                    status = _run_status(db, run_id)
                    # Two consecutive observations with no new events: the
                    # worker commits the state before emitting the event, so
                    # one observation can race it.
                    finished = status in _TERMINAL_STATUSES or status == _PAUSED_STATUS
                    finished_seen = finished_seen + 1 if finished else 0
                    if finished_seen >= 2:
                        await pause_or_end(status, "run paused for reconciliation" if status == _PAUSED_STATUS
                                           else "run finished; no further live events")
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
