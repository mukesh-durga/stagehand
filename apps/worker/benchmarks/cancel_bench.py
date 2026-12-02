"""Does cancelling a model call free the local model server? (Phase 17)

Real Ollama. For each repetition:

1. ``full``: a long generation (``num_predict`` tokens) runs to completion,
   giving the cost of letting a call run.
2. ``abandon`` (pre-Phase-17 behaviour): the call is cancelled after
   ``--cancel-after`` seconds by giving up on it, so its thread keeps waiting.
   A 1-token probe request is then sent.
3. ``abort`` (Phase 17): the same cancellation goes through RetryManager's
   cancel_event, which closes the connection. The same probe is sent.

Ollama runs one request at a time here (OLLAMA_NUM_PARALLEL=1). The probe's
latency therefore shows whether the server was still generating for the
cancelled call.

Usage (from apps/worker, with ``ollama serve`` running):
  .venv/bin/python -m benchmarks.cancel_bench --model qwen2.5:0.5b --reps 3
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from worker.ai.providers.ollama_provider import OllamaProvider
from worker.config import get_settings
from worker.engine.retry_manager import OperationCancelledError, RetryManager, RetryPolicy

RESULTS = Path(__file__).resolve().parent / "results"
PROMPT = [{"role": "user", "content": "Write a very long story about a lighthouse keeper, at least 2000 words."}]


def _long(provider: OllamaProvider, model: str, n: int) -> None:
    provider.generate(model=model, messages=PROMPT, temperature=0, max_tokens=n, seed=1)


def _probe(provider: OllamaProvider, model: str) -> float:
    start = time.monotonic()
    provider.generate(model=model, messages=[{"role": "user", "content": "hi"}], max_tokens=1)
    return time.monotonic() - start


def run(model: str, reps: int, n: int, cancel_after: float, base_url: str) -> dict:
    provider = OllamaProvider(base_url, timeout_s=600)
    _probe(provider, model)  # load the model
    rows = []
    for rep in range(reps):
        idle_probe = _probe(provider, model)

        start = time.monotonic()
        _long(provider, model, n)
        full_s = time.monotonic() - start

        # abandon: start the call in a thread nobody waits for (old behaviour)
        t = threading.Thread(target=_long, args=(provider, model, n), daemon=True)
        t.start()
        time.sleep(cancel_after)
        abandon_probe = _probe(provider, model)
        t.join()  # let it finish before the next measurement

        # abort: cancel through RetryManager (Phase 17)
        cancel = threading.Event()
        rm = RetryManager(RetryPolicy(max_retries=0, timeout_ms=600_000), cancel_event=cancel)
        threading.Timer(cancel_after, cancel.set).start()
        start = time.monotonic()
        try:
            rm.run(lambda: _long(provider, model, n))
        except OperationCancelledError:
            pass
        stop_s = time.monotonic() - start - cancel_after
        abort_probe = _probe(provider, model)

        row = {"rep": rep, "idle_probe_s": round(idle_probe, 3), "full_generation_s": round(full_s, 2),
               "abandon_probe_s": round(abandon_probe, 2), "abort_stop_s": round(stop_s, 3),
               "abort_probe_s": round(abort_probe, 3)}
        rows.append(row)
        print(json.dumps(row), flush=True)

    def med(k: str) -> float:
        return round(statistics.median(r[k] for r in rows), 3)

    return {
        "benchmark": "cancel_bench", "model": model, "num_predict": n, "cancel_after_s": cancel_after,
        "reps": reps, "ollama_num_parallel": "1 (server setting)",
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "median": {k: med(k) for k in ("idle_probe_s", "full_generation_s", "abandon_probe_s",
                                       "abort_stop_s", "abort_probe_s")},
        "rows": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5:0.5b")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--num-predict", type=int, default=1500)
    ap.add_argument("--cancel-after", type=float, default=1.5)
    ap.add_argument("--base-url", default=get_settings().ollama_base_url)
    args = ap.parse_args()
    out = run(args.model, args.reps, args.num_predict, args.cancel_after, args.base_url)
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"cancel-{args.model.replace(':', '_')}-{datetime.now(timezone.utc):%Y%m%d}.json"
    path.write_text(json.dumps(out, indent=2))
    print(json.dumps(out["median"]))
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
