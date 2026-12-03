"""Providers for a user's own keys (BYOK, Phase 45a).

A workflow names a credential by id (``credentialId`` in a step's config).
At the moment a step calls the model, the worker:

1. loads the credential row and checks it belongs to the run's owner and is
   active (so queued, retried, recovered or replayed runs cannot use a
   revoked or foreign credential);
2. opens the sealed key with ``CREDENTIAL_PRIVATE_KEY``;
3. calls the provider through the connector HTTP client: TLS, the address of
   every DNS answer checked (no private, loopback or metadata addresses), the
   connection pinned to the checked address, no redirects.

The key lives only inside the provider object for the call. It is never put
in a workflow, queue message, trace, checkpoint or log; provider error text
is scrubbed of it before it propagates. If the credential fails, the step
fails: Stagehand never substitutes the platform's own models or keys.

Supported: OpenAI, Anthropic, Google Gemini, OpenAI-compatible endpoints.
Implemented against the providers' public HTTP APIs; live connectivity is
only verified for endpoints we could reach without a paid key (see docs).
"""

from __future__ import annotations

import base64
import re
import json
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import quote, urlsplit

from worker.ai.content import ImagePart, StructuredPart, TextPart, UnsupportedContentError, parse_parts
from worker.ai.pricing import OPENAI_PRICE_PER_1K, Price, _match, register_pricing
from worker.ai.providers.base import Message, ModelProvider, ModelProviderError, ModelRateLimitError, ModelResponse
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.config import get_settings
from worker.integrations.config import AuthConfig, ConnectionConfig, _is_loopback
from worker.integrations.errors import (
    IntegrationAuthError,
    IntegrationEgressError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationRateLimitedError,
    IntegrationRejectedError,
)
from worker.integrations.http import HttpClient
from worker.integrations.netpolicy import DestinationPolicy
from worker.security import sealedbox

PROVIDERS = ("openai", "anthropic", "gemini", "openai_compatible")
OFFICIAL_BASE = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com/v1",
                 "gemini": "https://generativelanguage.googleapis.com/v1beta"}
ANTHROPIC_VERSION = "2023-06-01"


class CredentialUnavailableError(ModelNotAvailableError):
    """The step's credential is missing, foreign, revoked or unreadable. Permanent."""


class CredentialRejectedError(ModelNotAvailableError):
    """The provider refused the key (401/403) or the request (4xx). Permanent."""


@dataclass(frozen=True)
class CredentialInfo:
    id: str
    owner_id: str
    provider: str
    label: str
    base_url: str
    default_models: dict[str, str] = field(default_factory=dict)
    models: dict[str, Any] = field(default_factory=dict)
    daily_spend_limit_usd: Decimal | None = None


def load_credential(credential_id: Any, owner_id: str | None) -> tuple[CredentialInfo, str]:
    """Authorise and open a credential for one call. Raises CredentialUnavailableError."""
    from worker import artifacts
    from worker.models import ProviderCredential

    try:
        cid = uuid.UUID(str(credential_id))
    except (TypeError, ValueError):
        raise CredentialUnavailableError(f"{credential_id!r} is not a credential id") from None
    if not owner_id:
        raise CredentialUnavailableError("this run has no owner, so it cannot use a personal provider credential")
    with artifacts.session_factory() as db:
        row = db.get(ProviderCredential, cid)
        if row is None or str(row.owner_id) != str(owner_id):
            raise CredentialUnavailableError(f"provider credential {cid} not found for this workflow's owner")
        if row.status != "active":
            raise CredentialUnavailableError(
                f"provider credential '{row.label}' is {row.status}; the step was not run with any other "
                "provider (rotate in a new key or choose another credential)")
        info = CredentialInfo(id=str(row.id), owner_id=str(row.owner_id), provider=row.provider, label=row.label,
                              base_url=row.base_url or OFFICIAL_BASE.get(row.provider, ""),
                              default_models=dict(row.default_models or {}), models=dict(row.models_json or {}),
                              daily_spend_limit_usd=row.daily_spend_limit_usd)
        blob = bytes(row.ciphertext)
        aads = [sealedbox.aad_for(row.owner_id, row.id, row.provider, row.base_url)]
        if row.provider in OFFICIAL_BASE:  # endpoint fixed in code: v1 rows stay valid
            aads.append(sealedbox.legacy_aad_for(row.owner_id, row.id, row.provider))
    s = get_settings()
    keys = [k for k in (s.credential_private_key, s.credential_private_key_previous) if k]
    if not keys:
        raise CredentialUnavailableError("this worker has no CREDENTIAL_PRIVATE_KEY, so it cannot open "
                                         "personal provider credentials")
    for key in keys:
        for aad in aads:
            try:
                return info, sealedbox.open_sealed(blob, key, aad)
            except sealedbox.SealedBoxError:
                continue
    raise CredentialUnavailableError(f"provider credential '{info.label}' cannot be opened on this worker "
                                     "(sealed with a different key, or for a different endpoint); "
                                     "save the key again")


def check_endpoint(provider: str, base_url: str) -> None:
    """Static endpoint rules (the HTTP client re-checks every resolved address)."""
    s = get_settings()
    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if provider != "openai_compatible":
        if base_url.rstrip("/") != OFFICIAL_BASE[provider]:
            raise CredentialUnavailableError(f"{provider} credentials must use {OFFICIAL_BASE[provider]}")
        return
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.query:
        raise CredentialUnavailableError("the endpoint URL is not a plain http(s) URL")
    loopback = _is_loopback(host)
    if loopback and not s.byok_allow_loopback_endpoints:
        raise CredentialUnavailableError("endpoints on the worker itself are allowed on self-hosted installs only")
    if parts.scheme == "http" and not loopback:
        raise CredentialUnavailableError("the endpoint must use https")
    allowed = [h.strip().lower() for h in s.byok_compatible_allowed_hosts.split(",") if h.strip()]
    if allowed and host not in allowed and not loopback:
        raise CredentialUnavailableError(f"host {host} is not in BYOK_COMPATIBLE_ALLOWED_HOSTS")


def _parts(content: Any, loader: Any) -> list[tuple[str, Any]]:
    """[("text", str) | ("image", png bytes)]; audio/document parts are refused."""
    if isinstance(content, str):
        return [("text", content)]
    out: list[tuple[str, Any]] = []
    for p in parse_parts(content):
        if isinstance(p, TextPart):
            out.append(("text", p.text))
        elif isinstance(p, StructuredPart):
            out.append(("text", json.dumps(p.data, default=str)))
        elif isinstance(p, ImagePart):
            if loader is None:
                raise UnsupportedContentError("image parts need an image loader")
            out.append(("image", loader(p)))
        else:
            raise UnsupportedContentError(f"{p.type} parts must be converted to text or images first")
    return out


class _ByokProvider(ModelProvider):
    supports_images = True
    provider = ""
    # Set by provider_for(): the owner to re-check the stored credential for
    # before every request. None for providers built from an unsaved key.
    recheck_owner: str | None = None

    def __init__(self, info: CredentialInfo, secret: str) -> None:
        check_endpoint(info.provider, info.base_url)
        self.info = info
        host = (urlsplit(info.base_url).hostname or "").lower()
        # A self-hosted endpoint on this machine is local compute ($0).
        self.kind = "byok_local" if info.provider == "openai_compatible" and _is_loopback(host) \
            else f"byok_{info.provider}"
        # Concurrency and 429 back-off are per credential: one user's rate
        # limit never slows another user's calls to the same provider.
        self.slot_key = f"byok:{info.id}"
        self._secret = secret
        s = get_settings()
        conn = ConnectionConfig(name=f"byok_{info.provider}", connector=f"byok_{info.provider}@1",
                                base_url=info.base_url, auth=self._auth(secret),
                                timeout_ms=int(min(60.0, s.byok_timeout_s) * 1000), connect_timeout_ms=5000)
        # No private ranges for user endpoints, whatever the connector setting is.
        self.http = HttpClient(conn, secret or None, policy=DestinationPolicy(), extra_headers=self._headers())

    def __repr__(self) -> str:
        return f"{type(self).__name__}(credential={self.info.id}, provider={self.info.provider})"

    def _auth(self, secret: str) -> AuthConfig:
        return AuthConfig(type="bearer") if secret else AuthConfig(type="none")

    def _headers(self) -> dict[str, str]:
        return {}

    def _scrub(self, text: str) -> str:
        from worker.security.redaction import scrub_text

        if self._secret:
            text = text.replace(self._secret, "[REDACTED]")
        return scrub_text(text)[0]

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None,
                 query: dict[str, Any] | None = None) -> dict[str, Any]:
        label = f"{self.info.provider} ({self.info.label})"
        if self.recheck_owner is not None:
            assert_still_active(self.info.id, self.recheck_owner)
        try:
            return self.http.request(method, path, body=body, query=query)
        except IntegrationRateLimitedError as exc:
            # A 429 that means "no credit / daily quota used up" will not clear
            # on retry: fail the step instead of retrying it (audit B-10).
            if _EXHAUSTED.search(str(exc)):
                raise CredentialRejectedError(f"{label}: the provider reports the account's quota or credit is "
                                              "used up (HTTP 429); not retried, no other provider used") from None
            raise ModelRateLimitError(f"{label}: rate limited by the provider",
                                      retry_after_s=exc.retry_after_s) from None
        except IntegrationNotFoundError as exc:
            raise ModelNotAvailableError(self._scrub(f"{label}: {exc}")) from None
        except IntegrationAuthError:
            raise CredentialRejectedError(f"{label}: the provider rejected the key (HTTP 401/403); "
                                          "no other provider was used") from None
        except IntegrationRejectedError as exc:
            raise CredentialRejectedError(self._scrub(f"{label}: request rejected: {exc}")) from None
        except IntegrationEgressError as exc:
            raise CredentialUnavailableError(self._scrub(f"{label}: endpoint refused by network policy: {exc}")) \
                from None
        except IntegrationError as exc:
            raise ModelProviderError(self._scrub(f"{label}: {exc}")) from None

    def list_models(self) -> list[dict[str, Any]]:
        raise NotImplementedError


# 429 bodies that mean an exhausted account rather than a transient rate limit:
# OpenAI "insufficient_quota", Gemini per-day quota metrics.
_EXHAUSTED = re.compile(r"insufficient_quota|PerDay|billing", re.I)

# o1/o3/o4-mini... and the GPT-5 family: request parameters differ (see generate).
_OPENAI_REASONING = re.compile(r"^(o\d|gpt-5)", re.I)


class OpenAIStyleProvider(_ByokProvider):
    """OpenAI and OpenAI-compatible endpoints (/chat/completions, /models)."""

    supports_native_tools = True

    def generate(self, *, model: str, messages: list[Message], temperature: float = 0.2, max_tokens: int = 512,
                 tools: list[dict[str, Any]] | None = None, image_loader: Any = None, format: Any = None,
                 **_: Any) -> ModelResponse:
        wire = []
        for m in messages:
            parts = _parts(m.get("content", ""), image_loader)
            if all(k == "text" for k, _ in parts):
                content: Any = "\n\n".join(v for _, v in parts)
            else:
                content = [{"type": "text", "text": v} if k == "text" else
                           {"type": "image_url", "image_url": {"url": "data:image/png;base64,"
                                                                      + base64.b64encode(v).decode()}}
                           for k, v in parts]
            item = {"role": m.get("role", "user"), "content": content}
            if m.get("role") == "tool":
                item = {"role": "user", "content": f"Tool result ({m.get('tool_name', 'tool')}): {content}"}
            wire.append(item)
        body: dict[str, Any] = {"model": model, "messages": wire, "stream": False}
        if self.info.provider == "openai":
            # Audit B-7 (from OpenAI's public API reference; verified against the
            # emulator only): current chat models take max_completion_tokens
            # (max_tokens is deprecated, and rejected by reasoning models), and
            # reasoning models reject a non-default temperature.
            body["max_completion_tokens"] = max_tokens
            if not _OPENAI_REASONING.match(model):
                body["temperature"] = temperature
        else:  # OpenAI-compatible servers (Ollama, vLLM, LM Studio...) take max_tokens
            body["temperature"] = temperature
            body["max_tokens"] = max_tokens
        if tools:
            body["tools"] = tools
        if format:
            body["response_format"] = {"type": "json_object"}
            # json_object mode requires the word "json" somewhere in the messages.
            if not any("json" in str(m.get("content", "")).lower() for m in wire):
                note = "Respond with a single JSON object."
                if wire and wire[0]["role"] == "system" and isinstance(wire[0]["content"], str):
                    wire[0]["content"] = f"{wire[0]['content']}\n\n{note}"
                else:
                    wire.insert(0, {"role": "system", "content": note})
        start = time.monotonic()
        data = self._request("POST", "/chat/completions", body)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise ModelProviderError(f"{self.kind}: unexpected response shape") from None
        usage = data.get("usage") or None
        in_tok = int(usage.get("prompt_tokens") or 0) if usage else 0
        out_tok = int(usage.get("completion_tokens") or 0) if usage else 0
        from worker.integrations.examples.openai_compatible import _parse_tool_calls

        return ModelResponse(text=message.get("content") or "", model_name=data.get("model") or model,
                             input_tokens=in_tok, output_tokens=out_tok,
                             latency_ms=int((time.monotonic() - start) * 1000), usage_reported=usage is not None,
                             tool_calls=_parse_tool_calls(message))

    def list_models(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/models")
        return [{"id": str(m.get("id")), "declared": {}} for m in (data.get("data") or []) if m.get("id")]


class AnthropicProvider(_ByokProvider):
    def _auth(self, secret: str) -> AuthConfig:
        return AuthConfig(type="header", header="x-api-key")

    def _headers(self) -> dict[str, str]:
        return {"anthropic-version": ANTHROPIC_VERSION}

    def generate(self, *, model: str, messages: list[Message], temperature: float = 0.2, max_tokens: int = 512,
                 image_loader: Any = None, format: Any = None, **_: Any) -> ModelResponse:
        system, wire = [], []
        for m in messages:
            parts = _parts(m.get("content", ""), image_loader)
            if m.get("role") == "system":
                system.extend(v for k, v in parts if k == "text")
                continue
            # Anthropic rejects empty text blocks (audit B-8).
            blocks = [{"type": "text", "text": v} if k == "text" else
                      {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                   "data": base64.b64encode(v).decode()}}
                      for k, v in parts if k != "text" or str(v).strip()]
            if not blocks:
                blocks = [{"type": "text", "text": "(empty message)"}]
            role = "assistant" if m.get("role") == "assistant" else "user"
            wire.append({"role": role, "content": blocks})
        if format:
            system.append("Respond with a single JSON object only.")
        body: dict[str, Any] = {"model": model, "max_tokens": max_tokens, "temperature": temperature,
                                "messages": wire}
        if system:
            body["system"] = "\n\n".join(system)
        start = time.monotonic()
        data = self._request("POST", "/messages", body)
        text = "".join(b.get("text", "") for b in (data.get("content") or []) if b.get("type") == "text")
        usage = data.get("usage") or None
        return ModelResponse(text=text, model_name=data.get("model") or model,
                             input_tokens=int((usage or {}).get("input_tokens") or 0),
                             output_tokens=int((usage or {}).get("output_tokens") or 0),
                             latency_ms=int((time.monotonic() - start) * 1000), usage_reported=usage is not None)

    def list_models(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/models", query={"limit": 100})
        return [{"id": str(m.get("id")), "declared": {}} for m in (data.get("data") or []) if m.get("id")]


class GeminiProvider(_ByokProvider):
    def _auth(self, secret: str) -> AuthConfig:
        return AuthConfig(type="header", header="x-goog-api-key")

    def generate(self, *, model: str, messages: list[Message], temperature: float = 0.2, max_tokens: int = 512,
                 image_loader: Any = None, format: Any = None, **_: Any) -> ModelResponse:
        system, contents = [], []
        for m in messages:
            parts = _parts(m.get("content", ""), image_loader)
            if m.get("role") == "system":
                system.extend(v for k, v in parts if k == "text")
                continue
            wire = [{"text": v} if k == "text" else
                    {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(v).decode()}}
                    for k, v in parts]
            contents.append({"role": "model" if m.get("role") == "assistant" else "user", "parts": wire})
        config: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if format:
            config["responseMimeType"] = "application/json"
        body: dict[str, Any] = {"contents": contents, "generationConfig": config}
        if system:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
        name = model.removeprefix("models/")
        start = time.monotonic()
        data = self._request("POST", f"/models/{quote(name, safe='.-_')}:generateContent", body)
        try:
            parts = data["candidates"][0]["content"].get("parts") or []
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ModelProviderError(f"{self.kind}: no candidate in the response") from None
        usage = data.get("usageMetadata") or None
        return ModelResponse(text="".join(p.get("text", "") for p in parts), model_name=name,
                             input_tokens=int((usage or {}).get("promptTokenCount") or 0),
                             # Thinking tokens are billed as output by Gemini (audit B-3).
                             output_tokens=int((usage or {}).get("candidatesTokenCount") or 0)
                             + int((usage or {}).get("thoughtsTokenCount") or 0),
                             latency_ms=int((time.monotonic() - start) * 1000), usage_reported=usage is not None)

    def list_models(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/models", query={"pageSize": 200})
        out = []
        for m in data.get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            out.append({"id": str(m.get("name", "")).removeprefix("models/"),
                        "declared": {"text_generation": "generateContent" in methods,
                                     "embedding": "embedContent" in methods},
                        "input_token_limit": m.get("inputTokenLimit")})
        return [m for m in out if m["id"]]


_CLASSES = {"openai": OpenAIStyleProvider, "openai_compatible": OpenAIStyleProvider,
            "anthropic": AnthropicProvider, "gemini": GeminiProvider}


def build_provider(info: CredentialInfo, secret: str) -> _ByokProvider:
    if info.provider not in _CLASSES:
        raise CredentialUnavailableError(f"unsupported provider {info.provider!r}")
    return _CLASSES[info.provider](info, secret)


def provider_for(credential_id: Any, owner_id: str | None) -> _ByokProvider:
    info, secret = load_credential(credential_id, owner_id)
    provider = build_provider(info, secret)
    provider.recheck_owner = owner_id
    return provider


def assert_still_active(credential_id: str, owner_id: str | None) -> None:
    """Re-read a credential's owner and status (audit B-4).

    A node opens its provider once and reuses it for retries, the fallback and
    every tool-loop turn; a key revoked or deleted meanwhile must stop the next
    call, as the credential service promises ("re-checked on every call")."""
    from worker import artifacts
    from worker.models import ProviderCredential

    with artifacts.session_factory() as db:
        row = db.get(ProviderCredential, uuid.UUID(str(credential_id)))
        if row is None or str(row.owner_id) != str(owner_id):
            raise CredentialUnavailableError(f"provider credential {credential_id} no longer exists")
        if row.status != "active":
            raise CredentialUnavailableError(
                f"provider credential '{row.label}' was {row.status} during this step; the step was not "
                "continued with any other provider")


# --- pricing: estimates only ---------------------------------------------------------

def _default_price() -> Price:
    try:
        i, o = (float(x) for x in get_settings().byok_default_price_per_1k.split(","))
    except ValueError:
        i, o = 0.015, 0.075
    return Price(i, o, "byok_default_estimate")


def _openai_price(model: str) -> Price:
    p = _match(model, OPENAI_PRICE_PER_1K)
    return Price(p[0], p[1], "price_table") if p else _default_price()


def _compatible_price(model: str) -> Price:
    return _default_price()


register_pricing("byok_local", lambda m: Price(0.0, 0.0, "local_compute"))
for _kind, _fn in (("byok_openai", _openai_price), ("byok_anthropic", lambda m: _default_price()),
                   ("byok_gemini", lambda m: _default_price()), ("byok_openai_compatible", _compatible_price)):
    register_pricing(_kind, _fn)
