"""Local inference through Ollama (free, no API key).

Talks to the Ollama HTTP API (``/api/chat``) with the standard library only.

* Token usage comes from Ollama's ``prompt_eval_count`` / ``eval_count``; cost is
  $0 (``cost_source="local_compute"``). Token and runtime budgets still apply.
* ``format`` enables structured output: ``"json"`` or a JSON-Schema object.
* ``stream=True`` consumes Ollama's NDJSON stream (optionally reporting each
  chunk to ``on_token``) and returns the assembled response.
* Errors are classified: connection failures and 5xx -> ``ModelProviderError``
  (retryable); 429/503 overload -> ``ModelRateLimitError``; an unknown model ->
  ``ModelNotAvailableError`` (permanent configuration error).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from worker.ai.providers.base import (
    Message,
    ModelProvider,
    ModelProviderError,
    ModelRateLimitError,
    ModelResponse,
)


def _parse_tool_calls(raw: Any) -> list[dict[str, Any]] | None:
    """Ollama returns [{"function": {"name", "arguments"}}]; arguments may be a
    dict or a JSON string depending on the model template."""
    if not raw:
        return None
    calls = []
    for item in raw:
        fn = (item or {}).get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"_unparsed": args}
        calls.append({"name": str(fn.get("name") or ""), "arguments": args if isinstance(args, dict) else {}})
    return calls or None


class ModelNotAvailableError(Exception):
    """The requested model is not installed/served. Permanent: not retried."""


class OllamaProvider(ModelProvider):
    kind = "ollama"
    # Ollama's /api/chat accepts "tools" and returns message.tool_calls for
    # models whose template supports it (qwen2.5, llama3.2: probed in Phase 16).
    supports_native_tools = True

    def __init__(self, base_url: str = "http://localhost:11434", *, timeout_s: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    # --- discovery --------------------------------------------------------

    def list_models(self) -> list[dict[str, Any]]:
        data = self._get("/api/tags")
        return list(data.get("models") or [])

    def is_available(self, model: str) -> bool:
        try:
            names = {m.get("name") for m in self.list_models()} | {
                m.get("model") for m in self.list_models()
            }
        except ModelProviderError:
            return False
        return model in names or f"{model}:latest" in names

    # --- generation -------------------------------------------------------

    def generate(
        self,
        *,
        model: str,
        messages: list[Message],
        temperature: float = 0.2,
        max_tokens: int = 512,
        format: str | dict[str, Any] | None = None,  # noqa: A002 - Ollama's field name
        stream: bool = False,
        on_token: Callable[[str], None] | None = None,
        seed: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if seed is not None:
            payload["options"]["seed"] = seed
        if format is not None:
            payload["format"] = format
        if tools:
            payload["tools"] = tools

        start = time.monotonic()
        tool_calls = None
        if stream:
            text, final = self._stream(payload, on_token)
        else:
            final = self._post("/api/chat", payload)
            message = final.get("message") or {}
            text = message.get("content", "")
            tool_calls = _parse_tool_calls(message.get("tool_calls"))
        latency_ms = int((time.monotonic() - start) * 1000)

        has_usage = "eval_count" in final or "prompt_eval_count" in final
        return ModelResponse(
            text=text,
            model_name=model,
            input_tokens=int(final.get("prompt_eval_count") or 0),
            output_tokens=int(final.get("eval_count") or 0),
            estimated_cost_usd=0.0,
            latency_ms=latency_ms,
            raw_response={
                "total_duration_ns": final.get("total_duration"),
                "load_duration_ns": final.get("load_duration"),
                "eval_duration_ns": final.get("eval_duration"),
                "done_reason": final.get("done_reason"),
            },
            usage_reported=has_usage,
            cost_source="local_compute",
            tool_calls=tool_calls,
        )

    # --- HTTP -------------------------------------------------------------

    def _open(self, req: urllib.request.Request):  # type: ignore[no-untyped-def]
        try:
            return urllib.request.urlopen(req, timeout=self.timeout_s)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            if exc.code == 404 and "not found" in body.lower():
                raise ModelNotAvailableError(f"ollama: {body}") from exc
            if exc.code in (429, 503):
                retry = exc.headers.get("Retry-After") if exc.headers else None
                raise ModelRateLimitError(
                    f"ollama overloaded ({exc.code})",
                    retry_after_s=float(retry) if retry and retry.isdigit() else 1.0,
                ) from exc
            raise ModelProviderError(f"ollama HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise ModelProviderError(f"ollama unreachable at {self.base_url}: {exc}") from exc

    def _get(self, path: str) -> dict[str, Any]:
        with self._open(urllib.request.Request(self.base_url + path)) as resp:
            return json.loads(resp.read() or b"{}")

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self._open(req) as resp:
            return json.loads(resp.read() or b"{}")

    def _stream(
        self, payload: dict[str, Any], on_token: Callable[[str], None] | None
    ) -> tuple[str, dict[str, Any]]:
        req = urllib.request.Request(
            self.base_url + "/api/chat",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        parts: list[str] = []
        final: dict[str, Any] = {}
        with self._open(req) as resp:
            for line in resp:
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if "error" in chunk:
                    raise ModelProviderError(f"ollama stream error: {chunk['error']}")
                piece = (chunk.get("message") or {}).get("content", "")
                if piece:
                    parts.append(piece)
                    if on_token is not None:
                        on_token(piece)
                if chunk.get("done"):
                    final = chunk
        return "".join(parts), final
