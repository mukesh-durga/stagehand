"""Phase 27: a burst of concurrent requests must not deadlock the API.

Sync dependencies and routes run on AnyIO's thread pool (40 threads by default)
and share a database pool (10 + 20). Found by the concurrent authorization E2E
test: when more requests than pool connections arrive at once, every thread
blocks waiting for a connection, while the requests holding connections need a
thread to finish and release them. Nothing progresses until the pool timeout
(30 s), and every waiting request fails with a 500.

The fix (``ConcurrencyLimitMiddleware``) admits at most as many requests as
the pool has connections; the rest wait in the event loop, where waiting holds
no thread, and get a 503 + Retry-After if the wait gets too long.

This test scales the problem down (pool 2, 4 threads, 1 s pool timeout) and
uses the real database and a real pool, not the per-test connection.
"""

from __future__ import annotations

import asyncio
import time
import uuid

import anyio.to_thread
import httpx
import pytest
from sqlalchemy import create_engine, delete

from app.config import get_settings
from app.core import hardening
from app.db import postgres
from app.db.models.user import AuthSession, User
from app.main import create_app

from .conftest import make_user


@pytest.fixture
def small_pool(monkeypatch):
    engine = create_engine(get_settings().effective_database_url, pool_size=2, max_overflow=0, pool_timeout=1)
    monkeypatch.setattr(postgres.SessionLocal, "kw", {**postgres.SessionLocal.kw, "bind": engine})
    yield engine
    engine.dispose()


@pytest.fixture
def committed_user(small_pool):
    with postgres.SessionLocal() as db:
        user, token = make_user(db, f"burst-{uuid.uuid4().hex[:8]}@example.com")
        db.commit()
        user_id = user.id
    yield token
    with postgres.SessionLocal() as db:
        db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
        db.execute(delete(User).where(User.id == user_id))
        db.commit()


async def _burst(app, token: str, n: int) -> tuple[list[int], float]:
    anyio.to_thread.current_default_thread_limiter().total_tokens = 4
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test",
                                 headers={"Authorization": f"Bearer {token}"}) as client:
        start = time.perf_counter()
        responses = await asyncio.gather(*(client.get("/workflows") for _ in range(n)))
        return [r.status_code for r in responses], time.perf_counter() - start


def test_a_burst_larger_than_the_pool_completes_without_errors(committed_user, monkeypatch) -> None:
    monkeypatch.setattr(hardening, "pool_capacity", lambda: 2)
    statuses, elapsed = asyncio.run(_burst(create_app(), committed_user, 60))
    assert statuses.count(200) == 60, sorted(set(statuses))
    assert elapsed < 10


def test_requests_that_wait_too_long_get_503_not_500(committed_user, monkeypatch) -> None:
    """Back-pressure is explicit: a request that cannot be admitted in time is
    refused with Retry-After instead of tying up a thread."""
    monkeypatch.setattr(hardening, "pool_capacity", lambda: 1)
    monkeypatch.setattr(hardening, "QUEUE_TIMEOUT_SECONDS", 0.01)
    statuses, _ = asyncio.run(_burst(create_app(), committed_user, 30))
    assert set(statuses) <= {200, 503} and 503 in statuses and 200 in statuses
