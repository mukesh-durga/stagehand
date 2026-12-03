"""The API's shared ClickHouse client must be safe to use from several request threads."""

from typing import Any

import clickhouse_connect

from app.db import clickhouse


def test_shared_client_sends_no_session_id(monkeypatch):
    """A session id makes ClickHouse reject overlapping queries from one client.

    The dashboard reads analytics and a run's trace at the same time; with a
    session id one of the two requests failed with HTTP 500.
    """
    seen: dict[str, Any] = {}

    def fake_get_client(**kwargs: Any) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(clickhouse_connect, "get_client", fake_get_client)
    clickhouse._client.cache_clear()
    try:
        clickhouse._client()
    finally:
        clickhouse._client.cache_clear()
    assert seen["autogenerate_session_id"] is False
