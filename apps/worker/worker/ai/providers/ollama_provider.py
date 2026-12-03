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

import http.client
import json
import socket
import time
import urllib.parse
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from worker.ai.providers.base import (
    Message,
    ModelProvider,
    ModelProviderError,
    ModelRateLimitError,
    ModelResponse,
)
from worker.engine.call_scope import CallAbortedError, current_scope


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
    # Images are sent as base64 in ``images`` (Ollama's multimodal chat field).
    # Whether a given *model* reads them is a capability of the model, checked
    # by the capability router before the call (worker.ai.capabilities).
    supports_images = True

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

    def show(self, model: str) -> dict[str, Any]:
        """Ollama's model card: capabilities, context length, quantization."""
        return self._post("/api/show", {"model": model})

    def embed(self, model: str, inputs: list[str], *, keep_alive: str | None = None) -> dict[str, Any]:
        """Batched embeddings (``/api/embed``): {"embeddings": [[...]], ...}."""
        payload: dict[str, Any] = {"model": model, "input": inputs}
        if keep_alive:
            payload["keep_alive"] = keep_alive
        start = time.monotonic()
        data = self._post("/api/embed", payload)
        data["latency_ms"] = int((time.monotonic() - start) * 1000)
        return data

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
        image_loader: Callable[[Any], bytes] | None = None,
        keep_alive: str | None = None,
    ) -> ModelResponse:
        if any(not isinstance(m.get("content", ""), str) for m in messages):
            from worker.ai.content import UnsupportedContentError, to_ollama

            if image_loader is None:
                raise UnsupportedContentError("image parts need an image loader")
            messages = to_ollama(messages, image_loader)
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        from worker.config import get_settings

        settings = get_settings()
        if settings.ollama_num_ctx > 0:  # Phase 58: per-request, never a server setting
            payload["options"]["num_ctx"] = settings.ollama_num_ctx
        keep_alive = keep_alive or settings.ollama_keep_alive or None
        if seed is not None:
            payload["options"]["seed"] = seed
        if format is not None:
            payload["format"] = format
        if tools:
            payload["tools"] = tools
        if keep_alive:
            payload["keep_alive"] = keep_alive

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
    #
    # http.client (not urllib) so the socket exists before the response does:
    # a non-streaming chat sends its headers only when generation ends, and
    # the call must be abortable while it waits. Aborting shuts the socket
    # down; Ollama stops generating when its client disconnects (measured,
    # docs/cancellation.md).

    @contextmanager
    def _exchange(self, method: str, path: str, payload: dict[str, Any] | None = None):  # type: ignore[no-untyped-def]
        url = urllib.parse.urlsplit(self.base_url)
        https = url.scheme == "https"
        conn_cls = http.client.HTTPSConnection if https else http.client.HTTPConnection
        conn = conn_cls(url.hostname or "localhost", url.port or (443 if https else 80),
                        timeout=self.timeout_s)
        scope = current_scope()
        unregister = scope.on_abort(lambda: _shutdown(conn))
        try:
            try:
                conn.connect()
                scope.raise_if_aborted()
                body = json.dumps(payload).encode() if payload is not None else None
                headers = {"Content-Type": "application/json"} if body is not None else {}
                conn.request(method, url.path.rstrip("/") + path, body=body, headers=headers)
                resp = conn.getresponse()
                if resp.status >= 400:
                    self._raise_for_status(resp)
                yield resp
            except CallAbortedError:
                raise
            except (ModelProviderError, ModelNotAvailableError):
                raise
            except (OSError, http.client.HTTPException, ValueError) as exc:
                if scope.aborted:
                    raise CallAbortedError(scope.reason or "aborted") from exc
                raise ModelProviderError(f"ollama unreachable at {self.base_url}: {exc}") from exc
        finally:
            unregister()
            conn.close()

    @staticmethod
    def _raise_for_status(resp: http.client.HTTPResponse) -> None:
        body = resp.read().decode(errors="replace")[:300]
        if resp.status == 404 and "not found" in body.lower():
            raise ModelNotAvailableError(f"ollama: {body}")
        if resp.status in (429, 503):
            retry = resp.getheader("Retry-After")
            raise ModelRateLimitError(
                f"ollama overloaded ({resp.status})",
                retry_after_s=float(retry) if retry and retry.isdigit() else 1.0,
            )
        raise ModelProviderError(f"ollama HTTP {resp.status}: {body}")

    def _get(self, path: str) -> dict[str, Any]:
        with self._exchange("GET", path) as resp:
            return json.loads(resp.read() or b"{}")

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._exchange("POST", path, payload) as resp:
            return json.loads(resp.read() or b"{}")

    def _stream(
        self, payload: dict[str, Any], on_token: Callable[[str], None] | None
    ) -> tuple[str, dict[str, Any]]:
        parts: list[str] = []
        final: dict[str, Any] = {}
        with self._exchange("POST", "/api/chat", payload) as resp:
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


def _shutdown(conn: http.client.HTTPConnection) -> None:
    """Abort from another thread: unblock the reader and drop the connection."""
    sock = conn.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
