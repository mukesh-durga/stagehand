"""Artifact endpoints (Phase 40): upload, list, inspect, download, preview, delete.

Every endpoint is scoped to the signed-in user; another user's artifact id
answers 404 exactly like a missing one.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.authz import AdminUser, CurrentUser
from app.config import get_settings
from app.core.hardening import rate_limit
from app.db.postgres import get_db
from app.services import artifact_service as svc

router = APIRouter(prefix="/artifacts", tags=["artifacts"])

upload_rate_limit = rate_limit("uploads", lambda: get_settings().upload_rate_limit_per_minute)

# Shown in the browser: images and audio. Everything else downloads.
_INLINE = ("image/", "audio/")


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(upload_rate_limit)])
def upload_artifact(user: CurrentUser, file: UploadFile = File(...),
                    db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        art = svc.ingest(db, user.id, file.file, file.filename)
    except svc.ArtifactRejectedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    finally:
        file.file.close()
    return svc.to_dict(art)


@router.get("")
def list_artifacts(user: CurrentUser, kind: str | None = Query(default=None, pattern="^(image|document|audio|text)$"),
                   limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
                   db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [svc.to_dict(a) for a in svc.list_artifacts(db, user.id, kind=kind, limit=limit, offset=offset)]


@router.get("/{artifact_id}")
def get_artifact(artifact_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        art = svc.get_artifact(db, user.id, artifact_id)
    except svc.ArtifactNotFoundError:
        raise _not_found() from None
    return {**svc.to_dict(art), **svc.derived_summary(db, art)}


@router.get("/{artifact_id}/content")
def get_content(artifact_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> FileResponse:
    try:
        art, path = svc.content_path(db, user.id, artifact_id)
    except svc.ArtifactNotFoundError:
        raise _not_found() from None
    disposition = "inline" if art.media_type.startswith(_INLINE) else "attachment"
    return FileResponse(
        path, media_type=art.media_type, filename=art.filename, content_disposition_type=disposition,
        headers={"Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "private, no-store"},
    )


@router.get("/{artifact_id}/preview")
def get_preview(artifact_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> FileResponse:
    try:
        path = svc.preview_path(db, user.id, artifact_id)
    except svc.ArtifactNotFoundError:
        raise _not_found() from None
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.delete("/{artifact_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_artifact(artifact_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> Response:
    try:
        svc.delete_artifact(db, user.id, artifact_id)
    except svc.ArtifactNotFoundError:
        raise _not_found() from None
    except svc.ArtifactInUseError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="A queued or running run uses this artifact") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/maintenance/purge")
def purge(_: AdminUser, db: Session = Depends(get_db)) -> dict[str, int]:
    """Operator: apply retention now (also runs at API start-up)."""
    return svc.purge_expired(db)
