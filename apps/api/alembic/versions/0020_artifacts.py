"""artifacts, artifact_derived, artifact_chunks (Phase 39–44, multimodal)

* ``artifacts``: one row per uploaded or derived file (image, PDF, text,
  audio). The bytes live in the local content-addressed store
  (``ARTIFACT_STORE_DIR``); this row holds ownership, type, hash, size,
  extracted metadata and lifecycle state. Nothing binary is stored here.
* ``artifact_derived``: deterministic preprocessing results (native PDF text,
  OCR, transcripts) keyed by owner, content hash, processor, processor version
  and parameters, so retries, recovered workers and replays reuse them.
* ``artifact_chunks``: text chunks with their embedding vectors for semantic
  retrieval. Vectors are ``double precision[]`` because the Stagehand
  Postgres image has no pgvector; scoring happens in the worker.

Additive only: existing tables and rows are unaffected.

Revision ID: 0020_artifacts
Revises: 0019_webhooks
Create Date: 2026-12-02

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db.migration_guard import guard_downgrade
from sqlalchemy.dialects import postgresql

revision: str = "0020_artifacts"
down_revision: str | None = "0019_webhooks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "artifacts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        # image | document | audio | text
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("media_type", sa.String(100), nullable=False),
        # Display name only (sanitised); never used as a path.
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        # pending | ready | rejected | deleted
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("storage_key", sa.String(200), nullable=True),
        # upload | derived
        sa.Column("source", sa.String(16), nullable=False, server_default="upload"),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_artifacts_owner_created", "artifacts", ["owner_id", "created_at"])
    op.create_index("ix_artifacts_owner_sha", "artifacts", ["owner_id", "sha256"])
    op.create_index("ix_artifacts_expires", "artifacts", ["expires_at"],
                    postgresql_where=sa.text("deleted_at IS NULL"))

    op.create_table(
        "artifact_derived",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("processor", sa.String(64), nullable=False),
        sa.Column("processor_version", sa.String(64), nullable=False),
        sa.Column("params_hash", sa.String(64), nullable=False),
        sa.Column("result_json", postgresql.JSONB(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("owner_id", "sha256", "processor", "processor_version", "params_hash",
                            name="uq_artifact_derived_key"),
    )

    op.create_table(
        "artifact_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("embedding_model", sa.String(100), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", postgresql.ARRAY(sa.Float(precision=53)), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("artifact_id", "embedding_model", "chunk_index", name="uq_artifact_chunks_key"),
    )
    op.create_index("ix_artifact_chunks_owner_model", "artifact_chunks", ["owner_id", "embedding_model"])


def downgrade() -> None:
    guard_downgrade("0020_artifacts")
    op.drop_table("artifact_chunks")
    op.drop_table("artifact_derived")
    op.drop_index("ix_artifacts_expires", table_name="artifacts")
    op.drop_table("artifacts")
