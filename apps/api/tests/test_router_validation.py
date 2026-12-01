"""Save-time router validation (shared condition vectors with the worker)."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services.conditions import ConditionError, evaluate, validate

VECTORS = json.loads((Path(__file__).resolve().parents[3] / "infra" / "condition_vectors.json").read_text())


@pytest.mark.parametrize("case", VECTORS["evaluate"], ids=lambda c: json.dumps(c["cond"])[:60])
def test_shared_evaluation_vectors(case):
    validate(case["cond"])
    assert evaluate(case["cond"], VECTORS["data"]) is case["expect"]


@pytest.mark.parametrize("case", VECTORS["invalid"], ids=lambda c: c["why"])
def test_shared_invalid_vectors(case):
    with pytest.raises(ConditionError):
        validate(case["cond"])


def _graph(branches, handle="billing", **cfg):
    return {
        "nodes": [
            {"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {"id": "r", "type": "router", "position": {"x": 1, "y": 0}, "config": {"branches": branches, **cfg}},
            {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}},
        ],
        "edges": [{"id": "1", "source": "in", "target": "r"},
                  {"id": "2", "source": "r", "target": "out", "sourceHandle": handle}],
    }


OK = [{"id": "billing", "condition": {"field": "category", "op": "eq", "value": "billing"}}]


def test_valid_router_is_saved_with_handles(client: TestClient) -> None:
    resp = client.post("/workflows", json={"name": "r", "graph": _graph(OK)})
    assert resp.status_code == 201
    assert resp.json()["graph"]["edges"][1]["sourceHandle"] == "billing"


@pytest.mark.parametrize(
    "graph,needle",
    [
        (_graph([{"id": "b", "condition": {"field": "x", "op": "regex", "value": "."}}], handle="b"), "unknown op"),
        (_graph(OK, handle="nope"), "unknown branch"),
        # Audit A-TL-3: a handle-less edge from a branched router never ran.
        (_graph(OK, handle=None), "without a branch"),
        (_graph(OK, default="missing"), "default"),
        (_graph([*OK, *OK]), "unique"),
        (_graph(OK, mode="random"), "mode"),
    ],
)
def test_invalid_routers_are_rejected(client: TestClient, graph, needle) -> None:
    resp = client.post("/workflows", json={"name": "r", "graph": graph})
    assert resp.status_code == 400 and needle in resp.json()["detail"]
