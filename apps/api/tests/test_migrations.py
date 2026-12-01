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
