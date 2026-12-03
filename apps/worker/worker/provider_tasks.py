"""Credential tasks from the API: connectivity test and model discovery (Phase 45a).

The API cannot open stored keys, so it queues ``{"op", "credential_id",
"owner_id", ...}`` on ``PROVIDER_TASK_QUEUE_KEY`` (ids only). A worker thread
pops a task, opens the credential (owner and status re-checked), talks to the
provider, and writes the result onto the credential row.

* ``test``: list the provider's models. No generation, so no tokens are billed.
* ``discover``: list models; for up to three models the user named (and
  explicitly accepted provider charges for), run tiny probes (text,
  structured output, one image) through the user's key. Only a passed probe
  marks a capability ``verified`` for that credential; anything the provider
  merely lists stays ``declared``.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from worker.config import get_settings

logger = logging.getLogger(__name__)

# Reasoning models (OpenAI o-series/GPT-5) and Gemini 2.5 "thinking" count
# hidden reasoning against the output limit, so a tiny limit returns empty text
# and the probe wrongly fails (audit B-8). Answers stay short; this is a cap.
PROBE_MAX_TOKENS = 256


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _save(credential_id: str, owner_id: str, **fields: Any) -> None:
    from worker import artifacts
    from worker.models import ProviderCredential

    with artifacts.session_factory() as db:
        row = db.get(ProviderCredential, uuid.UUID(credential_id))
        if row is None or str(row.owner_id) != owner_id:
            return
        for k, v in fields.items():
            setattr(row, k, v)
        row.updated_at = _now()


def _probe(provider: Any, model: str) -> dict[str, Any]:
    from worker.ai.content import encode_image
    from worker.media import samples

    results: dict[str, Any] = {}

    def run(name: str, fn: Any) -> None:
        start = time.monotonic()
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a failed call is a failed probe
            ok, detail = False, f"{type(exc).__name__}: {str(exc)[:160]}"
        results[name] = {"passed": bool(ok), "detail": str(detail)[:160],
                         "latency_ms": int((time.monotonic() - start) * 1000)}

    def text() -> tuple[bool, str]:
        t = provider.generate(model=model, messages=[{"role": "user", "content": "Reply with exactly: READY"}],
                              temperature=0.0, max_tokens=PROBE_MAX_TOKENS).text
        return "READY" in t.upper(), t[:60]

    def structured() -> tuple[bool, str]:
        t = provider.generate(model=model, messages=[{"role": "user", "content":
                              'What is 17 + 25? Answer as JSON like {"sum": 0}.'}],
                              temperature=0.0, max_tokens=PROBE_MAX_TOKENS, format="json").text
        start, end = t.find("{"), t.rfind("}")
        return json.loads(t[start:end + 1]).get("sum") == 42, t[:60]

    def image() -> tuple[bool, str]:
        png = encode_image(samples.text_image(["CODE 7391"], header=("ALERT", (200, 40, 40))), 640)
        t = provider.generate(model=model, messages=[{"role": "user", "content": [
            {"type": "text", "text": "What number follows the word CODE? Reply with the number only."},
            {"type": "image", "artifact_id": "probe"}]}], temperature=0.0, max_tokens=PROBE_MAX_TOKENS,
            image_loader=lambda part: png).text
        return "7391" in t, t[:60]

    run("text_generation", text)
    run("structured_output", structured)
    run("image_understanding", image)
    return results


def handle(task: dict[str, Any]) -> dict[str, Any]:
    from worker.ai.providers import byok

    cid, owner, op = str(task.get("credential_id")), str(task.get("owner_id")), task.get("op")
    start = time.monotonic()
    try:
        provider = byok.provider_for(cid, owner)
        models = provider.list_models()
    except Exception as exc:  # noqa: BLE001 - every failure is reported on the credential
        detail = str(exc)[:300]
        _save(cid, owner, last_test_at=_now(), last_test_status="failed", last_test_detail=detail,
              last_test_latency_ms=int((time.monotonic() - start) * 1000))
        return {"ok": False, "detail": detail}
    latency = int((time.monotonic() - start) * 1000)
    detail = f"Connected: {len(models)} models visible to this key."
    fields: dict[str, Any] = {"last_test_at": _now(), "last_test_status": "ok", "last_test_detail": detail,
                              "last_test_latency_ms": latency}
    if op == "discover":
        probes = {}
        wanted = [str(m) for m in (task.get("params") or {}).get("probe_models") or []][:3]
        for model in wanted:
            probes[model] = {"probed_at": _now().isoformat(timespec="seconds"), "results": _probe(provider, model)}
        fields["models_json"] = {"discovered_at": _now().isoformat(timespec="seconds"), "models": models[:300],
                                 "probes": probes,
                                 "note": "Listed models are 'declared'; only a passed probe is 'verified'."}
    _save(cid, owner, **fields)
    return {"ok": True, "detail": detail}


class ProviderTaskLoop:
    """Daemon thread that serves credential tasks until ``stop`` is set."""

    def __init__(self, redis_client: Any, stop: threading.Event) -> None:
        self.redis, self.stop = redis_client, stop
        self.thread = threading.Thread(target=self._loop, name="provider-tasks", daemon=True)

    def start(self) -> ProviderTaskLoop:
        self.thread.start()
        return self

    def _loop(self) -> None:
        key = get_settings().provider_task_queue_key
        while not self.stop.is_set():
            try:
                item = self.redis.brpop(key, timeout=2)
            except Exception as exc:  # noqa: BLE001 - Redis hiccup: back off and retry
                logger.warning("provider task queue unavailable (%s)", type(exc).__name__)
                self.stop.wait(2)
                continue
            if not item:
                continue
            try:
                task = json.loads(item[1])
                result = handle(task)
                logger.info("provider task %s %s: %s", task.get("op"), task.get("task_id"),
                            "ok" if result["ok"] else "failed")
            except Exception:  # noqa: BLE001 - never let one task stop the loop
                logger.exception("provider task failed")
