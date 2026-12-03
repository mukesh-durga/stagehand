"""Process-wide provider concurrency limits and rate-limit cooldowns.

* A bounded semaphore per provider kind caps simultaneous calls from this
  worker process (local inference especially: Ollama on a laptop serves very
  few concurrent generations efficiently).
* When a provider returns HTTP 429, a shared cooldown makes every thread in the
  process wait out the Retry-After window instead of hammering the provider.
"""

from __future__ import annotations

import threading
import time

from worker.ai.providers.base import ProviderBusyError
from worker.config import get_settings

_lock = threading.Lock()
_semaphores: dict[str, threading.BoundedSemaphore] = {}
_cooldown_until: dict[str, float] = {}


def _limit_for(kind: str) -> int:
    s = get_settings()
    return {
        "ollama": s.ollama_max_concurrency,
        # Heavy local work: a vision model, whisper.cpp, Tesseract (Phase 41-43).
        "ollama-vision": s.vision_max_concurrency,
        "whisper": s.whisper_max_concurrency,
        "ocr": s.ocr_max_concurrency,
        "pdf": s.ocr_max_concurrency,  # PDFium child processes (render, text)
        "openai": s.openai_max_concurrency,
    }.get(kind, s.default_provider_max_concurrency)


def _semaphore(kind: str) -> threading.BoundedSemaphore:
    with _lock:
        sem = _semaphores.get(kind)
        if sem is None:
            sem = threading.BoundedSemaphore(max(1, _limit_for(kind)))
            _semaphores[kind] = sem
        return sem


def note_rate_limited(kind: str, retry_after_s: float | None) -> None:
    if not retry_after_s:
        return
    with _lock:
        _cooldown_until[kind] = max(
            _cooldown_until.get(kind, 0.0), time.monotonic() + float(retry_after_s)
        )


class provider_slot:
    """Context manager: wait out any cooldown, then hold a concurrency slot."""

    def __init__(self, kind: str, timeout_s: float) -> None:
        self.kind = kind
        self.timeout_s = timeout_s
        self._sem = _semaphore(kind)

    def __enter__(self) -> provider_slot:
        deadline = time.monotonic() + self.timeout_s
        with _lock:
            wait = _cooldown_until.get(self.kind, 0.0) - time.monotonic()
        if wait > 0:
            time.sleep(min(wait, max(0.0, deadline - time.monotonic())))
        if not self._sem.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise ProviderBusyError(f"{self.kind}: no free provider slot within {self.timeout_s:.1f}s")
        return self

    def __exit__(self, *exc: object) -> None:
        self._sem.release()


def reset_for_tests() -> None:
    with _lock:
        _semaphores.clear()
        _cooldown_until.clear()
