"""users.role, auth_sessions, refresh_tokens (Phase 20)

Access tokens become short-lived and carry a session id (``sid``); every
request checks that session, so signing out or revoking a session takes effect
immediately instead of when a 24 h token expires.

- ``auth_sessions``: one row per sign-in (device). Revoking it ends every
  access and refresh token issued for it.
- ``refresh_tokens``: opaque refresh tokens, stored as SHA-256 hashes, one row
  per rotation. Presenting a token that was already rotated, after a short
  grace window, is treated as theft: the whole session is revoked.
- ``users.role``: ``user`` or ``admin``. There is no API to change it; an
  operator uses ``python -m app.cli set-role``.

Revision ID: 0018_auth_sessions
Revises: 0017_routing_decisions
Create Date: 2026-12-02

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db.migration_guard import guard_downgrade
from sqlalchemy.dialects import postgresql

revision: str = "0018_auth_sessions"
down_revision: str | None = "0017_routing_decisions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(16), nullable=False, server_default="user"))
    op.create_check_constraint("ck_users_role", "users", "role IN ('user', 'admin')")

    op.create_table(
        "auth_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoke_reason", sa.String(32), nullable=True),
        sa.Column("user_agent", sa.String(255), nullable=True),
        sa.Column("ip", sa.String(64), nullable=True),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])

    op.create_table(
        "refresh_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_hash"),
    )
    op.create_index("ix_refresh_tokens_session_id", "refresh_tokens", ["session_id"])


def downgrade() -> None:
    guard_downgrade("0018_auth_sessions")
    op.drop_table("refresh_tokens")
    op.drop_table("auth_sessions")
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.drop_column("users", "role")
