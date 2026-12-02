"""Resource authorization: every protected resource resolves to an owner.

Ownership chain: user -> workflows.owner_id -> workflow_versions / workflow_runs
-> node_executions / tool_receipts / eval_results / usage_events / routing stats
(by workflow_id) / trace events (by run_id).

Foreign or missing resources both return 404, so object ids cannot be probed.
Legacy rows with ``owner_id IS NULL`` are visible to nobody.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.db.models.run import WorkflowRun
from app.db.models.user import User
from app.db.models.workflow import Workflow

CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]


def _not_found(kind: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{kind} not found")


def owned_workflow_ids(user: User) -> Select:
    return select(Workflow.id).where(Workflow.owner_id == user.id)


def require_workflow(db: Session, user: User, workflow_id: uuid.UUID) -> Workflow:
    wf = db.get(Workflow, workflow_id)
    if wf is None or wf.owner_id != user.id:
        raise _not_found("Workflow")
    return wf


def require_run(db: Session, user: User, run_id: uuid.UUID) -> WorkflowRun:
    row = db.execute(
        select(WorkflowRun, Workflow.owner_id)
        .join(Workflow, Workflow.id == WorkflowRun.workflow_id)
        .where(WorkflowRun.id == run_id)
    ).first()
    if row is None or row[1] != user.id:
        raise _not_found("Run")
    return row[0]
