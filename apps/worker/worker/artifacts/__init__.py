"""Artifacts in the worker (Phases 39–46): authorised reads of the shared
store and a deterministic cache of preprocessing results.

The API writes artifacts (``app.services.artifact_store``); the worker reads
them by id. Every load re-checks, against the database, that the artifact
belongs to the run's workflow owner and is still stored: an id in a run input
or a checkpoint is a reference, never a capability.
"""

from __future__ import annotations

import hashlib
import threading
import json
import re
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from worker.config import get_settings
from worker.models import Artifact, ArtifactDerived

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

# Replaced in tests; returns a context manager yielding a committed-on-exit session.
SessionFactory = Callable[[], AbstractContextManager[Session]]


def _default_sessions() -> AbstractContextManager[Session]:
    from worker.db import session_scope

    return session_scope()


session_factory: SessionFactory = _default_sessions


class ArtifactAccessError(Exception):
    """The artifact is missing, not the run owner's, deleted, or no longer stored.
    Permanent for the step: retrying cannot make it appear."""


@dataclass(frozen=True)
class ArtifactRef:
    id: str
    owner_id: str
    kind: str
    media_type: str
    sha256: str
    size_bytes: int
    filename: str
    metadata: dict[str, Any] = field(default_factory=dict)
    path: Path = Path()

    def summary(self) -> dict[str, Any]:
        """What may appear in traces and checkpoints: no path, no bytes."""
        return {"artifact_id": self.id, "kind": self.kind, "media_type": self.media_type,
                "sha256": self.sha256[:12], "size_bytes": self.size_bytes, "filename": self.filename,
                "metadata": {k: v for k, v in self.metadata.items()
                             if k in ("width", "height", "page_count", "has_text_layer", "duration_s",
                                      "sample_rate", "channels", "chars", "pages_without_text")}}

    def read_bytes(self) -> bytes:
        return self.path.read_bytes()


def resolve_key(key: str) -> Path:
    """Same layout and checks as the API's store: ``<owner>/<sha[:2]>/<sha>``."""
    parts = (key or "").split("/")
    if len(parts) != 3 or not _HEX64.match(parts[2]) or parts[1] != parts[2][:2]:
        raise ArtifactAccessError("invalid storage key")
    uuid.UUID(parts[0])
    return get_settings().artifact_root / parts[0] / parts[1] / parts[2]


def load(artifact_id: Any, owner_id: str | None) -> ArtifactRef:
    """Load an artifact the run is allowed to read."""
    try:
        art_uuid = uuid.UUID(str(artifact_id))
    except (ValueError, TypeError):
        raise ArtifactAccessError(f"{artifact_id!r} is not an artifact id") from None
    if not owner_id:
        raise ArtifactAccessError("this run has no owner, so it cannot read artifacts")
    with session_factory() as db:
        art = db.get(Artifact, art_uuid)
        if art is None or str(art.owner_id) != str(owner_id) or art.status != "ready":
            raise ArtifactAccessError(f"artifact {art_uuid} not found")
        # Retention is enforced here as well as by the API's purge (audit Q-4):
        # an expired file is not read even if the purge has not removed it yet.
        exp = art.expires_at
        if exp is not None and (exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)) < datetime.now(timezone.utc):
            raise ArtifactAccessError(
                f"artifact '{art.filename}' expired on {exp:%Y-%m-%d %H:%M} UTC under the retention policy; "
                "upload it again")
        ref = ArtifactRef(
            id=str(art.id), owner_id=str(art.owner_id), kind=art.kind, media_type=art.media_type,
            sha256=art.sha256, size_bytes=int(art.size_bytes), filename=art.filename,
            metadata=dict(art.metadata_json or {}), path=resolve_key(art.storage_key or ""),
        )
    if not ref.path.is_file():
        raise ArtifactAccessError(f"artifact {art_uuid} content is no longer stored")
    return ref


def resolve_refs(value: Any, context: Any) -> list[str]:
    """Artifact ids named by a node config value after templating: an id, a
    list of ids, an ``{"artifact_id": ...}`` object, or a name in
    ``input.artifacts``."""
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for v in value:
            out.extend(resolve_refs(v, context))
        return out
    if isinstance(value, dict):
        if "artifact_id" in value:
            return [str(value["artifact_id"])]
        return [str(v) for v in value.values()]
    text = str(value).strip()
    named = ((getattr(context, "input", None) or {}).get("artifacts") or {})
    if isinstance(named, dict) and text in named:
        return [str(named[text])]
    return [text]


# --- deterministic preprocessing cache ----------------------------------------

def params_hash(params: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class Cached:
    result: dict[str, Any]
    hit: bool
    duration_ms: int


def cached(ref: ArtifactRef, processor: str, version: str, params: dict[str, Any],
           compute: Callable[[], dict[str, Any]]) -> Cached:
    """Return the stored result for (owner, content, processor, version, params),
    or compute and store it. Content-addressed, so a retry, a recovered worker
    or a replay reuses it; a new processor version recomputes."""
    key = params_hash(params)
    owner = uuid.UUID(ref.owner_id)
    # Parallel branches reading the same artifact in this process wait for one
    # computation instead of repeating it (OCR, transcription). Across workers,
    # the unique key keeps one result; a duplicate computation is discarded.
    with _key_lock((ref.owner_id, ref.sha256, processor, version, key)):
        return _cached_locked(ref, owner, processor, version, key, compute)


_locks_guard = threading.Lock()
_locks: dict[tuple[str, ...], threading.Lock] = {}


def _key_lock(key: tuple[str, ...]) -> threading.Lock:
    with _locks_guard:
        if len(_locks) > 4096:  # bounded: drop idle locks
            for k in [k for k, v in _locks.items() if not v.locked()][:2048]:
                _locks.pop(k, None)
        return _locks.setdefault(key, threading.Lock())


def _cached_locked(ref: ArtifactRef, owner: uuid.UUID, processor: str, version: str, key: str,
                   compute: Callable[[], dict[str, Any]]) -> Cached:
    with session_factory() as db:
        row = db.scalar(select(ArtifactDerived).where(
            ArtifactDerived.owner_id == owner, ArtifactDerived.sha256 == ref.sha256,
            ArtifactDerived.processor == processor, ArtifactDerived.processor_version == version,
            ArtifactDerived.params_hash == key))
        if row is not None:
            return Cached(dict(row.result_json), True, int(row.duration_ms))
    start = time.monotonic()
    result = compute()
    duration_ms = int((time.monotonic() - start) * 1000)
    with session_factory() as db:
        db.execute(insert(ArtifactDerived).values(
            id=uuid.uuid4(), owner_id=owner, sha256=ref.sha256, processor=processor,
            processor_version=version, params_hash=key, result_json=result, duration_ms=duration_ms,
        ).on_conflict_do_nothing(constraint="uq_artifact_derived_key"))
    return Cached(result, False, duration_ms)


__all__ = ["ArtifactAccessError", "ArtifactRef", "Cached", "cached", "load", "params_hash",
           "resolve_key", "resolve_refs", "session_factory"]
