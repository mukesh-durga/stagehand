"""Pydantic request/response schemas for workflows."""

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class NodeType(str, Enum):
    input = "input"
    agent = "agent"
    tool = "tool"
    router = "router"
    output = "output"
    # Multimodal steps (Phases 41-44), executed by the worker.
    vision = "vision"
    document = "document"
    transcribe = "transcribe"
    retrieve = "retrieve"


class Position(BaseModel):
    x: float
    y: float


class WorkflowNode(BaseModel):
    id: str
    type: NodeType
    position: Position
    config: dict[str, Any] = Field(default_factory=dict)


class WorkflowEdge(BaseModel):
    id: str
    source: str
    target: str
    condition: str | None = None
    # Router branch this edge leaves from (React Flow's source handle id).
    sourceHandle: str | None = Field(default=None, max_length=100)  # noqa: N815


class WorkflowGraph(BaseModel):
    # Bounded so one request cannot create an arbitrarily large execution plan.
    nodes: list[WorkflowNode] = Field(default_factory=list, max_length=100)
    edges: list[WorkflowEdge] = Field(default_factory=list, max_length=400)


class WorkflowCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    graph: WorkflowGraph


class WorkflowUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    graph: WorkflowGraph | None = None


class WorkflowResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    current_version_id: uuid.UUID | None
    current_version_number: int | None
    graph: WorkflowGraph
    created_at: datetime
    updated_at: datetime


class WorkflowVersionResponse(BaseModel):
    id: uuid.UUID
    workflow_id: uuid.UUID
    version_number: int
    graph: WorkflowGraph
    created_at: datetime
