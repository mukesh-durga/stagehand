"""Migrations apply, roll back and re-apply cleanly on an EMPTY scratch database.

Never runs against the development database: a throwaway database is created
on the same server, migrated, and dropped.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import get_settings

API_ROOT = Path(__file__).resolve().parents[1]


def _alembic(url: str, *args: str) -> str:
    env = {**os.environ, "DATABASE_URL": url}
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=API_ROOT, env=env,
        capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return proc.stdout + proc.stderr


@pytest.fixture
def scratch_db_url():
    base = make_url(get_settings().effective_database_url)
    name = f"stagehand_migtest_{uuid.uuid4().hex[:8]}"
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"cannot create scratch database: {exc}")
    try:
        yield base.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def test_upgrade_downgrade_upgrade(scratch_db_url: str) -> None:
    _alembic(scratch_db_url, "upgrade", "head")
    engine = create_engine(scratch_db_url)
    with engine.connect() as c:
        head = c.execute(text("SELECT version_num FROM alembic_version")).scalar()
        tables = set(c.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )).scalars())
    assert {"workflow_runs", "node_executions", "tool_receipts", "users"} <= tables
    _alembic(scratch_db_url, "downgrade", "base")
    with engine.connect() as c:
        left = set(c.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
        )).scalars())
    assert left == set()
    _alembic(scratch_db_url, "upgrade", "head")
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == head
    engine.dispose()


def test_single_migration_head() -> None:
    out = subprocess.run([sys.executable, "-m", "alembic", "heads"], cwd=API_ROOT,
                         capture_output=True, text=True, timeout=60).stdout
    assert out.count("(head)") == 1, out


def _alembic_raw(url: str, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE"}
    env.update({"DATABASE_URL": url, **(extra_env or {})})
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=API_ROOT, env=env,
                          capture_output=True, text=True, timeout=180)


def test_downgrade_refuses_to_delete_data_without_explicit_consent(scratch_db_url: str) -> None:
    """Phase 28: a downgrade that would drop non-empty tables or columns stops,
    in one transaction, so schema and data stay as they were."""
    _alembic(scratch_db_url, "upgrade", "head")
    engine = create_engine(scratch_db_url)
    with engine.begin() as c:
        c.execute(text("INSERT INTO users (id, name, email, password_hash, role) "
                       "VALUES (gen_random_uuid(), 'keep', 'keep@example.com', 'x', 'admin')"))
        head = c.execute(text("SELECT version_num FROM alembic_version")).scalar()

    refused = _alembic_raw(scratch_db_url, "downgrade", "0017_routing_decisions")
    assert refused.returncode != 0
    assert "would delete data in: users.role" in refused.stderr
    assert "STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE=1" in refused.stderr
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == head
        assert c.execute(text("SELECT role FROM users WHERE email = 'keep@example.com'")).scalar() == "admin"

    allowed = _alembic_raw(scratch_db_url, "downgrade", "0017_routing_decisions",
                           extra_env={"STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE": "1"})
    assert allowed.returncode == 0, allowed.stderr[-2000:]
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0017_routing_decisions"
        assert c.execute(text("SELECT count(*) FROM users")).scalar() == 1  # only the column went
    engine.dispose()


def test_every_dropping_downgrade_is_guarded() -> None:
    """Each migration whose downgrade drops a table or column calls the guard,
    and the guard's registry names that revision."""
    import re

    from app.db.migration_guard import DESTRUCTIVE_DOWNGRADES

    for path in sorted((API_ROOT / "alembic" / "versions").glob("0*.py")):
        source = path.read_text()
        rev = re.search(r'^revision: str = "([^"]+)"', source, re.M).group(1)
        downgrade = source.split("def downgrade()", 1)[1]
        if "drop_table" in downgrade or "drop_column" in downgrade:
            assert f'guard_downgrade("{rev}")' in downgrade, path.name
            assert rev in DESTRUCTIVE_DOWNGRADES, rev
