"""ClickHouse client + trace inserts for the worker."""

import json
import logging
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

import clickhouse_connect
from clickhouse_connect.driver.client import Client

from worker.config import get_settings
from worker.engine.trace import TraceEvent

logger = logging.getLogger(__name__)

TRACE_TABLE = "trace_events"

TRACE_COLUMNS = [
    "event_id",
    "run_id",
    "workflow_id",
    "workflow_version_id",
    "node_id",
    "event_type",
    "status",
    "timestamp",
    "latency_ms",
    "model_name",
    "input_tokens",
    "output_tokens",
    "estimated_cost_usd",
    "tool_name",
    "retry_count",
    "error_message",
    "metadata_json",
]

CREATE_TRACE_TABLE = """
CREATE TABLE IF NOT EXISTS trace_events (
    event_id String,
    run_id String,
    workflow_id String,
    workflow_version_id String,
    node_id String,
    event_type String,
    status String,
    timestamp DateTime64(3),
    latency_ms UInt64,
    model_name String,
    input_tokens UInt64,
    output_tokens UInt64,
    estimated_cost_usd Float64,
    tool_name String,
    retry_count UInt8,
    error_message String,
    metadata_json String
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(timestamp)
ORDER BY (workflow_id, run_id, timestamp)
"""


@lru_cache
def _client() -> Client:
    s = get_settings()
    return clickhouse_connect.get_client(
        host=s.clickhouse_host,
        port=s.clickhouse_port,
        username=s.clickhouse_user,
        password=s.clickhouse_password,
        database=s.clickhouse_database,
        secure=s.clickhouse_secure,
    )


def get_clickhouse() -> Client:
    return _client()


def ensure_trace_table(client: Client) -> None:
    client.command(CREATE_TRACE_TABLE)
    apply_retention(client)


def apply_retention(client: Client, days: int | None = None) -> bool:
    """TRACE_RETENTION_DAYS > 0: ClickHouse drops trace rows older than that
    during merges (Phase 59). 0 (the default) keeps everything, so existing
    local data is never removed by an upgrade."""
    from worker.config import get_settings

    days = get_settings().trace_retention_days if days is None else days
    if days <= 0:
        return False
    client.command(f"ALTER TABLE {TRACE_TABLE} MODIFY TTL toDateTime(timestamp) + INTERVAL {int(days)} DAY")
    return True


def utc_aware(ts: datetime) -> datetime:
    """An aware UTC datetime; a naive one is taken to be UTC already."""
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


def _event_to_row(event: TraceEvent) -> list[Any]:
    # Timestamps are passed as *aware* UTC. clickhouse_connect converts a naive
    # datetime using the client process's local timezone, so the naive UTC value
    # used before Phase 28 was stored shifted by the host's UTC offset
    # (+5 h on a US-Eastern laptop; correct only in UTC containers).
    ts = utc_aware(event.timestamp)
    return [
        event.event_id,
        event.run_id,
        event.workflow_id,
        event.workflow_version_id,
        event.node_id,
        event.event_type,
        event.status,
        ts,
        int(event.latency_ms),
        event.model_name,
        int(event.input_tokens),
        int(event.output_tokens),
        float(event.estimated_cost_usd),
        event.tool_name,
        int(event.retry_count),
        event.error_message,
        json.dumps(event.metadata_json),
    ]


def insert_trace_event(client: Client, event: TraceEvent) -> None:
    client.insert(TRACE_TABLE, [_event_to_row(event)], column_names=TRACE_COLUMNS)
