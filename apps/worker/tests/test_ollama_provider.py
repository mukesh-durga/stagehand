"""Ollama provider contract tests against a local fake Ollama HTTP server."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from worker.ai.providers.base import ModelProviderError, ModelRateLimitError
from worker.ai.providers.ollama_provider import ModelNotAvailableError, OllamaProvider

REQUESTS: list[dict] = []


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def _json(self, code: int, body: dict, headers: dict | None = None) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.path == "/api/tags":
            self._json(200, {"models": [{"name": "small:latest", "model": "small:latest"}]})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQUESTS.append(body)
        model = body["model"]
        if model == "missing":
            self._json(404, {"error": f"model '{model}' not found"})
            return
        if model == "busy":
            self._json(503, {"error": "server busy"}, {"Retry-After": "2"})
            return
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for piece in ["Hel", "lo"]:
                self.wfile.write((json.dumps({"message": {"content": piece}, "done": False}) + "\n").encode())
            self.wfile.write((json.dumps({"message": {"content": ""}, "done": True,
                                          "prompt_eval_count": 7, "eval_count": 2}) + "\n").encode())
            return
        self._json(200, {"message": {"role": "assistant", "content": '{"label": "positive"}'},
                         "done": True, "prompt_eval_count": 11, "eval_count": 5,
                         "total_duration": 1_000_000})


@pytest.fixture(scope="module")
def server():
    httpd = HTTPServer(("127.0.0.1", 0), FakeOllama)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


MSGS = [{"role": "user", "content": "classify: great product"}]


def test_generate_reports_tokens_and_zero_cost(server):
    r = OllamaProvider(server).generate(model="small", messages=MSGS, max_tokens=64, temperature=0.0)
    assert r.text == '{"label": "positive"}'
    assert (r.input_tokens, r.output_tokens) == (11, 5)
    assert r.estimated_cost_usd == 0.0 and r.cost_source == "local_compute"
    assert r.usage_reported is True
    sent = REQUESTS[-1]
    assert sent["options"] == {"temperature": 0.0, "num_predict": 64}
    assert sent["stream"] is False


def test_structured_output_format_is_forwarded(server):
    schema = {"type": "object", "properties": {"label": {"type": "string"}}}
    OllamaProvider(server).generate(model="small", messages=MSGS, format=schema)
    assert REQUESTS[-1]["format"] == schema


def test_streaming_assembles_chunks_and_usage(server):
    seen: list[str] = []
    r = OllamaProvider(server).generate(model="small", messages=MSGS, stream=True, on_token=seen.append)
    assert seen == ["Hel", "lo"] and r.text == "Hello"
    assert (r.input_tokens, r.output_tokens) == (7, 2)


def test_missing_model_is_permanent(server):
    with pytest.raises(ModelNotAvailableError):
        OllamaProvider(server).generate(model="missing", messages=MSGS)


def test_overload_maps_to_rate_limit_with_retry_after(server):
    with pytest.raises(ModelRateLimitError) as ei:
        OllamaProvider(server).generate(model="busy", messages=MSGS)
    assert ei.value.retry_after_s == 2.0


def test_unreachable_server_is_retryable_provider_error():
    with pytest.raises(ModelProviderError):
        OllamaProvider("http://127.0.0.1:9", timeout_s=1).generate(model="x", messages=MSGS)


def test_model_availability_check(server):
    p = OllamaProvider(server)
    assert p.is_available("small") and not p.is_available("nope")
    assert OllamaProvider("http://127.0.0.1:9", timeout_s=1).is_available("small") is False
