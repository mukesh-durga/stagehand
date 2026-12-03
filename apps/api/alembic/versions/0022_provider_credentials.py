"""provider_credentials: a user's own model-provider keys (Phase 45a, BYOK)

One row per stored credential. The key itself is sealed for the workers
(``app.core.sealedbox``): the API can write it but not read it. Only a hint
(the last four characters) is kept in clear for the user to recognise it.

Additive only.

Revision ID: 0022_provider_credentials
Revises: 0021_chunk_locators
Create Date: 2026-12-03

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db.migration_guard import guard_downgrade
from sqlalchemy.dialects import postgresql

revision: str = "0022_provider_credentials"
down_revision: str | None = "0021_chunk_locators"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "provider_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("label", sa.String(60), nullable=False),
        sa.Column("base_url", sa.String(300), nullable=True),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("key_id", sa.String(16), nullable=False),
        sa.Column("secret_hint", sa.String(12), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("default_models", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("models_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("auto_route", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("daily_spend_limit_usd", sa.Numeric(12, 4), nullable=True),
        sa.Column("last_test_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(16), nullable=True),
        sa.Column("last_test_detail", sa.String(300), nullable=True),
        sa.Column("last_test_latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("owner_id", "label", name="uq_provider_credentials_owner_label"),
    )
    op.create_index("ix_provider_credentials_owner", "provider_credentials", ["owner_id"])


def downgrade() -> None:
    guard_downgrade("0022_provider_credentials")
    op.drop_index("ix_provider_credentials_owner", table_name="provider_credentials")
    op.drop_table("provider_credentials")
