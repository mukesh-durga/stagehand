"""Shared pytest fixtures.

The ``client`` fixture wires the API to a single database connection wrapped in a
transaction that is rolled back after each test, so tests are isolated and leave
the database clean. Requires PostgreSQL to be running (see README).
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.postgres import engine, get_db
from app.db.redis import get_redis
from app.main import app


@pytest.fixture
def db_session() -> Iterator[Session]:
    connection = engine.connect()
    transaction = connection.begin()
    # create_savepoint lets service-level commits resolve to savepoints, keeping
    # the outer transaction open so it can be rolled back at teardown.
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    def override_get_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)


class FakeRedis:
    """Captures stream XADDs (and legacy list pushes) so tests can assert on jobs."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.streams: dict[str, list[dict[str, str]]] = {}
        self.fail_xadd = False

    def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def xadd(self, key: str, fields: dict[str, str], **_kw) -> str:
        if self.fail_xadd:
            raise ConnectionError("redis unavailable (simulated)")
        entries = self.streams.setdefault(key, [])
        entries.append(dict(fields))
        return f"{len(entries)}-0"

    def jobs(self, key: str = "stream:workflow_runs") -> list[dict]:
        import json

        return [json.loads(e["job"]) for e in self.streams.get(key, [])]


@pytest.fixture
def fake_redis() -> FakeRedis:
    fake = FakeRedis()
    app.dependency_overrides[get_redis] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_redis, None)
