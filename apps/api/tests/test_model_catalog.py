"""Phase 34: GET /models reports providers and roles without exposing secrets."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.services import model_catalog


@pytest.fixture
def fake_ollama() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps({"models": [{"name": "qwen2.5:0.5b"}, {"name": "qwen2.5:3b"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    model_catalog._cache.clear()
    yield
    model_catalog._cache.clear()


def test_models_requires_auth(anon_client: TestClient) -> None:
    assert anon_client.get("/models").status_code == 401


def test_models_lists_local_models_and_never_returns_keys(client: TestClient, fake_ollama: str,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "ollama_base_url", fake_ollama)
    monkeypatch.setattr(s, "openai_api_key", "sk-test-secret-value")
    monkeypatch.setattr(s, "cheap_model_name", "qwen2.5:0.5b")
    monkeypatch.setattr(s, "strong_model_name", "llama-not-pulled")
    resp = client.get("/models")
    assert resp.status_code == 200
    assert "sk-test-secret-value" not in resp.text
    body = resp.json()
    by = {p["name"]: p for p in body["providers"]}
    assert by["ollama"]["available"] is True and by["ollama"]["models"] == ["qwen2.5:0.5b", "qwen2.5:3b"]
    assert by["openai"]["configured"] is True and by["openai"]["available"] is None  # never probed
    assert by["anthropic"]["configured"] is False
    assert body["role_status"]["cheap"] == "installed"
    assert body["role_status"]["strong"] == "not installed locally"


def test_unreachable_ollama_is_reported_not_raised(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "ollama_base_url", "http://127.0.0.1:9")
    body = client.get("/models").json()
    ollama = next(p for p in body["providers"] if p["name"] == "ollama")
    assert ollama["available"] is False and ollama["detail"].startswith("not reachable")


def test_a_failed_probe_is_retried_soon_but_a_success_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ollama answers slowly while loading a model; one failed probe must not
    hide the installed models for the full cache window (final debugging pass)."""
    calls: list[str] = []
    results = iter([(False, [], "not reachable (TimeoutError)"), (True, ["qwen2.5:3b"], "1 model installed")])
    monkeypatch.setattr(model_catalog, "_probe_ollama", lambda url: calls.append(url) or next(results))
    clock = [100.0]
    monkeypatch.setattr(model_catalog.time, "monotonic", lambda: clock[0])
    assert model_catalog.ollama_status("http://o")[0] is False
    clock[0] += 1.0
    assert model_catalog.ollama_status("http://o")[0] is False  # within the failure window: cached
    clock[0] += model_catalog._FAILURE_CACHE_S
    assert model_catalog.ollama_status("http://o")[1] == ["qwen2.5:3b"]  # retried
    clock[0] += model_catalog._CACHE_S - 1
    assert model_catalog.ollama_status("http://o")[0] is True
    assert len(calls) == 2
