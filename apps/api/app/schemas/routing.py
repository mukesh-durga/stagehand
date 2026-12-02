"""Schemas for model routing stats."""

import uuid
from datetime import datetime

from pydantic import BaseModel


class RoutingStatResponse(BaseModel):
    id: uuid.UUID
    workflow_id: uuid.UUID | None
    workflow_version_id: uuid.UUID | None
    node_id: str | None
    model_name: str
    route_key: str
    policy: str = "ucb1"
    pulls: int  # observations: decisions with a reward
    total_reward: float
    average_reward: float
    total_latency_ms: int
    average_latency_ms: float
    total_cost_usd: float
    average_cost_usd: float
    total_quality_score: float
    average_quality_score: float
    pending: int = 0  # decided, reward not yet known
    failures: int = 0  # the model's call failed (reward 0)
    unavailable: int = 0  # the model reported unavailable (no reward)
    created_at: datetime
    updated_at: datetime
