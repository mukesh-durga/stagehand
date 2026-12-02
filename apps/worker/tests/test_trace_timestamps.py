"""Phase 28 (A-P28-1): trace timestamps are stored in UTC on any host timezone.

clickhouse_connect converts a *naive* datetime with the client process's local
timezone. The worker used to pass naive UTC, so a worker running on a
US-Eastern laptop stored every event 5 h in the future (the "future-dated
trace rows" of Phase 26). Containers run in UTC, which hid it.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest

from worker.clickhouse import TRACE_TABLE, _event_to_row, ensure_trace_table, insert_trace_event, utc_aware
from worker.engine.trace import TraceEvent


@pytest.fixture
def eastern_tz() -> Iterator[None]:
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


@pytest.fixture
def scratch_clickhouse() -> Iterator[object]:
    clickhouse_connect = pytest.importorskip("clickhouse_connect")
    from worker.config import get_settings

    s = get_settings()
    db = f"stagehand_tz_test_{uuid.uuid4().hex[:8]}"
    try:
        admin = clickhouse_connect.get_client(host=s.clickhouse_host, port=s.clickhouse_port,
                                              username=s.clickhouse_user, password=s.clickhouse_password)
        admin.command(f"CREATE DATABASE {db}")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"ClickHouse not available: {exc}")
    client = clickhouse_connect.get_client(host=s.clickhouse_host, port=s.clickhouse_port,
                                           username=s.clickhouse_user, password=s.clickhouse_password, database=db)
    try:
        yield client
    finally:
        admin.command(f"DROP DATABASE IF EXISTS {db}")


def _event(ts: datetime) -> TraceEvent:
    return TraceEvent(event_id=uuid.uuid4().hex, run_id="r", workflow_id="w", workflow_version_id="v", event_type="run_started",
                      status="running", timestamp=ts)


def test_rows_carry_aware_utc_timestamps() -> None:
    eastern = timezone(timedelta(hours=-5))
    row = _event_to_row(_event(datetime(2026, 12, 2, 9, 0, tzinfo=eastern)))
    assert row[7] == datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc) and row[7].tzinfo is timezone.utc
    assert utc_aware(datetime(2026, 12, 2, 14, 0)).tzinfo is timezone.utc  # naive means UTC


def test_stored_timestamp_matches_the_event_on_a_non_utc_host(eastern_tz, scratch_clickhouse) -> None:
    ensure_trace_table(scratch_clickhouse)
    now = datetime.now(timezone.utc)
    insert_trace_event(scratch_clickhouse, _event(now))
    stored_ms = scratch_clickhouse.query(f"SELECT toUnixTimestamp64Milli(timestamp) FROM {TRACE_TABLE}").result_rows[0][0]
    assert abs(stored_ms / 1000 - now.timestamp()) < 0.01  # was +18,000 s on this host before the fix
