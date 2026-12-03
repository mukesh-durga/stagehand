"""Application configuration loaded from environment / .env."""

import logging
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_log = logging.getLogger(__name__)

# Longest access-token lifetime accepted in production (minutes).
MAX_PRODUCTION_ACCESS_MINUTES = 60

# Per-deployment-mode defaults for the optional mode flags. An explicitly-set env
# var always wins; only unset (None) flags fall back to these.
_MODE_DEFAULTS = {
    "local": {
        "clickhouse_enabled": True,
        "worker_enabled": True,
        "hosted_demo_execution": False,
        "trace_storage": "clickhouse",
    },
    "hosted_demo": {
        "clickhouse_enabled": False,
        "worker_enabled": False,
        "hosted_demo_execution": True,
        "trace_storage": "postgres",
    },
}

def _candidate_env_files() -> tuple[str, ...]:
    """Return existing `.env` paths to load, safe at any install depth.

    Locally (monorepo) this finds the repo-root and apps/api `.env`; in the Docker
    image the app lives at `/app`, where those deep parents don't exist — so we
    never index a parent that isn't there. `.env` files are optional: on Render the
    process environment provides everything, so an empty result is fine.
    """
    parents = Path(__file__).resolve().parents  # apps/api/app/config.py -> [...]
    candidates: list[Path] = []
    # Repo-root .env (monorepo layout: config.py -> parents[3] == repo root).
    if len(parents) > 3:
        candidates.append(parents[3] / ".env")
    # apps/api/.env (one level above the `app` package; /app/.env in Docker).
    if len(parents) > 1:
        candidates.append(parents[1] / ".env")
    # Current working directory .env (e.g. when running from apps/api).
    candidates.append(Path.cwd() / ".env")

    seen: set[str] = set()
    existing: list[str] = []
    for path in candidates:
        key = str(path)
        if key not in seen:
            seen.add(key)
            if path.is_file():
                existing.append(key)
    return tuple(existing)


# Loaded once at import; env files are optional (process env vars still apply).
_ENV_FILES = _candidate_env_files()


def _normalize_database_url(url: str) -> str:
    """Normalize a managed-provider Postgres URL to the psycopg2 driver scheme.

    Neon/Supabase/Render emit `postgres://` or `postgresql://`; SQLAlchemy needs
    `postgresql+psycopg2://`. Returns the empty string unchanged.
    """
    if not url:
        return ""
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://") :]
    return url


class Settings(BaseSettings):
    """Typed application settings.

    Values are read from the repo-root .env (falling back to a local .env in the
    api directory). Unrelated keys in the shared .env are ignored.
    """

    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # App
    app_env: str = "development"
    api_port: int = 8000
    frontend_url: str = "http://localhost:5173"
    # Comma-separated list of additional allowed CORS origins (e.g. the Vercel URL).
    backend_cors_origins: str = ""

    # Deployment mode — "local" (full stack) or "hosted_demo" (free-tier, no
    # ClickHouse / no separate worker). The flags below default from this mode
    # when left unset, but any explicitly-set env var always wins.
    deployment_mode: str = "local"  # "local" | "hosted_demo"
    # Sentinels (None) so an explicit env value overrides the mode-based default.
    clickhouse_enabled: bool | None = None
    worker_enabled: bool | None = None
    hosted_demo_execution: bool | None = None
    trace_storage: str | None = None  # "clickhouse" | "postgres"

    @field_validator("clickhouse_enabled", "worker_enabled", "hosted_demo_execution", "trace_storage",
                     "cookie_secure", mode="before")
    @classmethod
    def _blank_is_unset(cls, v: object) -> object:
        # .env.example leaves these blank ("use the mode default"). A blank
        # value used to fail boolean parsing, so a fresh install did not start
        # (found by the Phase 26 clean-install check).
        return None if v == "" else v

    # AI provider selection. "mock" forces the deterministic provider (hosted demo).
    ai_provider: str = "mock"

    # PostgreSQL
    # In production set DATABASE_URL (Neon/Supabase/Render). When empty the URL is
    # built from the POSTGRES_* components below (used for local Docker Compose).
    database_url: str = ""
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "stagehand"
    postgres_user: str = "stagehand"
    postgres_password: str = "stagehand"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # ClickHouse
    clickhouse_host: str = "localhost"
    clickhouse_port: int = 8123
    clickhouse_user: str = "default"
    clickhouse_password: str = ""
    clickhouse_database: str = "stagehand"
    # ClickHouse Cloud requires TLS (port 8443, secure=True). Local Docker uses 8123.
    clickhouse_secure: bool = False

    # AI providers / models (optional; mock provider is used when keys are absent).
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    cheap_model_name: str = ""
    strong_model_name: str = ""
    default_eval_model_name: str = ""
    # Read by the worker; the API only reports them (GET /models, Phase 34).
    model_provider: str = "auto"
    routing_policy: str = "ucb1"
    ucb_exploration_weight: float = 0.5

    # Run limits / defaults
    # Durable run queue (Redis Stream). Must match the worker's RUN_STREAM_KEY.
    run_stream_key: str = "stream:workflow_runs"
    # Queue lanes (Phase 28): workflows whose recent runs take at least this long
    # (median, seconds) are queued on RUN_STREAM_KEY:long. Must match the worker.
    run_lanes_enabled: bool = True
    long_run_threshold_seconds: float = 2.0
    run_consumer_group: str = "stagehand-workers"

    # Local LLM judge (optional): an Ollama model name enables llm_as_judge.
    judge_model: str = ""
    ollama_base_url: str = "http://localhost:11434"
    judge_timeout_s: float = 60.0
    # Routing reward normalization (see docs/evals.md).
    reward_latency_ref_ms: float = 8000.0
    reward_token_ref: float = 1000.0
    reward_cost_ref_usd: float = 0.01

    # Admission control (back-pressure): queued + running runs allowed at once,
    # globally and per workflow (fairness). Excess requests get HTTP 429.
    max_inflight_runs: int = 200
    max_active_runs_per_workflow: int = 50
    max_active_runs_per_user: int = 100

    # API hardening (docs/security.md).
    rate_limit_enabled: bool = True
    auth_rate_limit_per_minute: int = 10
    run_rate_limit_per_minute: int = 60
    eval_rate_limit_per_minute: int = 30
    trust_proxy_headers: bool = False
    max_request_bytes: int = 1_000_000
    db_pool_size: int = 10
    db_max_overflow: int = 20
    # HTTP requests handled at once; 0 = the pool's size (pool + overflow).
    # Keep it at or below both the pool and AnyIO's 40 worker threads (Phase 27).
    max_concurrent_requests: int = 0
    # Prometheus scrape auth; unset = open in dev, disabled in production.
    metrics_token: str = ""
    admission_retry_after_seconds: int = 5
    default_run_concurrency: int = 4
    default_max_cost_usd: float = 0.50
    default_max_steps: int = 25
    default_max_runtime_seconds: int = 120

    # Billing (test mode only — never real charges)
    billing_mode: str = "mock"  # "mock" | "stripe_test"
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_id: str = ""

    # Auth / JWT. In production JWT_SECRET_KEY is required; in dev a safe insecure
    # default is filled so local runs and tests work without extra setup.
    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    # Access tokens are short-lived and bound to a server-side session (Phase 20).
    jwt_expires_minutes: int = 15
    # A session (sign-in) lasts this long unless revoked; refresh tokens rotate within it.
    session_days: int = 14
    # A rotated refresh token presented again within this window is treated as a
    # concurrent refresh (409, no tokens); later, as theft (the session is revoked).
    refresh_reuse_grace_seconds: int = 10
    # Refresh cookie. SameSite=lax works when web and API are same-site (localhost,
    # or app.example.com + api.example.com). Different sites need "none" + Secure.
    cookie_samesite: str = "lax"
    # Who may create an account (Phase 61). "open" (default, local), "invite"
    # (a code from SIGNUP_INVITE_CODES is required; for a public free tier),
    # or "closed" (no new accounts). MAX_USERS caps accounts in every mode (0 = no cap).
    signup_mode: str = "open"
    signup_invite_codes: str = ""  # comma-separated; treat like passwords
    max_users: int = 0
    # Path of the refresh cookie as the *browser* sees it. Behind a same-origin
    # proxy that adds a prefix (the Vercel rewrite /api/* -> API host), set
    # COOKIE_PATH=/api/auth so the browser sends it to /api/auth/refresh.
    cookie_path: str = "/auth"
    cookie_secure: bool | None = None  # default: True in production
    # When TRUST_PROXY_HEADERS=true: how many proxies append to X-Forwarded-For.
    # The client IP is the entry that many places from the right (A-SEC-3).
    trusted_proxy_hops: int = 1
    # Rate-limit scopes that refuse requests (503) when Redis is unavailable.
    rate_limit_fail_closed_scopes: str = "auth,refresh"

    # Connector tools of this deployment (Phase 25): a catalog file exported by
    # the worker from INTEGRATIONS_FILE, so workflows may reference them.
    tool_catalog_extra: str = ""
    # Inbound webhooks (Phase 25). Signing secrets are derived from this key and
    # never stored. Empty: derived from JWT_SECRET_KEY outside production;
    # in production webhooks are disabled until it is set (>= 32 chars).
    webhook_signing_key: str = ""
    webhook_tolerance_seconds: int = 300
    webhook_max_body_bytes: int = 65_536
    webhook_rate_limit_per_minute: int = 120

    # Multimodal artifacts (Phase 40). Bytes live in a local content-addressed
    # store shared with the workers; empty = <repo>/var/artifacts locally,
    # /data/artifacts in a container. Limits apply per upload or per owner.
    artifact_store_dir: str = ""
    max_upload_bytes: int = 20_000_000
    max_text_upload_bytes: int = 2_000_000
    max_image_pixels: int = 40_000_000
    max_image_side: int = 10_000
    max_pdf_pages: int = 50
    max_audio_seconds: int = 900
    max_artifacts_per_user: int = 1_000
    max_artifact_bytes_per_user: int = 1_000_000_000
    max_artifacts_per_run: int = 16
    artifact_retention_days: int = 30
    incomplete_upload_ttl_minutes: int = 60
    # Retention and quota-ledger pruning run at start-up and then every N
    # seconds in a background thread of each API process (0 = start-up only).
    retention_interval_seconds: int = 900
    # Days of Postgres-stored trace history to keep (TRACE_STORAGE=postgres;
    # 0 = keep everything). ClickHouse applies the same value as a TTL.
    trace_retention_days: int = 0
    # Untrusted PDFs are inspected in a child process with this time limit.
    media_probe_timeout_s: float = 20.0
    upload_rate_limit_per_minute: int = 30

    # --- Bring-your-own-key providers (Phase 45a) ---------------------------
    # X25519 public key (base64) used to seal stored provider credentials for
    # the workers; the API cannot open them. Generate with
    # scripts/credential_keys.py. Empty: storing credentials is disabled.
    credential_public_key: str = ""
    byok_enabled: bool = True
    byok_max_credentials_per_user: int = 10
    # Custom OpenAI-compatible endpoints: comma-separated host allowlist
    # (empty = any public https host; addresses are checked again by the worker
    # at connect time). Loopback/plain-http endpoints only on self-hosted installs.
    byok_compatible_allowed_hosts: str = ""
    byok_allow_loopback_endpoints: bool = False
    provider_task_queue_key: str = "stagehand:provider_tasks"
    provider_task_rate_limit_per_minute: int = 10

    # --- Daily quotas (Phase 45b; UTC days; docs/multimodal/quotas.md) -------
    # Per user and platform-wide ("global"). Inference metrics count only
    # Stagehand-hosted models; calls on a user's own key count against that
    # credential's own daily spend limit instead. Infrastructure limits (runs,
    # uploads, storage, concurrency) apply to everyone.
    quota_enabled: bool = True
    quota_exempt_admins: bool = True
    quota_user_runs: int = 200
    quota_global_runs: int = 5_000
    quota_user_inference_requests: int = 2_000
    quota_global_inference_requests: int = 50_000
    quota_user_tokens: int = 2_000_000
    quota_global_tokens: int = 50_000_000
    quota_user_vision_requests: int = 200
    quota_global_vision_requests: int = 5_000
    quota_user_audio_seconds: int = 3_600
    quota_global_audio_seconds: int = 36_000
    quota_user_document_pages: int = 1_000
    quota_global_document_pages: int = 20_000
    quota_user_upload_bytes: int = 500_000_000
    quota_global_upload_bytes: int = 10_000_000_000
    quota_global_storage_bytes: int = 20_000_000_000
    quota_stale_reservation_minutes: int = 60

    @property
    def artifact_root(self) -> Path:
        """Where artifact bytes are stored (see ``artifact_store_dir``)."""
        if self.artifact_store_dir:
            return Path(self.artifact_store_dir)
        parents = Path(__file__).resolve().parents
        if len(parents) > 3 and (parents[3] / "apps").is_dir():
            return parents[3] / "var" / "artifacts"
        return Path("/data/artifacts")

    _DEV_JWT_SECRET = "dev-insecure-jwt-secret-change-me"

    @model_validator(mode="after")
    def _apply_mode_defaults(self) -> "Settings":
        """Fill unset deployment flags from DEPLOYMENT_MODE defaults.

        Explicit env vars take precedence; only None flags are filled. Unknown
        modes fall back to ``local`` defaults so the app never starts misconfigured.
        """
        defaults = _MODE_DEFAULTS.get(self.deployment_mode, _MODE_DEFAULTS["local"])
        if self.clickhouse_enabled is None:
            self.clickhouse_enabled = defaults["clickhouse_enabled"]
        if self.worker_enabled is None:
            self.worker_enabled = defaults["worker_enabled"]
        if self.hosted_demo_execution is None:
            self.hosted_demo_execution = defaults["hosted_demo_execution"]
        if self.trace_storage is None:
            self.trace_storage = defaults["trace_storage"]

        # Require a real JWT secret in production; allow a dev default otherwise.
        if not self.jwt_secret_key:
            if self.app_env == "production":
                raise ValueError("JWT_SECRET_KEY is required when APP_ENV=production")
            self.jwt_secret_key = self._DEV_JWT_SECRET
        if self.app_env == "production" and (
            len(self.jwt_secret_key) < 32 or self.jwt_secret_key == self._DEV_JWT_SECRET
        ):
            raise ValueError("JWT_SECRET_KEY must be a random value of at least 32 characters")
        # Access tokens are bearer credentials that cannot be revoked before
        # they expire (revocation acts on the session at refresh time), so
        # their lifetime bounds how long a stolen token works (Phase 27).
        if self.jwt_expires_minutes < 1:
            raise ValueError("JWT_EXPIRES_MINUTES must be at least 1")
        if self.app_env == "production" and self.jwt_expires_minutes > MAX_PRODUCTION_ACCESS_MINUTES:
            raise ValueError(
                f"JWT_EXPIRES_MINUTES={self.jwt_expires_minutes} is too long for production "
                f"(max {MAX_PRODUCTION_ACCESS_MINUTES}); sessions last SESSION_DAYS via refresh tokens"
            )
        if self.jwt_expires_minutes > MAX_PRODUCTION_ACCESS_MINUTES:
            _log.warning("JWT_EXPIRES_MINUTES=%d: access tokens outlive revocation by that long; "
                         "the default is 15 and production allows at most %d",
                         self.jwt_expires_minutes, MAX_PRODUCTION_ACCESS_MINUTES)
        if self.app_env == "production" and not 1 <= self.session_days <= 90:
            raise ValueError("SESSION_DAYS must be between 1 and 90 in production")
        if self.signup_mode not in ("open", "invite", "closed"):
            raise ValueError("SIGNUP_MODE must be open, invite or closed")
        if self.signup_mode == "invite" and not [c for c in self.signup_invite_codes.split(",") if c.strip()]:
            raise ValueError("SIGNUP_MODE=invite needs at least one code in SIGNUP_INVITE_CODES")
        if not self.cookie_path.startswith("/") or not self.cookie_path.rstrip("/").endswith("/auth"):
            raise ValueError("COOKIE_PATH must be an absolute path ending in /auth (e.g. /auth or /api/auth)")
        if self.cookie_samesite not in ("lax", "strict", "none"):
            raise ValueError("COOKIE_SAMESITE must be lax, strict or none")
        if self.cookie_samesite == "none" and self.cookie_secure is False:
            raise ValueError("COOKIE_SAMESITE=none requires secure cookies")
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.cookie_secure if self.cookie_secure is not None else self.app_env == "production"

    @property
    def use_postgres_traces(self) -> bool:
        """True when traces should be read/written via Postgres rather than ClickHouse."""
        return self.trace_storage == "postgres" or not self.clickhouse_enabled

    @property
    def effective_database_url(self) -> str:
        """SQLAlchemy connection URL for PostgreSQL (sync, psycopg2).

        Prefers an explicit DATABASE_URL (production) and normalizes the
        `postgres://` / `postgresql://` schemes that managed providers emit to the
        psycopg2 driver scheme. Falls back to the POSTGRES_* components locally.
        """
        return _normalize_database_url(self.database_url) or (
            f"postgresql+psycopg2://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def cors_origins(self) -> list[str]:
        """Allowed CORS origins: local dev URLs + frontend URL + configured extras."""
        origins = [
            "http://localhost:5173",
            "http://localhost:5174",
            self.frontend_url,
        ]
        origins.extend(
            o.strip() for o in self.backend_cors_origins.split(",") if o.strip()
        )
        # De-duplicate while preserving order.
        seen: set[str] = set()
        return [o for o in origins if o and not (o in seen or seen.add(o))]


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
