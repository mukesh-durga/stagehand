"""Worker configuration loaded from the repo-root .env (shared with the API)."""

from functools import lru_cache
from pathlib import Path

from typing import Any

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# apps/worker/worker/config.py -> parents[3] == repo root.
def _env_files() -> tuple[str, ...]:
    """Repo-root .env in the monorepo (config.py -> parents[3]); in the Docker
    image the app lives at /app, where that parent does not exist, so only the
    working-directory .env (and real environment variables) apply."""
    parents = Path(__file__).resolve().parents
    files = [str(parents[3] / ".env")] if len(parents) > 3 else []
    return (*files, ".env")


def _normalize_database_url(url: str) -> str:
    """Normalize a managed-provider Postgres URL to the psycopg2 driver scheme."""
    if not url:
        return ""
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://") :]
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_env_files(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Deployment mode — when DEPLOYMENT_MODE=hosted_demo, ClickHouse is disabled
    # and the worker is not expected to run (the API executes short demo runs).
    deployment_mode: str = "local"  # "local" | "hosted_demo"
    # "production" turns on worker/production_guard.py at start-up.
    app_env: str = "development"
    clickhouse_enabled: bool = True
    trace_storage: str = "clickhouse"  # "clickhouse" | "postgres"

    # PostgreSQL (same database as the API)
    # In production set DATABASE_URL; locally it is built from the components below.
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

    # Run limits / defaults
    default_max_cost_usd: float = 0.50
    default_max_steps: int = 25
    default_max_runtime_seconds: int = 120
    # Optional per-run token ceiling (input + output across all model calls).
    default_max_tokens: int | None = None
    # Emit a budget_warning trace event once utilization crosses this ratio.
    budget_warn_ratio: float = 0.8

    @field_validator("default_max_tokens", mode="before")
    @classmethod
    def _blank_is_unset(cls, v: object) -> object:
        return None if v == "" else v

    @field_validator("clickhouse_enabled", "trace_storage", mode="before")
    @classmethod
    def _blank_is_default(cls, v: object, info: Any) -> object:
        # .env.example leaves these blank (the API reads blank as "mode
        # default"); for the worker that is its field default.
        return cls.model_fields[info.field_name].default if v == "" else v

    @model_validator(mode="after")
    def _check_timing(self) -> "Settings":
        """Fail fast on settings that would break lease/queue correctness."""
        problems = []
        if self.heartbeat_interval_seconds * 2 >= self.lease_ttl_seconds:
            problems.append("HEARTBEAT_INTERVAL_SECONDS must be < LEASE_TTL_SECONDS / 2")
        if 0 < self.visibility_timeout_ms <= self.heartbeat_interval_seconds * 1000:
            problems.append("VISIBILITY_TIMEOUT_MS must exceed HEARTBEAT_INTERVAL_SECONDS")
        if self.max_deliveries < 1:
            problems.append("MAX_DELIVERIES must be >= 1")
        # A plugin provider (STAGEHAND_PLUGINS) registers later; get_provider
        # rejects it at start-up if no plugin installed it. Without plugins an
        # unknown name fails here, immediately.
        builtin = ("auto", "mock", "ollama", "openai")
        if self.model_provider not in builtin and not (
                self.stagehand_plugins and self.model_provider.replace("_", "").isalnum()):
            problems.append("MODEL_PROVIDER must be auto|mock|ollama|openai, or a provider from STAGEHAND_PLUGINS")
        if self.model_provider == "openai" and not self.openai_api_key:
            problems.append("MODEL_PROVIDER=openai requires OPENAI_API_KEY")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    # Durable queue + leases (runtime upgrade phase 2). See docs/durable-execution.md.
    run_stream_key: str = "stream:workflow_runs"
    run_consumer_group: str = "stagehand-workers"
    # Queue lanes (Phase 28, worker/lanes.py). Must match the API.
    run_lanes_enabled: bool = True
    long_run_threshold_seconds: float = 2.0
    # Short-first with aging: a long run jumps the standard backlog once it has
    # waited this long, while this worker runs fewer than long_lane_slots of them.
    long_lane_max_wait_seconds: float = 10.0
    long_lane_slots: int = 1
    lease_ttl_seconds: float = 30.0
    heartbeat_interval_seconds: float = 10.0
    # A pending message idle this long is reclaimed (must exceed heartbeat interval).
    visibility_timeout_ms: int = 45000
    reclaim_interval_seconds: float = 10.0
    max_deliveries: int = 5
    # Outbox sweeper: dispatch queued runs whose XADD may have been lost.
    dispatch_grace_seconds: float = 10.0
    redispatch_after_seconds: float = 300.0
    orphan_grace_seconds: float = 5.0
    sweep_interval_seconds: float = 15.0
    shutdown_grace_seconds: float = 20.0

    # Scheduling and back-pressure (runtime upgrade phase 4).
    default_run_concurrency: int = 4  # parallel branches per run
    worker_max_concurrent_nodes: int = 16  # node threads across all runs in a process
    worker_max_concurrent_runs: int = 1  # runs executed at once by one worker process
    max_retries_per_run: int = 20  # run-wide retry budget
    default_provider_max_concurrency: int = 64
    openai_max_concurrency: int = 8
    ollama_max_concurrency: int = 2
    # Phase 58, Stagehand-side controls for small CPU-only hosts (none of them
    # change the Ollama server's own configuration):
    # - context window requested per call (0 = the model's default). Smaller
    #   windows use less memory and make CPU prompt processing faster.
    ollama_num_ctx: int = 0
    # - how long Ollama keeps a text model loaded after a call ("" = server
    #   default). "0" unloads at once: least memory, slowest next call.
    ollama_keep_alive: str = ""
    # - hard cap on generated tokens per call, whatever a step asks (0 = none).
    max_output_tokens: int = 0
    # - do not start new runs while the host has less memory available than
    #   this (Linux /proc/meminfo; 0 = off). Running runs are not affected.
    min_available_memory_mb: int = 0

    # Model provider: "auto" (OpenAI if OPENAI_API_KEY is set, else mock),
    # "mock", "ollama" (local, free) or "openai".
    model_provider: str = "auto"
    # Production refuses a provider that resolves to the deterministic mock
    # unless this is set (a demo deployment); see worker/production_guard.py.
    allow_mock_inference: bool = False
    ollama_base_url: str = "http://localhost:11434"
    ollama_timeout_s: float = 120.0

    # Observability (runtime upgrade phase 9).
    worker_metrics_port: int = 0  # 0 = no /metrics HTTP server
    trace_batch_size: int = 100
    trace_flush_interval_ms: int = 500
    # Without ClickHouse, persist traces to Postgres (trace_events_pg) so the API,
    # diff, evals and routing feedback still see them.
    trace_pg_fallback: bool = True
    # Phase 59: when a ClickHouse insert fails, write the batch to Postgres
    # trace_event_spill (drained back later) instead of dropping it.
    trace_spill_enabled: bool = True
    # Days of trace history to keep (ClickHouse TTL; 0 = keep everything).
    trace_retention_days: int = 0
    trace_retry_buffer_events: int = 20_000
    trace_spill_drain_interval_s: float = 30.0
    # Connectors (Phase 25): JSON file of configured connections, plugin
    # modules to import, and the clock-skew margin added to an attempt's
    # deadline before a lookup is trusted (docs/integrations.md).
    integrations_file: str = ""
    stagehand_plugins: str = ""
    integration_clock_skew_ms: int = 1000
    # Lifetime of a run's live event list after it ends (see trace_sinks).
    live_events_ttl_seconds: int = 15 * 60
    worker_registry_ttl_seconds: int = 30
    dlq_max_len: int = 10_000
    # SQLAlchemy pool: each concurrent run uses a session, plus heartbeats,
    # the trace sink and the sweeper (see docs/performance.md for sizing).
    db_pool_size: int = 10
    # Bound every row-lock wait (audit S-DX-2): a fenced write or heartbeat
    # blocked behind a stuck transaction fails instead of hanging past the
    # lease TTL and letting a takeover race a healthy owner.
    db_lock_timeout_ms: int = 10_000
    db_max_overflow: int = 10

    # Mock provider workload shaping (benchmarks / demos; no effect on real providers).
    mock_latency_ms: int = 0
    mock_latency_jitter_ms: int = 0
    mock_failure_rate: float = 0.0  # transient ModelProviderError probability
    mock_rate_limit_rate: float = 0.0  # simulated HTTP 429 probability
    mock_seed: int = 7

    # AI providers / models (optional; mock provider is used when keys are absent)
    openai_api_key: str = ""
    # Audit Q-12: with hosted quotas on (a shared, free deployment), a platform
    # OpenAI key would put free users' calls on the owner's bill. The worker
    # refuses to start in that configuration unless this is set explicitly.
    allow_platform_paid_inference: bool = False
    anthropic_api_key: str = ""
    cheap_model_name: str = ""
    strong_model_name: str = ""
    default_eval_model_name: str = ""

    # Adaptive model routing (docs/routing.md)
    ucb_exploration_weight: float = 0.5  # Phase 18: 0.5 beat 1.0 in every simulated scenario and in replay (docs/routing.md)
    routing_policy: str = "ucb1"  # default for adaptive steps without routingPolicy.type
    routing_pending_ttl_s: float = 900.0  # a decision awaiting its reward longer than this stops counting as pending
    routing_unavailable_cooldown_s: float = 60.0  # skip a model this long after it reported unavailable
    # Reward normalization; the API reads the same variables.
    reward_latency_ref_ms: float = 8000.0
    reward_token_ref: float = 1000.0
    reward_cost_ref_usd: float = 0.01

    # Billing mode (the worker only reads this; the API owns billing endpoints).
    billing_mode: str = "mock"

    # Multimodal (Phases 39–46, docs/multimodal). The artifact store is shared
    # with the API (same layout); empty = <repo>/var/artifacts locally.
    artifact_store_dir: str = ""
    # Vision-language models the router may use (comma-separated, in order of
    # preference). Each must also pass its capability probe to be eligible.
    vision_model_names: str = "qwen2.5vl:3b"
    # How long Ollama keeps a vision model loaded after a call (memory on a laptop).
    vision_keep_alive: str = "2m"
    vision_max_image_side: int = 1280
    vision_timeout_ms: int = 180_000
    embedding_model_name: str = "nomic-embed-text"
    embedding_batch_size: int = 16
    retrieval_max_chunks_scanned: int = 20_000
    whisper_cli: str = "whisper-cli"
    whisper_model_path: str = ""  # empty = <repo>/var/models/whisper/ggml-base.bin
    whisper_threads: int = 4
    tesseract_cmd: str = "tesseract"
    ocr_dpi: int = 200
    # Longest side of a page rendered for OCR (audit M-1); 4000 px keeps a
    # letter page at full 200 dpi.
    ocr_max_side: int = 4000
    # Address-space cap for the PDF and OCR child processes (Linux).
    processor_memory_limit_mb: int = 1536
    document_max_pages: int = 30
    document_max_text_chars: int = 60_000
    # Heavy local processors: at most this many at once per worker process.
    vision_max_concurrency: int = 1
    whisper_max_concurrency: int = 1
    ocr_max_concurrency: int = 2
    processor_timeout_s: float = 300.0
    capability_refresh_seconds: float = 60.0

    # --- Bring-your-own-key providers (Phase 45a) ---------------------------
    # X25519 private key (base64) that opens stored provider credentials. Only
    # workers hold it; the API has the public half. PREVIOUS opens rows sealed
    # before a key rotation.
    credential_private_key: str = ""
    credential_private_key_previous: str = ""
    provider_task_queue_key: str = "stagehand:provider_tasks"
    byok_timeout_s: float = 60.0
    byok_allow_loopback_endpoints: bool = False
    byok_compatible_allowed_hosts: str = ""
    # Price per 1K tokens (input, output) for BYOK models with no published
    # price in worker.ai.pricing: deliberately high so budgets and spend limits
    # err on the safe side. Estimates only; the provider's bill is authoritative.
    byok_default_price_per_1k: str = "0.015,0.075"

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
        if self.artifact_store_dir:
            return Path(self.artifact_store_dir)
        parents = Path(__file__).resolve().parents
        if len(parents) > 3 and (parents[3] / "apps").is_dir():
            return parents[3] / "var" / "artifacts"
        return Path("/data/artifacts")

    @property
    def whisper_model(self) -> Path:
        if self.whisper_model_path:
            return Path(self.whisper_model_path)
        parents = Path(__file__).resolve().parents
        root = parents[3] if len(parents) > 3 and (parents[3] / "apps").is_dir() else Path("/data")
        return root / "var" / "models" / "whisper" / "ggml-base.bin"

    @property
    def vision_models(self) -> list[str]:
        return [m.strip() for m in self.vision_model_names.split(",") if m.strip()]

    @property
    def effective_database_url(self) -> str:
        """Prefer DATABASE_URL (production); fall back to POSTGRES_* (local)."""
        return _normalize_database_url(self.database_url) or (
            f"postgresql+psycopg2://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def check_free_tier_safety(s: Settings) -> list[str]:
    """Configuration problems that would make free hosted usage cost the
    platform owner money or bypass hosted quotas. Returns warnings; raises
    RuntimeError for the paid-inference case (audit Q-12)."""
    warnings: list[str] = []
    if not s.quota_enabled:
        return warnings
    paid = s.model_provider == "openai" or (s.model_provider == "auto" and bool(s.openai_api_key))
    if paid and not s.allow_platform_paid_inference:
        raise RuntimeError(
            "QUOTA_ENABLED=true (a shared free deployment) with a platform OpenAI key: free users' calls would be "
            "billed to the platform. Use MODEL_PROVIDER=ollama, remove OPENAI_API_KEY, or set "
            "ALLOW_PLATFORM_PAID_INFERENCE=true if the owner has decided to pay for them.")
    if s.byok_allow_loopback_endpoints:
        warnings.append("BYOK_ALLOW_LOOPBACK_ENDPOINTS=true on a shared deployment lets users point a personal "
                        "provider at this server's own Ollama, outside the hosted quotas")
    return warnings
