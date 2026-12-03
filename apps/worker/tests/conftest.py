"""Shared worker test fixtures.

Uses the same transactional-rollback pattern as the API: each test runs inside a
transaction that is rolled back at teardown, so the shared database stays clean.
Requires PostgreSQL to be running with the API migrations applied.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from worker.db import engine
from worker.models import Workflow, WorkflowRun, WorkflowVersion


@pytest.fixture(autouse=True)
def _quotas_off_by_default(monkeypatch):
    """Daily quotas write committed rows through their own sessions; tests that
    exercise them turn them on and route writes through the test transaction."""
    from worker.config import get_settings

    monkeypatch.setattr(get_settings(), "quota_enabled", False)


@pytest.fixture
def db_session() -> Iterator[Session]:
    connection = engine.connect()
    transaction = connection.begin()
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


def simple_graph() -> dict[str, Any]:
    """Input -> Output."""
    return {
        "nodes": [
            {"id": "in1", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {"id": "out1", "type": "output", "position": {"x": 200, "y": 0}, "config": {}},
        ],
        "edges": [{"id": "e1", "source": "in1", "target": "out1"}],
    }


def agent_graph() -> dict[str, Any]:
    """Input -> Agent -> Output."""
    return {
        "nodes": [
            {"id": "in1", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {"id": "ag1", "type": "agent", "position": {"x": 150, "y": 0}, "config": {}},
            {"id": "out1", "type": "output", "position": {"x": 300, "y": 0}, "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in1", "target": "ag1"},
            {"id": "e2", "source": "ag1", "target": "out1"},
        ],
    }


def tool_graph(tool_name: str = "calculator") -> dict[str, Any]:
    """Input -> Tool -> Output."""
    return {
        "nodes": [
            {"id": "in1", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {
                "id": "t1",
                "type": "tool",
                "position": {"x": 150, "y": 0},
                "config": {"toolName": tool_name, "expression": "3 + 4"},
            },
            {"id": "out1", "type": "output", "position": {"x": 300, "y": 0}, "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in1", "target": "t1"},
            {"id": "e2", "source": "t1", "target": "out1"},
        ],
    }


def agent_tool_graph() -> dict[str, Any]:
    """Input -> Agent -> Tool -> Output."""
    return {
        "nodes": [
            {"id": "in1", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {"id": "ag1", "type": "agent", "position": {"x": 120, "y": 0}, "config": {}},
            {
                "id": "t1",
                "type": "tool",
                "position": {"x": 240, "y": 0},
                "config": {"toolName": "calculator", "expression": "2 * 5"},
            },
            {"id": "out1", "type": "output", "position": {"x": 360, "y": 0}, "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in1", "target": "ag1"},
            {"id": "e2", "source": "ag1", "target": "t1"},
            {"id": "e3", "source": "t1", "target": "out1"},
        ],
    }


@pytest.fixture
def make_run(db_session: Session):
    """Factory creating a workflow + version + queued run in the test DB."""

    def _make(graph: dict[str, Any], input_json: dict[str, Any] | None = None) -> WorkflowRun:
        workflow = Workflow(name="test-wf")
        db_session.add(workflow)
        db_session.flush()

        version = WorkflowVersion(
            workflow_id=workflow.id, version_number=1, graph_json=graph
        )
        db_session.add(version)
        db_session.flush()

        workflow.current_version_id = version.id

        run = WorkflowRun(
            workflow_id=workflow.id,
            workflow_version_id=version.id,
            status="queued",
            input_json=input_json or {},
        )
        db_session.add(run)
        db_session.flush()
        return run

    return _make


# Durable-execution integration fixtures (real Redis + committed rows).
from .durable_support import calls, created, r, settings, stream  # noqa: E402,F401
from .integration_support import connected, mock_systems  # noqa: E402,F401


# --- trace metadata classification (Phase 20) -------------------------------------------
# Every metadata key the engine emits during the test session must be classified
# in infra/trace_fields.json; the API serves tenants only the allowlisted keys,
# so an unclassified key would silently disappear from (or leak into) the UI.

_TRACE_FIELDS = Path(__file__).resolve().parents[3] / "infra" / "trace_fields.json"
_EMITTED_KEYS: dict[str, set[str]] = {}


def pytest_sessionstart(session: pytest.Session) -> None:
    from worker.engine import trace_emitter

    original = trace_emitter.TraceEmitter._emit_locked

    def recording(self, event_type, status, **kw):  # type: ignore[no-untyped-def]
        event = original(self, event_type, status, **kw)
        for key in event.metadata_json or {}:
            _EMITTED_KEYS.setdefault(key, set()).add(event_type)
        return event

    trace_emitter.TraceEmitter._emit_locked = recording  # type: ignore[method-assign]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _EMITTED_KEYS:
        return
    spec = json.loads(_TRACE_FIELDS.read_text())
    known = set(spec["owner_visible"]) | set(spec["opaque_id"]) | set(spec["internal"])
    unknown = {k: sorted(v) for k, v in _EMITTED_KEYS.items() if k not in known}
    if unknown:
        session.config.get_terminal_writer().line(
            f"\nUnclassified trace metadata keys (add them to infra/trace_fields.json "
            f"and apps/api/app/core/trace_fields.py): {unknown}", red=True)
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
