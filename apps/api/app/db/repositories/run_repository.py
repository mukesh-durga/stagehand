"""Database access for workflow runs."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.run import NodeExecution, WorkflowRun
from app.db.models.workflow import Workflow


class RunRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def add(self, run: WorkflowRun) -> None:
        self.db.add(run)

    def get(self, run_id: uuid.UUID) -> WorkflowRun | None:
        return self.db.get(WorkflowRun, run_id)

    def list_recent(
        self,
        workflow_id: uuid.UUID | None = None,
        limit: int = 50,
        owner_id: uuid.UUID | None = None,
        before: datetime | None = None,
    ) -> list[WorkflowRun]:
        stmt = select(WorkflowRun)
        if before is not None:  # keyset pagination on created_at (indexed)
            stmt = stmt.where(WorkflowRun.created_at < before)
        if owner_id is not None:
            stmt = stmt.join(Workflow, Workflow.id == WorkflowRun.workflow_id).where(
                Workflow.owner_id == owner_id
            )
        if workflow_id is not None:
            stmt = stmt.where(WorkflowRun.workflow_id == workflow_id)
        stmt = stmt.order_by(WorkflowRun.created_at.desc()).limit(limit)
        return list(self.db.scalars(stmt))

    def list_replays(self, run_id: uuid.UUID) -> list[WorkflowRun]:
        stmt = (
            select(WorkflowRun)
            .where(WorkflowRun.replay_of_run_id == run_id)
            .order_by(WorkflowRun.created_at.desc())
        )
        return list(self.db.scalars(stmt))

    def list_node_executions(self, run_id: uuid.UUID) -> list[NodeExecution]:
        stmt = (
            select(NodeExecution)
            .where(NodeExecution.run_id == run_id)
            .order_by(NodeExecution.started_at.asc().nulls_last(), NodeExecution.node_id)
        )
        return list(self.db.scalars(stmt))
