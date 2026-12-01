"""Workflow CRUD endpoints."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.authz import CurrentUser, require_workflow
from app.db.postgres import get_db
from app.schemas.workflow import (
    WorkflowCreate,
    WorkflowResponse,
    WorkflowUpdate,
    WorkflowVersionResponse,
)
from app.services import workflow_service
from app.services.exceptions import GraphValidationError, WorkflowNotFoundError

router = APIRouter(prefix="/workflows", tags=["workflows"])


@router.post("", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
def create_workflow(
    payload: WorkflowCreate, user: CurrentUser, db: Session = Depends(get_db)
) -> WorkflowResponse:
    try:
        return workflow_service.create_workflow(db, payload, owner_id=user.id)
    except GraphValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("", response_model=list[WorkflowResponse])
def list_workflows(
    user: CurrentUser,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[WorkflowResponse]:
    return workflow_service.list_workflows(db, owner_id=user.id, limit=limit, offset=offset)


@router.get("/{workflow_id}", response_model=WorkflowResponse)
def get_workflow(
    workflow_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> WorkflowResponse:
    require_workflow(db, user, workflow_id)
    try:
        return workflow_service.get_workflow(db, workflow_id)
    except WorkflowNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")


@router.put("/{workflow_id}", response_model=WorkflowResponse)
def update_workflow(
    workflow_id: uuid.UUID,
    payload: WorkflowUpdate,
    user: CurrentUser,
    db: Session = Depends(get_db),
) -> WorkflowResponse:
    require_workflow(db, user, workflow_id)
    try:
        return workflow_service.update_workflow(db, workflow_id, payload)
    except WorkflowNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")
    except GraphValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workflow(
    workflow_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> Response:
    require_workflow(db, user, workflow_id)
    try:
        workflow_service.delete_workflow(db, workflow_id)
    except WorkflowNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{workflow_id}/versions", response_model=list[WorkflowVersionResponse])
def list_workflow_versions(
    workflow_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> list[WorkflowVersionResponse]:
    require_workflow(db, user, workflow_id)
    try:
        return workflow_service.list_workflow_versions(db, workflow_id)
    except WorkflowNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")
