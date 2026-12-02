"""webhook_endpoints, webhook_deliveries (Phase 25)

Inbound webhooks let an external system start a workflow run. Requests are
authenticated by an HMAC signature; the secret is derived from
WEBHOOK_SIGNING_KEY and is not stored. Deliveries are unique per sender event
id, so a redelivered event does not start a second run.

Additive only: existing rows and endpoints are unaffected.

Revision ID: 0019_webhooks
Revises: 0018_auth_sessions
Create Date: 2026-12-02

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db.migration_guard import guard_downgrade
from sqlalchemy.dialects import postgresql

revision: str = "0019_webhooks"
down_revision: str | None = "0018_auth_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workflow_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False),
        sa.Column("secret_nonce", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("workflow_id", name="uq_webhook_endpoints_workflow"),
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("endpoint_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", sa.String(200), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workflow_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("endpoint_id", "event_id", name="uq_webhook_deliveries_event"),
    )


def downgrade() -> None:
    guard_downgrade("0019_webhooks")
    op.drop_table("webhook_deliveries")
    op.drop_table("webhook_endpoints")
