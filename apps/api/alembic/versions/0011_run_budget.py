"""run budget governance: resolved run config, budget snapshot, termination reason

Revision ID: 0011_run_budget
Revises: 0010_users
Create Date: 2026-12-01

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.db.migration_guard import guard_downgrade

revision: str = "0011_run_budget"
down_revision: str | None = "0010_users"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # All nullable: existing rows remain valid (no backfill required).
    op.add_column(
        "workflow_runs",
        sa.Column("run_config_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "workflow_runs",
        sa.Column("budget_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "workflow_runs",
        sa.Column("termination_reason", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    guard_downgrade("0011_run_budget")
    op.drop_column("workflow_runs", "termination_reason")
    op.drop_column("workflow_runs", "budget_json")
    op.drop_column("workflow_runs", "run_config_json")
