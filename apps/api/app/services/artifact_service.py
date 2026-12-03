"""Artifact ingestion, retrieval authorization and lifecycle (Phase 40).

Upload flow: stream to a part file (size cap, SHA-256) -> detect the type from
the bytes -> parse within limits (``media_probe``) -> check the owner's quota
-> move into the content-addressed store -> one ``artifacts`` row.

* **Tenancy.** Every query filters on ``owner_id``. A foreign or missing id is
  a 404, so ids cannot be probed. Blobs are stored per owner.
* **Run inputs.** ``validate_run_artifacts`` checks every id a run input names
  (``input.artifacts``) is a ready artifact of the workflow's owner, before
  the run is queued. The worker checks again when it loads one.
* **Retention.** ``expires_at`` = upload + ``ARTIFACT_RETENTION_DAYS``.
  ``purge_expired`` deletes expired artifacts that no queued or running run
  references. Completed runs keep the ids, not the bytes: replaying a run whose
  artifact has been purged or deleted fails with a clear error (docs/multimodal).
* **Logs** carry ids, types and sizes, never names or content.
"""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.artifact import Artifact, ArtifactChunk, ArtifactDerived
from app.services.artifact_store import LocalArtifactStore, StorageLimitError
from app.services.media_probe import Limits, MediaRejected, preview, probe

logger = logging.getLogger(__name__)

# Runs that can still read their artifacts. needs_reconciliation runs can be
# resumed to queued (audit Q-5), so their files are kept too.
ACTIVE_RUN_STATES = ("queued", "running", "needs_reconciliation")
_SAFE = re.compile(r"[^A-Za-z0-9._ ()-]+")


class ArtifactRejectedError(Exception):
    """The upload is invalid (HTTP 400/413/415)."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class ArtifactNotFoundError(Exception):
    pass


class ArtifactInUseError(Exception):
    """A queued or running run references the artifact."""


class ArtifactReferenceError(ValueError):
    """A run input names an artifact that cannot be used."""


def store() -> LocalArtifactStore:
    return LocalArtifactStore(get_settings().artifact_root)


def limits() -> Limits:
    s = get_settings()
    return Limits(max_image_pixels=s.max_image_pixels, max_image_side=s.max_image_side,
                  max_pdf_pages=s.max_pdf_pages, max_audio_seconds=s.max_audio_seconds,
                  max_text_bytes=s.max_text_upload_bytes, probe_timeout_s=s.media_probe_timeout_s)


def safe_filename(name: str | None) -> str:
    """Display name only: basename, normalised, restricted characters, bounded."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = unicodedata.normalize("NFKC", base)
    base = "".join(ch for ch in base if unicodedata.category(ch)[0] != "C")
    base = _SAFE.sub("_", base).strip(" ._") or "upload"
    if len(base) > 120:
        stem, dot, ext = base.rpartition(".")
        base = (stem[: 110] + "." + ext[:9]) if dot and len(ext) <= 9 else base[:120]
    return base


def _owned(db: Session, owner_id: uuid.UUID, artifact_id: uuid.UUID) -> Artifact:
    art = db.get(Artifact, artifact_id)
    if art is None or art.owner_id != owner_id or art.status == "deleted":
        raise ArtifactNotFoundError(str(artifact_id))
    return art


# --- upload ---------------------------------------------------------------

STORAGE_LOCK_KEY = 0x5354_4F52  # "STOR": serialises the final storage-cap check and insert

def ingest(db: Session, owner_id: uuid.UUID, stream: BinaryIO, filename: str | None) -> Artifact:
    s = get_settings()
    st = store()
    live = db.execute(
        select(func.count(), func.coalesce(func.sum(Artifact.size_bytes), 0))
        .where(Artifact.owner_id == owner_id, Artifact.status == "ready", Artifact.source == "upload")
    ).one()
    if live[0] >= s.max_artifacts_per_user:
        raise ArtifactRejectedError(f"artifact limit reached ({s.max_artifacts_per_user}); delete some first", 409)

    try:
        upload = st.receive(stream, max_bytes=s.max_upload_bytes)
    except StorageLimitError as exc:
        raise ArtifactRejectedError(str(exc), 413) from None
    if upload.size_bytes == 0:
        st.discard(upload)
        raise ArtifactRejectedError("empty file")
    if int(live[1]) + upload.size_bytes > s.max_artifact_bytes_per_user:
        st.discard(upload)
        raise ArtifactRejectedError("storage quota exceeded; delete some artifacts first", 413)

    name = safe_filename(filename)
    try:
        found = probe(upload.temp_path, upload.head, name, limits())
    except MediaRejected as exc:
        st.discard(upload)
        logger.info("artifact rejected owner=%s size=%d reason=%s", owner_id, upload.size_bytes, exc)
        raise ArtifactRejectedError(str(exc), 415 if "unsupported" in str(exc) else 400) from None

    try:  # daily upload volume and the platform-wide storage cap (Phase 45b)
        from app.services import quota_service

        # Audit Q-6: the checks above ran without a lock, so concurrent uploads
        # could all pass them. Re-check under one transaction-scoped advisory
        # lock, held until this upload's row is committed (a few ms; the slow
        # receive and probe steps stay outside it).
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": STORAGE_LOCK_KEY})
        count, used = db.execute(
            select(func.count(), func.coalesce(func.sum(Artifact.size_bytes), 0))
            .where(Artifact.owner_id == owner_id, Artifact.status == "ready", Artifact.source == "upload")
        ).one()
        if count >= s.max_artifacts_per_user:
            raise ArtifactRejectedError(f"artifact limit reached ({s.max_artifacts_per_user}); delete some first",
                                        409)
        if int(used) + upload.size_bytes > s.max_artifact_bytes_per_user:
            raise ArtifactRejectedError("storage quota exceeded; delete some artifacts first", 413)
        quota_service.check_global_storage(db, upload.size_bytes)
        quota_service.charge_upload(db, owner_id, upload.size_bytes)
    except BaseException:
        st.discard(upload)
        raise
    key = st.commit(upload, owner_id)
    art = Artifact(
        id=uuid.uuid4(), owner_id=owner_id, kind=found.kind, media_type=found.media_type,
        filename=name, size_bytes=upload.size_bytes, sha256=upload.sha256, status="ready",
        metadata_json=found.metadata, storage_key=key, source="upload",
        expires_at=datetime.now(timezone.utc) + timedelta(days=s.artifact_retention_days),
    )
    db.add(art)
    db.commit()
    db.refresh(art)
    logger.info("artifact stored id=%s kind=%s type=%s size=%d", art.id, art.kind, art.media_type, art.size_bytes)
    return art


# --- read -----------------------------------------------------------------

def list_artifacts(db: Session, owner_id: uuid.UUID, *, kind: str | None = None,
                   limit: int = 100, offset: int = 0) -> list[Artifact]:
    q = (select(Artifact).where(Artifact.owner_id == owner_id, Artifact.status == "ready")
         .order_by(Artifact.created_at.desc()).limit(limit).offset(offset))
    if kind:
        q = q.where(Artifact.kind == kind)
    return list(db.scalars(q))


def get_artifact(db: Session, owner_id: uuid.UUID, artifact_id: uuid.UUID) -> Artifact:
    return _owned(db, owner_id, artifact_id)


def content_path(db: Session, owner_id: uuid.UUID, artifact_id: uuid.UUID) -> tuple[Artifact, Path]:
    art = _owned(db, owner_id, artifact_id)
    if art.status != "ready" or not art.storage_key:
        raise ArtifactNotFoundError(str(artifact_id))
    path = store().resolve(art.storage_key)
    if not path.is_file():
        raise ArtifactNotFoundError(str(artifact_id))
    return art, path


def preview_path(db: Session, owner_id: uuid.UUID, artifact_id: uuid.UUID) -> Path:
    """A small PNG of an image or of a PDF's first page, made once and cached."""
    art, src = content_path(db, owner_id, artifact_id)
    if art.kind not in ("image", "document"):
        raise ArtifactNotFoundError(str(artifact_id))
    out = store().preview_path(art.owner_id, art.sha256)
    if not out.is_file():
        result = preview(src, out, art.kind, 640, get_settings().media_probe_timeout_s)
        if "error" in result or not out.is_file():
            raise ArtifactNotFoundError(str(artifact_id))
    return out


def derived_summary(db: Session, art: Artifact) -> dict[str, Any]:
    """What has been computed from this artifact (cache entries and chunks)."""
    derived = db.execute(
        select(ArtifactDerived.processor, ArtifactDerived.processor_version, ArtifactDerived.duration_ms,
               ArtifactDerived.created_at)
        .where(ArtifactDerived.owner_id == art.owner_id, ArtifactDerived.sha256 == art.sha256)
        .order_by(ArtifactDerived.created_at)
    ).all()
    chunks = db.execute(
        select(ArtifactChunk.embedding_model, func.count())
        .where(ArtifactChunk.artifact_id == art.id).group_by(ArtifactChunk.embedding_model)
    ).all()
    return {
        "processed": [{"processor": p, "version": v, "duration_ms": d, "at": t.isoformat()}
                      for p, v, d, t in derived],
        "indexed": [{"embedding_model": m, "chunks": n} for m, n in chunks],
    }


# --- delete and retention -------------------------------------------------

def _referenced_by_active_runs(db: Session, artifact_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not artifact_ids:
        return set()
    rows = db.execute(text(
        "SELECT DISTINCT value FROM workflow_runs r, "
        "jsonb_each_text(CASE WHEN jsonb_typeof(r.input_json->'artifacts') = 'object' "
        "THEN r.input_json->'artifacts' ELSE '{}'::jsonb END) "
        "WHERE r.status = ANY(:states)"), {"states": list(ACTIVE_RUN_STATES)}).scalars()
    wanted = {str(a) for a in artifact_ids}
    return {uuid.UUID(v) for v in rows if v in wanted}


def _remove(db: Session, art: Artifact) -> None:
    art.status = "deleted"
    art.deleted_at = datetime.now(timezone.utc)
    db.query(ArtifactChunk).filter(ArtifactChunk.artifact_id == art.id).delete()
    key = art.storage_key
    db.flush()
    if key:
        still = db.scalar(select(func.count()).where(
            Artifact.owner_id == art.owner_id, Artifact.sha256 == art.sha256,
            Artifact.status == "ready", Artifact.id != art.id))
        if not still:
            store().delete(key)
            db.query(ArtifactDerived).filter(ArtifactDerived.owner_id == art.owner_id,
                                             ArtifactDerived.sha256 == art.sha256).delete()


def delete_artifact(db: Session, owner_id: uuid.UUID, artifact_id: uuid.UUID) -> None:
    art = _owned(db, owner_id, artifact_id)
    if _referenced_by_active_runs(db, [art.id]):
        raise ArtifactInUseError(str(artifact_id))
    _remove(db, art)
    db.commit()
    logger.info("artifact deleted id=%s", art.id)


def purge_expired(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Delete expired artifacts that no active run references; clean stale uploads."""
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    # SKIP LOCKED: several API processes (and the periodic loop) never purge the same rows.
    expired = list(db.scalars(select(Artifact).where(
        Artifact.status == "ready", Artifact.expires_at.is_not(None), Artifact.expires_at < now)
        .order_by(Artifact.expires_at).limit(500).with_for_update(skip_locked=True)))
    busy = _referenced_by_active_runs(db, [a.id for a in expired])
    purged = 0
    for art in expired:
        if art.id in busy:
            continue
        _remove(db, art)
        purged += 1
    stale_rows = db.query(Artifact).filter(
        Artifact.status == "pending",
        Artifact.created_at < now - timedelta(minutes=s.incomplete_upload_ttl_minutes),
    ).update({Artifact.status: "rejected"}, synchronize_session=False)
    db.commit()
    parts = store().cleanup_incomplete(s.incomplete_upload_ttl_minutes * 60)
    return {"purged": purged, "kept_in_use": len(busy), "stale_rows": stale_rows, "stale_parts": parts}


# --- run inputs -----------------------------------------------------------

def run_artifact_ids(run_input: dict[str, Any] | None) -> dict[str, str]:
    """The ``artifacts`` map of a run input: {name: artifact id}."""
    arts = (run_input or {}).get("artifacts")
    if arts is None:
        return {}
    if not isinstance(arts, dict):
        raise ArtifactReferenceError("input.artifacts must be an object of {name: artifact id}")
    return {str(k): str(v) for k, v in arts.items()}


def validate_run_artifacts(db: Session, owner_id: uuid.UUID | None, run_input: dict[str, Any] | None) -> None:
    refs = run_artifact_ids(run_input)
    if not refs:
        return
    s = get_settings()
    if len(refs) > s.max_artifacts_per_run:
        raise ArtifactReferenceError(f"a run may reference at most {s.max_artifacts_per_run} artifacts")
    now = datetime.now(timezone.utc)
    for name, raw in refs.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name):
            raise ArtifactReferenceError(f"artifact name {name!r} must be an identifier")
        try:
            art_id = uuid.UUID(raw)
        except ValueError:
            raise ArtifactReferenceError(f"input.artifacts.{name} is not an artifact id") from None
        art = db.get(Artifact, art_id)
        if art is None or owner_id is None or art.owner_id != owner_id or art.status == "deleted":
            raise ArtifactReferenceError(f"input.artifacts.{name}: artifact not found")
        if art.status != "ready" or (art.expires_at is not None and art.expires_at < now):
            raise ArtifactReferenceError(f"input.artifacts.{name}: artifact has expired or is not ready")
        if not store().exists(art.storage_key or ""):
            raise ArtifactReferenceError(f"input.artifacts.{name}: artifact content is no longer stored")


# What each multimodal step can read (Phase 46). Checked when a run is created,
# so an audio file sent to a vision step fails at once with a clear message
# instead of halfway through the run. The worker checks again at execution.
STEP_ACCEPTS: dict[str, set[str]] = {
    "vision": {"image", "pdf"},
    "document": {"pdf", "image", "text"},
    "transcribe": {"audio"},
    "retrieve": {"pdf", "image", "text", "audio"},
}
_SUGGEST = {"audio": "a transcribe step", "image": "a vision or document step", "pdf": "a document or vision step",
            "text": "a document or agent step"}


def _kind(art: Artifact) -> str:
    return "pdf" if art.kind == "document" and art.media_type == "application/pdf" else art.kind


def check_artifact_modalities(db: Session, owner_id: uuid.UUID | None, run_input: dict[str, Any] | None,
                              graph: dict[str, Any] | None) -> None:
    """Every multimodal step can read the artifacts it will receive."""
    refs = run_artifact_ids(run_input)
    kinds: dict[str, str] = {}
    for name, raw in refs.items():
        art = db.get(Artifact, uuid.UUID(raw))
        if art is not None and art.owner_id == owner_id:
            kinds[name] = _kind(art)
    for node in (graph or {}).get("nodes") or []:
        accepts = STEP_ACCEPTS.get(node.get("type"))
        if accepts is None:
            continue
        cfg = node.get("config") or {}
        named = cfg.get("artifacts")
        names = [named] if isinstance(named, str) else list(named or [])
        names = [n for n in names if isinstance(n, str) and not _looks_like_id(n)]
        if not names:
            if node.get("type") == "retrieve" and cfg.get("scope") == "library":
                continue
            names = list(kinds)  # the step reads every artifact of the run
            if not names and node.get("type") != "retrieve":
                raise ArtifactReferenceError(f"step '{node['id']}' ({node['type']}) needs an input artifact")
        for n in names:
            if n not in kinds:
                raise ArtifactReferenceError(f"step '{node['id']}' reads input.artifacts.{n}, which this run "
                                             "does not provide")
            if kinds[n] not in accepts:
                hint = _SUGGEST.get(kinds[n], "another step")
                raise ArtifactReferenceError(
                    f"step '{node['id']}' ({node['type']}) cannot read input.artifacts.{n} ({kinds[n]}); "
                    f"use {hint}, or name the artifacts this step should read")


def _looks_like_id(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def to_dict(art: Artifact) -> dict[str, Any]:
    return {
        "id": str(art.id), "kind": art.kind, "media_type": art.media_type, "filename": art.filename,
        "size_bytes": art.size_bytes, "sha256": art.sha256, "status": art.status,
        "metadata": art.metadata_json or {}, "source": art.source,
        "parent_id": str(art.parent_id) if art.parent_id else None,
        "created_at": art.created_at.isoformat() if art.created_at else None,
        "expires_at": art.expires_at.isoformat() if art.expires_at else None,
    }
