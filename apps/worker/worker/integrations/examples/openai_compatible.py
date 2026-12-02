"""Example provider plugin: any server that speaks the OpenAI-compatible
``/v1/chat/completions`` API.

Enable with::

    STAGEHAND_PLUGINS=worker.integrations.examples.openai_compatible
    MODEL_PROVIDER=openai_compatible
    OPENAI_COMPATIBLE_BASE_URL=http://127.0.0.1:11434/v1   # default: local Ollama's compatible endpoint
    OPENAI_COMPATIBLE_API_KEY=...                         # optional; sent as a bearer token
    CHEAP_MODEL_NAME=qwen2.5:0.5b

Local Ollama implements this API, so the plugin is tested against a real
server without any commercial key. It demonstrates the provider contract
(``stagehand.provider/v1``); it is registered from outside the engine, and the
engine was not changed to support it.

The base URL goes through the same egress checks as connectors
(``INTEGRATION_ALLOWED_HOSTS``). Calls to a loopback server are priced at $0
(``local_compute``); anything else gets the conservative unknown-model price.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

from worker.ai.pricing import ZERO_LOCAL, Price, price_for
from worker.ai.providers.base import Message, ModelProvider, ModelProviderError, ModelRateLimitError, ModelResponse
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.integrations.config import ConnectionConfig, _is_loopback, allowed_hosts, check_egress, environment
from worker.integrations.errors import (
    IntegrationAuthError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationRateLimitedError,
    IntegrationRejectedError,
)
from worker.integrations.http import HttpClient

NAME = "openai_compatible"


def _parse_tool_calls(message: dict[str, Any]) -> list[dict[str, Any]] | None:
    import json

    calls = []
    for item in message.get("tool_calls") or []:
        fn = item.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"_unparsed": args}
        calls.append({"name": str(fn.get("name") or ""), "arguments": args if isinstance(args, dict) else {}})
    return calls or None


class OpenAICompatibleProvider(ModelProvider):
    kind = NAME
    supports_native_tools = True

    def __init__(self, base_url: str, *, api_key: str | None = None, timeout_s: float = 120.0) -> None:
        conn = ConnectionConfig(name=NAME, connector="openai_compatible@1", base_url=base_url,
                                auth={"type": "bearer", "token_env": "OPENAI_COMPATIBLE_API_KEY"} if api_key
                                else {"type": "none"},
                                timeout_ms=int(min(timeout_s, 60) * 1000))
        check_egress(conn, allowed_hosts())
        self.http = HttpClient(conn, api_key)
        self.base_url = base_url

    def generate(self, *, model: str, messages: list[Message], temperature: float = 0.2, max_tokens: int = 512,
                 tools: list[dict[str, Any]] | None = None, **_: Any) -> ModelResponse:
        body: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature,
                                "max_tokens": max_tokens, "stream": False}
        if tools:
            body["tools"] = tools
        start = time.monotonic()
        try:
            data = self.http.request("POST", "/chat/completions", body=body)
        except IntegrationRateLimitedError as exc:
            raise ModelRateLimitError(str(exc), retry_after_s=exc.retry_after_s) from exc
        except IntegrationNotFoundError as exc:
            raise ModelNotAvailableError(f"{model}: {exc}") from exc
        except (IntegrationAuthError, IntegrationRejectedError) as exc:
            raise ModelNotAvailableError(str(exc)) from exc  # permanent: not retried
        except IntegrationError as exc:
            raise ModelProviderError(str(exc)) from exc  # unavailable/timeout/5xx: retryable
        latency_ms = int((time.monotonic() - start) * 1000)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelProviderError(f"{NAME}: unexpected response shape") from exc
        usage = data.get("usage") or None
        in_tok = int(usage.get("prompt_tokens") or 0) if usage else 0
        out_tok = int(usage.get("completion_tokens") or 0) if usage else 0
        price = _price_for_url(self.base_url)
        return ModelResponse(
            text=message.get("content") or "", model_name=model, input_tokens=in_tok, output_tokens=out_tok,
            estimated_cost_usd=price.cost(in_tok, out_tok), latency_ms=latency_ms,
            usage_reported=usage is not None, cost_source=price.source, tool_calls=_parse_tool_calls(message))


def _base_url() -> str:
    return environment().get("OPENAI_COMPATIBLE_BASE_URL", "http://127.0.0.1:11434/v1")


def _price_for_url(base_url: str) -> Price:
    """$0 on this machine; otherwise the most expensive known price (budgets stay safe)."""
    if _is_loopback((urlsplit(base_url).hostname or "").lower()):
        return ZERO_LOCAL
    return price_for("openai", "unknown-model")


def _pricing(model: str) -> Price:
    return _price_for_url(_base_url())


def register(api: Any) -> None:
    api.provider(
        NAME,
        lambda settings: OpenAICompatibleProvider(
            _base_url(), api_key=environment().get("OPENAI_COMPATIBLE_API_KEY") or None,
            timeout_s=float(getattr(settings, "ollama_timeout_s", 120.0))),
        pricing=_pricing,
    )
