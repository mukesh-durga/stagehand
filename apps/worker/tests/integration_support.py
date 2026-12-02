"""Fixtures: the mock enterprise systems on an ephemeral port, and connections to them."""

from __future__ import annotations

import json
import secrets
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest

from demos.mock_enterprise.server import load_config, serve
from worker.integrations.loader import load_connections
from worker.tools.registry import unregister_tool

TENANTS = {
    # Two customers whose systems differ: priority schemes, queues, collections.
    "acme": {"priorities": ["P1", "P2", "P3", "P4"]},
    "globex": {"priorities": ["low", "normal", "high", "urgent"]},
}


class MockSystems:
    def __init__(self) -> None:
        self.admin_token = secrets.token_hex(8)
        self.tokens = {t: {s: secrets.token_hex(8) for s in ("helpdesk", "docstore", "knowledge")} for t in TENANTS}
        self.state = load_config({"admin_token": self.admin_token, "tenants": {
            t: {"tokens": self.tokens[t], **cfg} for t, cfg in TENANTS.items()}})
        self.server, _ = serve(self.state)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def admin(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body else None,
                                     method="POST" if body is not None else "GET",
                                     headers={"X-Admin-Token": self.admin_token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())

    def faults(self, tenant: str, op: str, *modes: str) -> None:
        self.admin("/_admin/faults", {"tenant": tenant, "op": op, "modes": list(modes)})

    def snapshot(self) -> dict[str, Any]:
        return self.admin("/_admin/state")

    def env(self) -> dict[str, str]:
        return {f"{t.upper()}_{s.upper()}_TOKEN": tok for t, by in self.tokens.items() for s, tok in by.items()}

    def connections(self, **overrides: Any) -> dict[str, Any]:
        def conn(name: str, tenant: str, system: str, options: dict[str, Any], **extra: Any) -> dict[str, Any]:
            return {"name": name, "connector": f"{system}@1", "base_url": f"{self.base}/{tenant}/{system}",
                    "auth": {"type": "bearer", "token_env": f"{tenant.upper()}_{system.upper()}_TOKEN"},
                    "timeout_ms": 2000, "connect_timeout_ms": 500, "max_retries": 2, "options": options,
                    **extra, **overrides.get(name, {})}
        return {"version": 1, "connections": [
            conn("acme_desk", "acme", "helpdesk", {"priority_map": {"low": "P4", "medium": "P3", "high": "P2",
                                                                    "critical": "P1"}, "queue": "ACME-SUP",
                                                   "default_tags": ["acme"]}),
            conn("acme_docs", "acme", "docstore", {"collection": "acme-handbook"}),
            conn("acme_kb", "acme", "knowledge", {"collection": "acme-handbook"}),
            conn("globex_desk", "globex", "helpdesk", {"queue": "OPS", "default_tags": ["globex"]}),
            conn("globex_docs", "globex", "docstore", {"collection": "globex-runbooks"}),
            conn("globex_kb", "globex", "knowledge", {"collection": "globex-runbooks"}),
        ]}


@pytest.fixture
def mock_systems() -> Iterator[MockSystems]:
    systems = MockSystems()
    yield systems
    systems.server.shutdown()
    systems.server.server_close()


@pytest.fixture
def connected(mock_systems: MockSystems, tmp_path) -> Iterator[MockSystems]:
    """Register every connection's tools for the duration of a test."""
    path = tmp_path / "integrations.json"
    path.write_text(json.dumps(mock_systems.connections()))
    names = load_connections(str(path), env=mock_systems.env())
    try:
        yield mock_systems
    finally:
        for name in names:
            unregister_tool(name)
