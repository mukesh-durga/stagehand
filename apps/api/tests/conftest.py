"""Shared pytest fixtures.

The ``client`` fixture wires the API to a single database connection wrapped in a
transaction that is rolled back after each test, so tests are isolated and leave
the database clean. Requires PostgreSQL to be running (see README).
"""

import functools
import os
from collections.abc import Iterator

# Request rate limits are exercised by dedicated tests (test_security.py); keep
# them off for the rest so suites don't depend on call counts.
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.security import create_access_token, hash_password  # noqa: E402
from app.db.models.user import AuthSession, User  # noqa: E402
from app.db.postgres import engine, get_db
from app.db.redis import get_redis  # noqa: E402
from app.main import app  # noqa: E402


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


@functools.lru_cache
def _password_hash() -> str:
    return hash_password("password-123")  # bcrypt is slow: hash once per session


def make_user(db: Session, email: str = "owner@example.com", role: str = "user") -> tuple[User, str]:
    """A user with an active session and an access token bound to it."""
    from datetime import datetime, timedelta, timezone

    user = User(name=email.split("@")[0], email=email, password_hash=_password_hash(), role=role)
    db.add(user)
    db.flush()
    session = AuthSession(user_id=user.id, expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    db.add(session)
    db.flush()
    return user, create_access_token(subject=str(user.id), email=user.email,
                                     session_id=str(session.id), role=role)


@pytest.fixture
def test_user(db_session: Session) -> tuple[User, str]:
    """The default signed-in user. Its id is stored on the session so test
    helpers that insert workflows directly can assign ownership."""
    user, token = make_user(db_session)
    db_session.info["test_user_id"] = user.id
    return user, token


@pytest.fixture
def anon_client(db_session: Session) -> Iterator[TestClient]:
    def override_get_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def client(anon_client: TestClient, test_user: tuple[User, str]) -> TestClient:
    """Authenticated as ``test_user`` by default."""
    anon_client.headers["Authorization"] = f"Bearer {test_user[1]}"
    return anon_client


class FakeRedis:
    """Captures stream XADDs (and legacy list pushes) so tests can assert on jobs."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.streams: dict[str, list[dict[str, str]]] = {}
        self.fail_xadd = False

    def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def lpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).insert(0, value)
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
