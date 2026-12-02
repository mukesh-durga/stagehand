"""The example provider plugin (OpenAI-compatible HTTP API), Phase 25.

A fake server checks request shape, parsing and error mapping. The optional
real test runs the provider contract against local Ollama's compatible
endpoint: ``STAGEHAND_OLLAMA_MODEL=qwen2.5:0.5b pytest tests/test_openai_compatible_plugin.py``.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from worker.ai.providers.base import ModelProviderError, ModelRateLimitError
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.integrations.contract_testing import check_provider_contract
from worker.integrations.examples.openai_compatible import OpenAICompatibleProvider


class _Fake:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.reply: tuple[int, dict[str, Any], dict[str, str]] = (200, {}, {})
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
                status, payload, headers = fake.reply
                raw = json.dumps(payload).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def fake():
    f = _Fake()
    yield f
    f.server.shutdown()
    f.server.server_close()


def test_completion_with_usage_and_tool_calls(fake: _Fake) -> None:
    fake.reply = (200, {"choices": [{"message": {"content": "ok", "tool_calls": [
        {"function": {"name": "acme_kb__search", "arguments": "{\"query\": \"refund\"}"}}]}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3}}, {})
    provider = OpenAICompatibleProvider(fake.url, api_key="secret-key")
    resp = check_provider_contract(provider, model="m", tools=[{"type": "function", "function": {"name": "x"}}])
    assert (resp.text, resp.input_tokens, resp.output_tokens, resp.cost_source) == ("ok", 12, 3, "local_compute")
    assert resp.tool_calls == [{"name": "acme_kb__search", "arguments": {"query": "refund"}}]
    sent = fake.requests[0]
    assert sent["path"] == "/v1/chat/completions" and sent["auth"] == "Bearer secret-key"
    assert sent["body"]["model"] == "m" and sent["body"]["max_tokens"] == 8 and sent["body"]["tools"]


def test_missing_usage_is_reported_as_missing(fake: _Fake) -> None:
    fake.reply = (200, {"choices": [{"message": {"content": "ok"}}]}, {})
    resp = OpenAICompatibleProvider(fake.url).generate(model="m", messages=[{"role": "user", "content": "x"}])
    assert resp.usage_reported is False and resp.input_tokens == 0  # budgets then charge the reservation


@pytest.mark.parametrize("status, headers, error", [
    (429, {"Retry-After": "2"}, ModelRateLimitError),
    (503, {}, ModelProviderError),
    (500, {}, ModelProviderError),
    (404, {}, ModelNotAvailableError),
    (401, {}, ModelNotAvailableError),
])
def test_http_errors_map_to_retryable_or_permanent_provider_errors(fake: _Fake, status, headers, error) -> None:
    fake.reply = (status, {"error": "x"}, headers)
    with pytest.raises(error) as info:
        OpenAICompatibleProvider(fake.url).generate(model="m", messages=[{"role": "user", "content": "x"}])
    if status == 429:
        assert info.value.retry_after_s == 2.0
    # 404/401 are permanent (not ModelProviderError, so not retried by the agent node).
    assert isinstance(info.value, ModelProviderError) is (error is not ModelNotAvailableError)


def test_egress_rules_apply_to_provider_base_urls(monkeypatch) -> None:
    from worker.integrations.errors import IntegrationConfigError

    monkeypatch.delenv("INTEGRATION_ALLOWED_HOSTS", raising=False)
    with pytest.raises(IntegrationConfigError, match="INTEGRATION_ALLOWED_HOSTS"):
        OpenAICompatibleProvider("https://api.example.com/v1")


@pytest.mark.skipif(not os.environ.get("STAGEHAND_OLLAMA_MODEL"), reason="set STAGEHAND_OLLAMA_MODEL (local Ollama)")
def test_contract_against_local_ollama() -> None:
    base = os.environ.get("OPENAI_COMPATIBLE_BASE_URL", "http://127.0.0.1:11434/v1")
    resp = check_provider_contract(OpenAICompatibleProvider(base), model=os.environ["STAGEHAND_OLLAMA_MODEL"])
    assert resp.usage_reported and resp.output_tokens > 0 and resp.estimated_cost_usd == 0.0
