"""Connector tools become usable in workflows only through the deployment catalog (Phase 25)."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.config import Settings
from app.services import reconciliation_service

from .test_runs import valid_graph


def _graph_with(tool_name: str) -> dict:
    g = valid_graph()
    g["nodes"].insert(1, {"id": "t", "type": "tool", "position": {"x": 0, "y": 0},
                          "config": {"toolName": tool_name}})
    return g


def test_connection_tools_need_the_deployment_catalog(client: TestClient, tmp_path, monkeypatch) -> None:
    entry = {"name": "acme_desk__create_ticket", "description": "[acme_desk] Open a ticket.", "side_effect": True,
             "idempotency": "key", "reconciliation": "not_needed", "timeout_ms": 4000, "max_retries": 2,
             "input_schema": {}, "output_schema": {}, "connection": "acme_desk", "connector": "helpdesk@1",
             "contract": "stagehand.connector/v1"}
    body = {"name": "uses a connector", "graph": _graph_with("acme_desk__create_ticket")}

    reconciliation_service._catalog.cache_clear()
    try:
        refused = client.post("/workflows", json=body)
        assert refused.status_code == 400 and "unknown tool" in refused.text

        path = tmp_path / "deployment_tools.json"
        path.write_text(json.dumps({"tools": [entry]}))
        monkeypatch.setattr(reconciliation_service, "get_settings", lambda: Settings(tool_catalog_extra=str(path)))
        reconciliation_service._catalog.cache_clear()
        assert client.post("/workflows", json=body).status_code == 201
        listed = {t["name"]: t for t in client.get("/tools").json()}
        assert listed["acme_desk__create_ticket"]["connector"] == "helpdesk@1"
        assert "calculator" in listed  # built-ins stay
    finally:
        reconciliation_service._catalog.cache_clear()


def test_connection_restricted_to_other_accounts_is_invisible_and_refused(
        client: TestClient, tmp_path, monkeypatch, test_user) -> None:
    mine = {"name": "acme_kb__search", "description": "[acme_kb] Search.", "side_effect": False,
            "idempotency": "natural", "reconciliation": "not_needed", "timeout_ms": 4000, "max_retries": 2,
            "input_schema": {}, "output_schema": {}, "allowed_owners": [str(test_user[0].id)]}
    theirs = {**mine, "name": "globex_kb__search", "allowed_owners": ["00000000-0000-0000-0000-000000000001"]}
    path = tmp_path / "deployment_tools.json"
    path.write_text(json.dumps({"tools": [mine, theirs]}))
    monkeypatch.setattr(reconciliation_service, "get_settings", lambda: Settings(tool_catalog_extra=str(path)))
    reconciliation_service._catalog.cache_clear()
    try:
        names = {t["name"] for t in client.get("/tools").json()}
        assert "acme_kb__search" in names and "globex_kb__search" not in names
        assert "allowed_owners" not in client.get("/tools").json()[0]  # other accounts' ids are not shown
        assert client.post("/workflows", json={"name": "ok", "graph": _graph_with("acme_kb__search")}
                           ).status_code == 201
        refused = client.post("/workflows", json={"name": "no", "graph": _graph_with("globex_kb__search")})
        assert refused.status_code == 400 and "unknown tool" in refused.text
    finally:
        reconciliation_service._catalog.cache_clear()
