"""quota_usage and quota_reservations: durable daily quotas (Phase 45b)

* ``quota_usage``: per scope ("user:<id>", "global", "credential:<id>"), UTC
  day and metric, how much is used and how much is reserved by calls still in
  flight. A reservation is admitted only if used + reserved + amount fits the
  limit, in one conditional statement, so concurrent API processes and
  workers cannot jointly exceed it.
* ``quota_reservations``: one row per reservation, keyed by a caller-chosen
  id, so a retried or recovered request reserves once and settles once.

Additive only.

Revision ID: 0023_quotas
Revises: 0022_provider_credentials
Create Date: 2026-12-03

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db.migration_guard import guard_downgrade
from sqlalchemy.dialects import postgresql

revision: str = "0023_quotas"
down_revision: str | None = "0022_provider_credentials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "quota_usage",
        sa.Column("scope_key", sa.String(80), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("metric", sa.String(40), primary_key=True),
        sa.Column("used", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("reserved", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "quota_reservations",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("metric", sa.String(40), nullable=False),
        sa.Column("scopes", postgresql.JSONB(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("actual", sa.BigInteger(), nullable=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("state", sa.String(12), nullable=False, server_default="reserved"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_quota_reservations_open", "quota_reservations", ["state", "created_at"])
    op.create_index("ix_quota_reservations_run", "quota_reservations", ["run_id"])


def downgrade() -> None:
    guard_downgrade("0023_quotas")
    op.drop_index("ix_quota_reservations_run", table_name="quota_reservations")
    op.drop_index("ix_quota_reservations_open", table_name="quota_reservations")
    op.drop_table("quota_reservations")
    op.drop_table("quota_usage")
