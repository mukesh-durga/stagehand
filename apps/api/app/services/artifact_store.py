"""Local content-addressed artifact storage (Phase 39–40).

Layout under the store root (``Settings.artifact_root``)::

    .incoming/<uuid>.part          an upload in progress (never read by anyone)
    <owner_id>/<sha[:2]>/<sha256>  the bytes, named by their hash
    <owner_id>/previews/<sha>.png  a small preview, regenerated on demand

* **Stable identity.** Rows in ``artifacts`` have a UUID; the bytes are named
  by their SHA-256, so two uploads of the same file by one owner share one
  blob. Blobs are per owner: a hash never reveals another tenant's files.
* **Atomic writes.** Bytes stream to ``.incoming`` while being hashed and
  counted, and are renamed into place only after validation succeeds.
* **No caller-supplied paths.** Keys are built from a UUID and a hex digest
  that this module computes; ``resolve`` refuses anything else.

The worker reads the same layout (``worker.artifacts.store``). A different
backend (S3, GCS) would implement the same four operations.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CHUNK = 1 << 16


class StorageLimitError(Exception):
    """The upload is larger than the allowed size."""


@dataclass(frozen=True)
class StoredUpload:
    temp_path: Path
    sha256: str
    size_bytes: int
    head: bytes  # first bytes, for signature checks


class LocalArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    # --- keys -------------------------------------------------------------

    @staticmethod
    def key_for(owner_id: uuid.UUID, sha256: str) -> str:
        if not _HEX64.match(sha256):
            raise ValueError("invalid content hash")
        return f"{uuid.UUID(str(owner_id))}/{sha256[:2]}/{sha256}"

    def resolve(self, key: str) -> Path:
        """Absolute path of a stored blob. Only keys built by ``key_for``."""
        parts = key.split("/")
        if len(parts) != 3 or not _HEX64.match(parts[2]) or parts[1] != parts[2][:2]:
            raise ValueError("invalid storage key")
        uuid.UUID(parts[0])
        return self.root / parts[0] / parts[1] / parts[2]

    def preview_path(self, owner_id: uuid.UUID, sha256: str) -> Path:
        if not _HEX64.match(sha256):
            raise ValueError("invalid content hash")
        return self.root / str(uuid.UUID(str(owner_id))) / "previews" / f"{sha256}.png"

    # --- writes -----------------------------------------------------------

    def receive(self, stream: BinaryIO, *, max_bytes: int) -> StoredUpload:
        """Stream an upload to a temporary file, hashing and counting it.
        Raises ``StorageLimitError`` (and removes the part file) past ``max_bytes``."""
        incoming = self.root / ".incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        temp = incoming / f"{uuid.uuid4()}.part"
        digest = hashlib.sha256()
        size = 0
        head = b""
        try:
            with open(temp, "wb") as out:
                while True:
                    chunk = stream.read(_CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise StorageLimitError(f"file exceeds {max_bytes} bytes")
                    if len(head) < 64:
                        head += chunk[: 64 - len(head)]
                    digest.update(chunk)
                    out.write(chunk)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        return StoredUpload(temp, digest.hexdigest(), size, head)

    def commit(self, upload: StoredUpload, owner_id: uuid.UUID) -> str:
        """Move a validated upload into place; returns its storage key."""
        key = self.key_for(owner_id, upload.sha256)
        dest = self.resolve(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():  # same owner, same bytes: keep one copy
            upload.temp_path.unlink(missing_ok=True)
        else:
            os.replace(upload.temp_path, dest)
            os.chmod(dest, 0o600)
        return key

    def discard(self, upload: StoredUpload) -> None:
        upload.temp_path.unlink(missing_ok=True)

    def delete(self, key: str) -> None:
        path = self.resolve(key)
        path.unlink(missing_ok=True)
        owner_dir = path.parent.parent
        preview = owner_dir / "previews" / f"{path.name}.png"
        preview.unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        try:
            return self.resolve(key).is_file()
        except ValueError:
            return False

    # --- maintenance ------------------------------------------------------

    def cleanup_incomplete(self, older_than_s: float) -> int:
        """Remove upload part files older than ``older_than_s`` (a crashed or
        abandoned upload). Returns how many were removed."""
        incoming = self.root / ".incoming"
        if not incoming.is_dir():
            return 0
        cutoff = time.time() - older_than_s
        removed = 0
        for part in incoming.glob("*.part"):
            try:
                if part.stat().st_mtime < cutoff:
                    part.unlink()
                    removed += 1
            except FileNotFoundError:
                continue
        return removed

    def usage_bytes(self, owner_id: uuid.UUID) -> int:
        owner_dir = self.root / str(uuid.UUID(str(owner_id)))
        if not owner_dir.is_dir():
            return 0
        return sum(p.stat().st_size for p in owner_dir.rglob("*") if p.is_file())

    def purge_owner(self, owner_id: uuid.UUID) -> None:
        shutil.rmtree(self.root / str(uuid.UUID(str(owner_id))), ignore_errors=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()
