"""Run-time authorization for tools restricted to some accounts.

A connection may list ``allowed_owners``. Before any call reaches the target,
the worker checks that the run's workflow belongs to one of them. This is the
authoritative check: the API's save-time check can be outdated (a workflow
saved before the configuration changed), the worker's cannot.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from sqlalchemy import text

from worker.tools.base import ToolExecutionError


class ToolNotPermittedError(ToolExecutionError):
    """The workflow's owner may not use this tool (permanent; never retried)."""


@lru_cache(maxsize=4096)
def _owner_of(workflow_id: str) -> str | None:
    from worker.db import SessionLocal

    with SessionLocal() as db:  # a workflow's owner never changes
        owner = db.execute(text("SELECT owner_id FROM workflows WHERE id = CAST(:w AS uuid)"),
                           {"w": workflow_id}).scalar()
    return str(owner) if owner else None


def authorize_tool(tool: Any, context: Any) -> None:
    allowed = getattr(tool, "allowed_owners", None)
    if allowed is None:
        return
    owner = _owner_of(str(context.workflow_id)) if getattr(context, "workflow_id", None) else None
    if owner is None or owner not in allowed:
        raise ToolNotPermittedError(f"{tool.name}: this connection is not available to the workflow's owner")
