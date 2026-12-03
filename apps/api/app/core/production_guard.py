"""Refuse to start a production API with development-only or unsafe settings.

Called from the application lifespan. Outside ``APP_ENV=production`` it does
nothing, so local development, tests and the browser suite keep their
conveniences (loopback BYOK endpoints, the dev JWT secret, plain-http URLs).

Fatal problems stop the process with every problem listed, names only, never
values. Warnings are logged. The worker has its own copy of the checks that
apply to it (``worker/production_guard.py``).

Trust boundary: endpoints the operator configures (``OLLAMA_BASE_URL``, the
database, Redis, ClickHouse) may be private addresses. Endpoints a *user*
saves with a personal key are untrusted and keep every SSRF check; the only
switch that loosens those checks (``BYOK_ALLOW_LOOPBACK_ENDPOINTS``) is
refused here.
"""

from __future__ import annotations

import base64
import ipaddress
import logging
from urllib.parse import urlsplit

from app.config import Settings

logger = logging.getLogger(__name__)

# Values that ship in this repository's templates, tests or browser suite.
KNOWN_SECRETS = frozenset({
    "dev-insecure-jwt-secret-change-me",
    "e2e-only-secret-not-used-anywhere-else-0123456789",
    "stagehand", "postgres", "password", "changeme", "change-me",
})
DEFAULT_DB_PASSWORDS = frozenset({"", "stagehand", "postgres", "password"})


class UnsafeProductionConfig(RuntimeError):
    """Production settings that must not be used."""


def low_entropy(secret: str, *, min_distinct: int) -> bool:
    """True for secrets like ``xxxx…`` or ``abababab…`` that pass a length check."""
    return len(set(secret)) < min_distinct


def key_problem(name: str, value: str) -> str | None:
    """A base64 X25519 key must decode to 32 bytes that look random."""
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
    """Loopback, private addresses and single-label service names (``ollama``)."""
    host = host.lower().strip("[]")
    if not host or host == "localhost" or "." not in host and ":" not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith((".internal", ".local", ".localhost"))
    return ip.is_private or ip.is_loopback


def problems(s: Settings) -> tuple[list[str], list[str]]:
    """(fatal, warnings) for a production API. Names only, never values."""
    fatal: list[str] = []
    warn: list[str] = []
    if s.app_env != "production":
        return fatal, warn

    # Untrusted, user-supplied endpoints: no loopback exception in production.
    if s.byok_allow_loopback_endpoints:
        fatal.append("BYOK_ALLOW_LOOPBACK_ENDPOINTS=true lets users point a personal provider at this server's "
                     "own services; it is for local development only")

    # Transport and cookies.
    if s.cookie_secure is False:
        fatal.append("COOKIE_SECURE=false sends session cookies over plain HTTP")
    if not s.frontend_url.startswith("https://"):
        fatal.append("FRONTEND_URL must be an https:// URL")
    for origin in (o.strip() for o in s.backend_cors_origins.split(",") if o.strip()):
        if origin == "*" or not origin.startswith("https://"):
            fatal.append("BACKEND_CORS_ORIGINS may list only https:// origins (no '*', no plain http)")
            break

    # Secrets: defaults, test values and low-entropy values.
    jwt = s.jwt_secret_key or ""
    if jwt in KNOWN_SECRETS or low_entropy(jwt, min_distinct=12):
        fatal.append("JWT_SECRET_KEY is a known or low-entropy value; generate one with "
                     "`python -c 'import secrets; print(secrets.token_urlsafe(48))'`")
    db_password = url_password(s.database_url) if s.database_url else s.postgres_password
    if db_password is None or db_password in DEFAULT_DB_PASSWORDS:
        fatal.append("the Postgres password (DATABASE_URL or POSTGRES_PASSWORD) is empty or a default")
    if s.clickhouse_enabled and (s.clickhouse_password in KNOWN_SECRETS or not s.clickhouse_password):
        fatal.append("CLICKHOUSE_PASSWORD is empty or a default while ClickHouse is enabled")
    if s.credential_public_key and (msg := key_problem("CREDENTIAL_PUBLIC_KEY", s.credential_public_key)):
        fatal.append(msg)
    if s.webhook_signing_key and (len(s.webhook_signing_key) < 32
                                  or low_entropy(s.webhook_signing_key, min_distinct=12)):
        fatal.append("WEBHOOK_SIGNING_KEY must be a random value of at least 32 characters")
    if s.metrics_token and (len(s.metrics_token) < 24 or low_entropy(s.metrics_token, min_distinct=10)):
        fatal.append("METRICS_TOKEN must be a random value of at least 24 characters")
    if s.stripe_secret_key.startswith(("sk_live_", "rk_live_")):
        fatal.append("STRIPE_SECRET_KEY is a live key; Stagehand supports Stripe test mode only")

    # Platform-funded inference must be a decision, not an accident.
    if s.openai_api_key or s.anthropic_api_key:
        warn.append("a platform OpenAI/Anthropic key is set on the API; hosted users must never be billed to it "
                    "(the worker refuses paid platform inference while QUOTA_ENABLED=true)")

    ollama = urlsplit(s.ollama_base_url)
    if ollama.scheme == "http" and not is_internal_host(ollama.hostname or ""):
        warn.append("OLLAMA_BASE_URL is plain http to a public host; prompts would cross the internet unencrypted")
    if not url_password(s.redis_url):
        warn.append("REDIS_URL has no password; keep Redis on a private network (the cloud profile sets one)")
    if s.signup_mode == "open":
        warn.append("SIGNUP_MODE=open: anyone can create an account" +
                    ("" if s.max_users else " and MAX_USERS is unlimited"))
    return fatal, warn


def enforce(s: Settings) -> None:
    fatal, warn = problems(s)
    for w in warn:
        logger.warning("production configuration: %s", w)
    if fatal:
        raise UnsafeProductionConfig(
            "refusing to start with APP_ENV=production:\n  - " + "\n  - ".join(fatal))
