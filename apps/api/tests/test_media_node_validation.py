"""Save-time validation of multimodal steps (Phase 41+)."""

import pytest
from fastapi.testclient import TestClient


def _graph(node_type: str, **cfg):
    return {
        "nodes": [
            {"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {"id": "m", "type": node_type, "position": {"x": 1, "y": 0}, "config": cfg},
            {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}},
        ],
        "edges": [{"id": "1", "source": "in", "target": "m"}, {"id": "2", "source": "m", "target": "out"}],
    }


def test_vision_step_is_saved(client: TestClient) -> None:
    resp = client.post("/workflows", json={"name": "v", "graph": _graph(
        "vision", artifacts=["screenshot"], prompt="What failed?", pages=[1, 2], maxPages=2,
        model="qwen2.5vl:3b", responseFormat="json")})
    assert resp.status_code == 201, resp.text
    assert resp.json()["graph"]["nodes"][1]["type"] == "vision"


@pytest.mark.parametrize("cfg,needle", [
    ({"model": "bad model!"}, "model must be a model name"),
    ({"artifacts": ["../etc/passwd"]}, "artifacts must name inputs"),
    ({"artifacts": [f"a{i}" for i in range(17)]}, "at most 16"),
    ({"pages": [0]}, "pages must be a list"),
    ({"pages": "1-3"}, "pages must be a list"),
    ({"maxPages": 50}, "maxPages must be an integer in [1, 8]"),
    ({"timeoutMs": True}, "timeoutMs must be an integer"),
    ({"prompt": "x" * 8001}, "prompt must be text"),
])
def test_invalid_vision_steps_are_rejected(client: TestClient, cfg, needle) -> None:
    resp = client.post("/workflows", json={"name": "v", "graph": _graph("vision", **cfg)})
    assert resp.status_code == 400 and needle in resp.json()["detail"], resp.text


def test_unknown_step_types_are_still_rejected(client: TestClient) -> None:
    assert client.post("/workflows", json={"name": "v", "graph": _graph("video")}).status_code == 422


def test_document_step_is_saved(client: TestClient) -> None:
    resp = client.post("/workflows", json={"name": "d", "graph": _graph(
        "document", mode="combined", fields=["invoice_number", {"name": "total", "type": "number"}],
        minOcrConfidence=70, visionModel="qwen2.5vl:3b")})
    assert resp.status_code == 201, resp.text


@pytest.mark.parametrize("cfg,needle", [
    ({"mode": "magic"}, "mode must be one of"),
    ({"mode": "vision"}, "configure at least one"),
    ({"fields": ["a b"]}, "each field needs a name"),
    ({"fields": ["a", {"name": "a"}]}, "unique"),
    ({"fields": [{"name": "a", "type": "money"}]}, "field type must be"),
    ({"minOcrConfidence": 140}, "minOcrConfidence"),
    ({"visionModel": "rm -rf"}, "visionModel must be a model name"),
])
def test_invalid_document_steps_are_rejected(client: TestClient, cfg, needle) -> None:
    resp = client.post("/workflows", json={"name": "d", "graph": _graph("document", **cfg)})
    assert resp.status_code == 400 and needle in resp.json()["detail"], resp.text


def test_transcribe_step_language_is_checked(client: TestClient) -> None:
    ok = client.post("/workflows", json={"name": "t", "graph": _graph("transcribe", artifacts="call", language="en")})
    assert ok.status_code == 201, ok.text
    bad = client.post("/workflows", json={"name": "t", "graph": _graph("transcribe", language="english; rm")})
    assert bad.status_code == 400 and "language must be" in bad.json()["detail"]


def test_retrieve_step_validation(client: TestClient) -> None:
    ok = client.post("/workflows", json={"name": "r", "graph": _graph(
        "retrieve", query="{{transcribe.text}}", scope="library", topK=5, minScore=0.4,
        embeddingModel="nomic-embed-text")})
    assert ok.status_code == 201, ok.text
    for cfg, needle in (({}, "query is required"), ({"query": "x", "scope": "all"}, "scope must be"),
                        ({"query": "x", "topK": 50}, "topK must be"), ({"query": "x", "minScore": 2}, "minScore")):
        resp = client.post("/workflows", json={"name": "r", "graph": _graph("retrieve", **cfg)})
        assert resp.status_code == 400 and needle in resp.json()["detail"], (cfg, resp.text)


def test_resource_mode_is_checked(client: TestClient) -> None:
    ok = client.post("/workflows", json={"name": "r", "graph": _graph("vision", resourceMode="auto")})
    assert ok.status_code == 201
    bad = client.post("/workflows", json={"name": "r", "graph": _graph("vision", resourceMode="cheapest")})
    assert bad.status_code == 400 and "resourceMode" in bad.json()["detail"]
