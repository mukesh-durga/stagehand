"""run cancellation requests

Revision ID: 0014_run_cancellation
Revises: 0013_tool_receipts
Create Date: 2026-12-01

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.db.migration_guard import guard_downgrade

revision: str = "0014_run_cancellation"
down_revision: str | None = "0013_tool_receipts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Set by POST /runs/{id}/cancel; the owning worker observes it between steps.
    op.add_column(
        "workflow_runs",
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    guard_downgrade("0014_run_cancellation")
    op.drop_column("workflow_runs", "cancel_requested_at")
