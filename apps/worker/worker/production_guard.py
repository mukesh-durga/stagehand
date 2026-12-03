"""Refuse to start a production worker with development-only or unsafe settings.

Called from ``worker.main`` before anything is consumed. Outside
``APP_ENV=production`` it does nothing. The API has its own copy of the
checks that apply to it (``app/core/production_guard.py``).

The worker is where inference happens, so it also refuses the silent mock
fallback: with ``MODEL_PROVIDER=auto`` and no platform key, ``get_provider``
returns the deterministic mock, which would answer every hosted run with
canned text. Production must name a real provider, or opt in to the mock
explicitly with ``ALLOW_MOCK_INFERENCE=true`` (a demo deployment).

Trust boundary: ``OLLAMA_BASE_URL``, the database, Redis and ClickHouse are
operator-configured and may be private addresses. Endpoints that users save
with a personal key are untrusted and keep every SSRF check; the switch that
loosens them (``BYOK_ALLOW_LOOPBACK_ENDPOINTS``) is refused here.
"""

from __future__ import annotations

import base64
import ipaddress
import logging
from urllib.parse import urlsplit

from worker.config import Settings

logger = logging.getLogger(__name__)

KNOWN_SECRETS = frozenset({"stagehand", "postgres", "password", "changeme", "change-me"})
DEFAULT_DB_PASSWORDS = frozenset({"", "stagehand", "postgres", "password"})


class UnsafeProductionConfig(RuntimeError):
    """Production settings that must not be used."""


def key_problem(name: str, value: str) -> str | None:
    try:
        raw = base64.b64decode(value.strip(), validate=True)
    except (ValueError, TypeError):
        return f"{name} is not base64 (generate it with scripts/credential_keys.py)"
    if len(raw) != 32:
        return f"{name} must be a 32-byte key (generate it with scripts/credential_keys.py)"
    if len(set(raw)) < 16:
        return f"{name} does not look randomly generated (regenerate it with scripts/credential_keys.py)"
    return None


def url_password(url: str) -> str | None:
    try:
        return urlsplit(url).password
    except ValueError:
        return None


def is_internal_host(host: str) -> bool:
    host = host.lower().strip("[]")
    if not host or host == "localhost" or "." not in host and ":" not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith((".internal", ".local", ".localhost"))
    return ip.is_private or ip.is_loopback


def problems(s: Settings) -> tuple[list[str], list[str]]:
    """(fatal, warnings) for a production worker. Names only, never values."""
    fatal: list[str] = []
    warn: list[str] = []
    if s.app_env != "production":
        return fatal, warn

    if s.byok_allow_loopback_endpoints:
        fatal.append("BYOK_ALLOW_LOOPBACK_ENDPOINTS=true lets users point a personal provider at this server's "
                     "own services; it is for local development only")

    provider = (s.model_provider or "auto").lower()
    resolves_to_mock = provider == "mock" or (provider == "auto" and not s.openai_api_key)
    if resolves_to_mock and not s.allow_mock_inference:
        fatal.append(f"MODEL_PROVIDER={provider} resolves to the mock provider (canned answers). Set "
                     "MODEL_PROVIDER=ollama for hosted models, or ALLOW_MOCK_INFERENCE=true for a demo")

    db_password = url_password(s.database_url) if s.database_url else s.postgres_password
    if db_password is None or db_password in DEFAULT_DB_PASSWORDS:
        fatal.append("the Postgres password (DATABASE_URL or POSTGRES_PASSWORD) is empty or a default")
    clickhouse_on = s.clickhouse_enabled and s.trace_storage != "postgres"
    if clickhouse_on and (not s.clickhouse_password or s.clickhouse_password in KNOWN_SECRETS):
        fatal.append("CLICKHOUSE_PASSWORD is empty or a default while ClickHouse is enabled")
    for name in ("credential_private_key", "credential_private_key_previous"):
        value = getattr(s, name)
        if value and (msg := key_problem(name.upper(), value)):
            fatal.append(msg)

    ollama = urlsplit(s.ollama_base_url)
    if ollama.scheme == "http" and not is_internal_host(ollama.hostname or ""):
        warn.append("OLLAMA_BASE_URL is plain http to a public host; prompts would cross the internet unencrypted")
    if not url_password(s.redis_url):
        warn.append("REDIS_URL has no password; keep Redis on a private network (the cloud profile sets one)")
    if not s.credential_private_key:
        warn.append("CREDENTIAL_PRIVATE_KEY is empty: saved personal provider keys cannot be used")
    return fatal, warn


def enforce(s: Settings) -> None:
    fatal, warn = problems(s)
    for w in warn:
        logger.warning("production configuration: %s", w)
    if fatal:
        raise UnsafeProductionConfig(
            "refusing to start with APP_ENV=production:\n  - " + "\n  - ".join(fatal))
