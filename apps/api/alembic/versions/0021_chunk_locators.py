"""artifact_chunks.source and .locator (Phase 44, retrieval attribution)

* ``source``: where the chunk text came from: native, ocr, transcript or text.
* ``locator``: JSON position inside the artifact beyond the page number,
  e.g. ``{"start_ms": 1200, "end_ms": 5400}`` for a transcript chunk.

Additive only; existing rows get ``source = 'native'`` and no locator.

Revision ID: 0021_chunk_locators
Revises: 0020_artifacts
Create Date: 2026-12-03

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db.migration_guard import guard_downgrade
from sqlalchemy.dialects import postgresql

revision: str = "0021_chunk_locators"
down_revision: str | None = "0020_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("artifact_chunks", sa.Column("source", sa.String(20), nullable=False,
                                               server_default="native"))
    op.add_column("artifact_chunks", sa.Column("locator", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    guard_downgrade("0021_chunk_locators")
    op.drop_column("artifact_chunks", "locator")
    op.drop_column("artifact_chunks", "source")
