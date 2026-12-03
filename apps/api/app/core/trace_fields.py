"""Which trace metadata a tenant may see (Phase 20).

Traces are built by the worker for debugging and include infrastructure
details. Owners get an allowlist:
- OWNER_VISIBLE keys are served as-is;
- OPAQUE_ID keys (worker ids are ``host:pid:random``) are reduced to their
  random suffix;
- anything else, including keys added later and not yet classified, is
  dropped.
Admins see everything. This copy is pinned to ``infra/trace_fields.json``
(tests/test_auth_sessions.py), and the worker test session fails on any
emitted key that file does not classify.
"""

from __future__ import annotations

from typing import Any

OWNER_VISIBLE: frozenset[str] = frozenset({
    "agent_call",
    "arms",
    "artifact_id",
    "attempt",
    "audio_seconds",
    "available",
    "budget",
    "cache_hit",
    "cache_hits",
    "call_index",
    "call_indices",
    "candidate_models",
    "capability_state",
    "capability_states",
    "checkpoint_attempts",
    "chunk_count",
    "chunks_scanned",
    "completed_checkpoints",
    "cost_source",
    "decision",
    "default_used",
    "eligible_models",
    "embed_ms",
    "engine",
    "evaluations",
    "excluded_models",
    "exploration_weight",
    "fallback",
    "fallback_model",
    "fencing_token",
    "filename",
    "forced",
    "from_model",
    "from_resource",
    "idempotency",
    "image_sources",
    "image_tokens_estimate",
    "images",
    "input_changed",
    "input_modalities",
    "input_summary",
    "iteration",
    "kind",
    "language",
    "limit",
    "max_image_side",
    "max_retries",
    "media_type",
    "metadata",
    "methods",
    "mode",
    "model_policy",
    "next_delay_ms",
    "node_type",
    "output_summary",
    "output_type",
    "page_count",
    "pages_read",
    "pages_without_text",
    "pending",
    "pinned_model",
    "policy",
    "policy_params",
    "processing_ms",
    "prompt_summary",
    "provider_connection_id",
    "provider_kind",
    "reason",
    "receipt_id",
    "receipt_reused",
    "requested",
    "required_capabilities",
    "reserved_cost_usd",
    "reserved_tokens",
    "resource_mode",
    "result_count",
    "result_summary",
    "route_key",
    "scan_capped",
    "scope",
    "segment_count",
    "selected",
    "selected_model",
    "selected_provider",
    "selected_resource",
    "seq",
    "sha256",
    "side_effect",
    "size_bytes",
    "speech_end_ms",
    "suppressed",
    "termination_reason",
    "tool_calls",
    "tool_requests",
    "tools",
    "tools_offered",
    "top_score",
    "truncated",
    "ucb_scores",
    "usage_source",
})
OPAQUE_ID: frozenset[str] = frozenset({"completed_by", "worker_id"})


def opaque(value: Any) -> Any:
    return value.split(":")[-1] if isinstance(value, str) else value


def for_viewer(metadata: dict[str, Any] | None, *, admin: bool) -> dict[str, Any]:
    meta = dict(metadata or {})
    if admin:
        return meta
    out = {k: v for k, v in meta.items() if k in OWNER_VISIBLE}
    out.update({k: opaque(meta[k]) for k in OPAQUE_ID if k in meta})
    return out
