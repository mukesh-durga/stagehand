"""Owner-scoped semantic retrieval over artifact text (Phase 44).

Indexing turns an artifact into text chunks with a locator (PDF page, OCR
page, transcript time range), embeds them with a text embedding model and
stores them in ``artifact_chunks``. Search embeds the query and scores the
owner's chunks by cosine similarity in the worker (no pgvector in this
Postgres; the scan is capped by ``RETRIEVAL_MAX_CHUNKS_SCANNED``).

Every read and write filters on ``owner_id``: a tenant can never retrieve
another tenant's chunks, even with a guessed artifact id.

Embeddings are text-only (nomic-embed-text): images are searchable through
their OCR text and audio through its transcript, not through pixels or sound.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from worker import artifacts
from worker.media import embed
from worker.models import Artifact, ArtifactChunk

CHUNK_CHARS = 900
CHUNK_OVERLAP = 150


def chunks_from_pages(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in embed.chunk_pages(pages, max_chars=CHUNK_CHARS, overlap=CHUNK_OVERLAP):
        method = next((p.get("method") for p in pages if p.get("page") == c["page"]), "native")
        out.append({"page": c["page"], "text": c["text"], "source": method or "native", "locator": None})
    return out


def chunks_from_segments(segments: list[dict[str, Any]], *, max_chars: int = CHUNK_CHARS) -> list[dict[str, Any]]:
    """Group consecutive transcript segments into chunks that keep their time range."""
    out: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for seg in segments:
        if cur and sum(len(x["text"]) + 1 for x in cur) + len(seg["text"]) > max_chars:
            out.append(_seg_chunk(cur))
            cur = cur[-1:]  # one segment of overlap keeps context across the boundary
        cur.append(seg)
    if cur:
        out.append(_seg_chunk(cur))
    return out


def _seg_chunk(segs: list[dict[str, Any]]) -> dict[str, Any]:
    return {"page": None, "text": " ".join(x["text"] for x in segs).strip(), "source": "transcript",
            "locator": {"start_ms": segs[0]["start_ms"], "end_ms": segs[-1]["end_ms"]}}


@dataclass
class IndexResult:
    artifact_id: str
    chunks: int
    reused: bool
    embed_ms: int


def indexed_count(ref: artifacts.ArtifactRef, model: str) -> int:
    with artifacts.session_factory() as db:
        return int(db.scalar(select(func.count()).select_from(ArtifactChunk).where(
            ArtifactChunk.owner_id == uuid.UUID(ref.owner_id), ArtifactChunk.artifact_id == uuid.UUID(ref.id),
            ArtifactChunk.embedding_model == model)) or 0)


def index(ref: artifacts.ArtifactRef, chunks: list[dict[str, Any]], model: str) -> IndexResult:
    """Embed and store ``chunks`` for ``ref`` unless already indexed with ``model``."""
    existing = indexed_count(ref, model)
    if existing:
        return IndexResult(ref.id, existing, True, 0)
    if not chunks:
        return IndexResult(ref.id, 0, False, 0)
    vectors, ms = embed.embed_texts([c["text"] for c in chunks], model=model, prefix=embed.DOC_PREFIX)
    rows = [{"id": uuid.uuid4(), "owner_id": uuid.UUID(ref.owner_id), "artifact_id": uuid.UUID(ref.id),
             "embedding_model": model, "chunk_index": i, "page": c["page"], "text": c["text"],
             "embedding": v, "source": c["source"], "locator": c["locator"]}
            for i, (c, v) in enumerate(zip(chunks, vectors, strict=True))]
    with artifacts.session_factory() as db:
        db.execute(insert(ArtifactChunk).values(rows).on_conflict_do_nothing(constraint="uq_artifact_chunks_key"))
    return IndexResult(ref.id, len(rows), False, ms)


def search(owner_id: str, query: str, *, model: str, artifact_ids: list[str] | None, top_k: int,
           min_score: float, max_scanned: int) -> dict[str, Any]:
    """Top-k chunks for ``query`` among the owner's chunks (optionally only ``artifact_ids``)."""
    (qvec,), ms = embed.embed_texts([query], model=model, prefix=embed.QUERY_PREFIX)
    stmt = select(ArtifactChunk.artifact_id, ArtifactChunk.chunk_index, ArtifactChunk.page, ArtifactChunk.text,
                  ArtifactChunk.source, ArtifactChunk.locator, ArtifactChunk.embedding).where(
        ArtifactChunk.owner_id == uuid.UUID(owner_id), ArtifactChunk.embedding_model == model,
        # Only chunks of artifacts that are still readable (audit M-8): a chunk
        # inserted while its artifact was being deleted, or of an expired one,
        # is never returned.
        ArtifactChunk.artifact_id.in_(select(Artifact.id).where(
            Artifact.owner_id == uuid.UUID(owner_id), Artifact.status == "ready",
            (Artifact.expires_at.is_(None)) | (Artifact.expires_at > func.now()))))
    if artifact_ids is not None:
        stmt = stmt.where(ArtifactChunk.artifact_id.in_([uuid.UUID(a) for a in artifact_ids]))
    stmt = stmt.order_by(ArtifactChunk.created_at.desc()).limit(max_scanned + 1)
    with artifacts.session_factory() as db:
        rows = db.execute(stmt).all()
    capped = len(rows) > max_scanned
    scored = sorted(((embed.cosine(qvec, list(r.embedding)), r) for r in rows[:max_scanned]),
                    key=lambda x: x[0], reverse=True)
    hits = [{"score": round(s, 4), "artifact_id": str(r.artifact_id), "chunk_index": r.chunk_index,
             "page": r.page, "source": r.source, "locator": r.locator, "text": r.text}
            for s, r in scored if s >= min_score][:top_k]
    return {"results": hits, "scanned": min(len(rows), max_scanned), "scan_capped": capped, "query_embed_ms": ms}
