"""What models and providers this deployment can use (Phase 34, ``GET /models``).

Reports configuration and reachability, never secrets: a remote provider shows
only whether its key is set. Remote providers are not probed, because a probe
would be a paid API call. The local Ollama server is probed with a short
timeout (its URL is operator configuration, not user input), and the result
is cached briefly so the page can poll it.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Any

from app.config import get_settings

# Ollama answers /api/tags slowly while it loads a model into memory; 1 s
# reported a running Ollama as unreachable and the builder listed no models.
_PROBE_TIMEOUT_S = 3.0
_CACHE_S = 15.0
_FAILURE_CACHE_S = 3.0  # retry a failed probe soon instead of hiding models for 15 s
_cache: dict[str, Any] = {}
_lock = threading.Lock()


def _probe_ollama(base_url: str) -> tuple[bool, list[str], str]:
    url = base_url.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=_PROBE_TIMEOUT_S) as resp:  # noqa: S310 - operator-configured URL
            body = json.loads(resp.read(1_000_000) or b"{}")
    except Exception as exc:  # noqa: BLE001 - any failure means "not reachable"
        return False, [], f"not reachable ({type(exc).__name__})"
    names = sorted(str(m.get("name", "")) for m in body.get("models", []) if isinstance(m, dict) and m.get("name"))
    return True, names, f"{len(names)} model{'s' if len(names) != 1 else ''} installed"


def ollama_status(base_url: str) -> tuple[bool, list[str], str]:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(base_url)
        if hit and now - hit[0] < (_CACHE_S if hit[1][0] else _FAILURE_CACHE_S):
            return hit[1]
    result = _probe_ollama(base_url)
    with _lock:
        _cache[base_url] = (now, result)
    return result


def catalog() -> dict[str, Any]:
    s = get_settings()
    up, installed, detail = ollama_status(s.ollama_base_url)
    roles = {
        "cheap": s.cheap_model_name or None,
        "strong": s.strong_model_name or None,
        "eval": s.default_eval_model_name or None,
        "judge": s.judge_model or None,
    }
    providers = [
        {"name": "ollama", "kind": "local", "configured": True, "available": up, "detail": detail,
         "models": installed},
        {"name": "openai", "kind": "remote", "configured": bool(s.openai_api_key), "available": None,
         "detail": "key set; not probed (paid API)" if s.openai_api_key else "no key (optional)", "models": []},
        {"name": "anthropic", "kind": "remote", "configured": bool(s.anthropic_api_key), "available": None,
         "detail": "key set; not probed (paid API)" if s.anthropic_api_key else "no key (optional)", "models": []},
        {"name": "mock", "kind": "builtin", "configured": True, "available": True,
         "detail": "deterministic; no network, no cost", "models": ["mock-cheap", "mock-strong"]},
    ]
    # A role is usable when the local server has the model, or it targets a remote/mock provider.
    role_status = {
        role: (None if name is None else ("installed" if name in installed else "not installed locally"))
        for role, name in roles.items()
    }
    return {
        "provider_mode": s.model_provider,
        "routing_policy": s.routing_policy,
        "ucb_exploration_weight": s.ucb_exploration_weight,
        "roles": roles,
        "role_status": role_status,
        "providers": providers,
    }


# --- capabilities (Phase 39) ---------------------------------------------------

CAPABILITY_PREFIX = "stagehand:capabilities:"
_STATE_RANK = {"verified": 4, "declared": 3, "simulated": 2, "failed": 1}


def capabilities(redis_client: Any) -> dict[str, Any]:
    """Merge the capability registries that live workers publish.

    A model is available when at least one live worker can reach it. For each
    capability the strongest state any worker reports is shown (verified >
    declared > simulated > failed), with the workers that report it. Nothing
    here is inferred from model names.
    """
    workers: list[dict[str, Any]] = []
    try:
        for key in redis_client.scan_iter(f"{CAPABILITY_PREFIX}*", count=100):
            raw = redis_client.get(key)
            if raw:
                workers.append(json.loads(raw))
    except Exception:  # noqa: BLE001 - report what is available
        pass
    merged: dict[str, dict[str, Any]] = {}
    for w in workers:
        for m in w.get("models") or []:
            cur = merged.setdefault(m["model"], {**m, "capabilities": {}, "workers": [], "available": False})
            cur["workers"].append(w.get("worker_id"))
            cur["available"] = cur["available"] or bool(m.get("available"))
            for cap, state in (m.get("capabilities") or {}).items():
                if _STATE_RANK.get(state, 0) > _STATE_RANK.get(cur["capabilities"].get(cap), 0):
                    cur["capabilities"][cap] = state
            for k in ("input_modalities", "output_modalities", "roles", "notes"):
                cur[k] = sorted(set(cur.get(k) or []) | set(m.get(k) or []))
    models = sorted(merged.values(), key=lambda m: (m.get("kind") != "model", m["model"]))
    return {
        "workers_reporting": len(workers),
        "models": models,
        "states": {
            "verified": "declared by the provider and passed a recorded probe of a real call",
            "declared": "declared by the provider; not probed (eligible for plain text only)",
            "simulated": "deterministic mock provider; answers without reading content",
            "failed": "a probe ran and failed; never selected",
        },
    }
