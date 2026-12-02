"""workflow ownership (multi-tenancy)

Revision ID: 0015_workflow_ownership
Revises: 0014_run_cancellation
Create Date: 2026-12-01

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.db.migration_guard import guard_downgrade

revision: str = "0015_workflow_ownership"
down_revision: str | None = "0014_run_cancellation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable: pre-existing workflows have no owner and become invisible to
    # every user until claimed with scripts/claim_orphans.py (no data deleted).
    op.add_column(
        "workflows",
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("ix_workflows_owner_id", "workflows", ["owner_id"])


def downgrade() -> None:
    guard_downgrade("0015_workflow_ownership")
    op.drop_index("ix_workflows_owner_id", table_name="workflows")
    op.drop_column("workflows", "owner_id")
