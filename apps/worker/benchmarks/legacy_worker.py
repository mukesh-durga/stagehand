"""Launch the PRE-UPGRADE worker (commit 591f9d1, BLPOP queue, sequential engine).

Used only as the "before" baseline in infra_bench.py. The legacy mock provider
had no latency, so the same latency distribution as the current mock provider
(MOCK_LATENCY_MS ± MOCK_LATENCY_JITTER_MS, seeded per process) is injected by
wrapping its ``generate``. Nothing else about the legacy engine is changed.

Usage: python legacy_worker.py <path-to-extracted-legacy apps/worker>
"""

from __future__ import annotations

import os
import random
import sys
import time

legacy_root = sys.argv[1]
sys.path.insert(0, legacy_root)

import worker  # noqa: E402

if not os.path.abspath(worker.__file__).startswith(os.path.abspath(legacy_root)):
    raise SystemExit(f"refusing to run: imported {worker.__file__}, not the legacy tree")

from worker.ai.providers import mock_provider  # noqa: E402

_rng = random.Random(int(os.environ.get("MOCK_SEED", "7")) * 100_003 + os.getpid())
_lat = int(os.environ.get("MOCK_LATENCY_MS", "0"))
_jit = int(os.environ.get("MOCK_LATENCY_JITTER_MS", "0"))
_orig = mock_provider.MockModelProvider.generate


def _generate(self, **kw):  # type: ignore[no-untyped-def]
    delay = _lat + (int((_rng.random() * 2 - 1) * _jit) if _jit else 0)
    if delay > 0:
        time.sleep(delay / 1000)
    return _orig(self, **kw)


mock_provider.MockModelProvider.generate = _generate  # type: ignore[method-assign]

from worker.consumer import run_worker_loop  # noqa: E402

if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.WARNING)
    try:
        run_worker_loop(block_timeout=1)
    except KeyboardInterrupt:
        pass
