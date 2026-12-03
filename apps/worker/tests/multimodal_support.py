"""Helpers for multimodal worker tests: artifacts in a temporary store."""

from __future__ import annotations

import hashlib
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from worker import artifacts
from worker.models import Artifact, Workflow


def use_session(monkeypatch: Any, db: Session, *, share_with_run_store: bool = False) -> None:
    """Route artifact reads and cache writes through the test transaction.

    With ``share_with_run_store``, the run store and this factory hold one
    re-entrant lock, so parallel node threads and the orchestrator never use
    the single test session at the same time (production opens a session
    per call instead)."""
    import threading

    lock = threading.RLock()

    @contextmanager
    def factory():  # type: ignore[no-untyped-def]
        with lock:
            yield db
            db.flush()
    monkeypatch.setattr(artifacts, "session_factory", factory)
    if share_with_run_store:
        from worker.engine import run_store

        original = run_store.RunStore.__init__

        def init(self, *a, **k):  # type: ignore[no-untyped-def]
            original(self, *a, **k)
            self.lock = lock
        monkeypatch.setattr(run_store.RunStore, "__init__", init)


def make_owner(db: Session) -> uuid.UUID:
    from sqlalchemy import text

    uid = uuid.uuid4()
    db.execute(text("INSERT INTO users (id, name, email, password_hash, role) "
                    "VALUES (:i, 't', :e, 'x', 'user')"), {"i": uid, "e": f"{uid}@example.com"})
    db.flush()
    return uid


def store_artifact(db: Session, root: Path, owner: uuid.UUID, data: bytes, *, kind: str,
                   media_type: str, metadata: dict[str, Any] | None = None, status: str = "ready") -> str:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{owner}/{sha[:2]}/{sha}"
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    art = Artifact(id=uuid.uuid4(), owner_id=owner, kind=kind, media_type=media_type, filename=f"f.{kind}",
                   size_bytes=len(data), sha256=sha, status=status, metadata_json=metadata or {},
                   storage_key=key, source="upload")
    db.add(art)
    db.flush()
    return str(art.id)


def owned_workflow(db: Session, owner: uuid.UUID) -> Workflow:
    wf = Workflow(name="mm", owner_id=owner)
    db.add(wf)
    db.flush()
    return wf
