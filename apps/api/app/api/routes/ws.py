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
import uuid

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from sqlalchemy import select

from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow
from app.services import auth_service
from app.services.exceptions import InvalidTokenError
from app.db.postgres import get_db
from app.db.redis import get_async_redis, run_events_key

logger = logging.getLogger(__name__)

router = APIRouter()

_POLL_INTERVAL_SECONDS = 0.3
_TERMINAL_EVENTS = {"run_completed", "run_failed", "run_needs_reconciliation"}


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

    await websocket.accept(subprotocol="bearer")
    # Reconnect catch-up: the client passes how many events it already has.
    try:
        sent = max(0, int(websocket.query_params.get("after", "0")))
    except ValueError:
        sent = 0
    await websocket.send_json({"type": "connected", "run_id": str(run_id), "after": sent})

    key = run_events_key(str(run_id))
    try:
        while True:
            try:
                length = await redis_client.llen(key)
            except Exception:  # noqa: BLE001 - tolerate transient Redis errors
                logger.debug("redis llen failed; retrying", exc_info=True)
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)
                continue

            if length > sent:
                items = await redis_client.lrange(key, sent, length - 1)
                for raw in items:
                    sent += 1
                    try:
                        event = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    await websocket.send_json(event)
                    if event.get("event_type") in _TERMINAL_EVENTS:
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
