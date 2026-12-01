"""Admission-control benchmark: queue saturation against a REAL API process.

Starts uvicorn with a small capacity (MAX_INFLIGHT_RUNS), fires many concurrent
POST /workflows/{id}/run requests with no worker consuming, and verifies:

* admitted runs never exceed capacity (atomic admission under concurrency),
* refused requests get HTTP 429 with Retry-After and a structured body,
* request latency for admitted vs refused requests.

Usage (from apps/api):
  .venv/bin/python benchmarks/admission_bench.py --capacity 20 --requests 80 --threads 40
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _req(method: str, url: str, body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read() or b"null"), time.perf_counter() - t0
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, dict(e.headers), json.loads(raw or b"null"), time.perf_counter() - t0


def _token(base: str) -> str | None:
    """Sign up a throwaway benchmark user if the API requires auth."""
    email = f"bench-{uuid.uuid4().hex[:8]}@example.com"
    status, _, body, _ = _req("POST", f"{base}/auth/signup",
                              {"name": "bench", "email": email, "password": "bench-password-123"})
    return body.get("access_token") if status in (200, 201) and isinstance(body, dict) else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--capacity", type=int, default=20)
    ap.add_argument("--requests", type=int, default=80)
    ap.add_argument("--threads", type=int, default=40)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    port = _free_port()
    env = dict(os.environ)
    env.update({
        "MAX_INFLIGHT_RUNS": str(args.capacity),
        "MAX_ACTIVE_RUNS_PER_WORKFLOW": str(args.capacity),
        "ADMISSION_RETRY_AFTER_SECONDS": "5",
        "RUN_STREAM_KEY": f"bench:admission:{uuid.uuid4().hex[:8]}",
        "RATE_LIMIT_ENABLED": "false",  # measure admission control, not request rate limits
    })
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=str(API_ROOT), env=env,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                if _req("GET", f"{base}/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)
        token = _token(base)
        graph = {
            "nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
                      {"id": "out", "type": "output", "position": {"x": 1, "y": 0}, "config": {}}],
            "edges": [{"id": "e", "source": "in", "target": "out"}],
        }
        status, _, wf, _ = _req("POST", f"{base}/workflows", {"name": "admission-bench", "graph": graph}, token)
        assert status == 201, (status, wf)

        results: list[tuple[int, dict, dict, float]] = []
        lock = threading.Lock()
        barrier = threading.Barrier(args.threads)
        per_thread = args.requests // args.threads

        def fire() -> None:
            barrier.wait()
            for _ in range(per_thread):
                r = _req("POST", f"{base}/workflows/{wf['id']}/run", {"input": {}}, token)
                with lock:
                    results.append(r)

        threads = [threading.Thread(target=fire) for _ in range(args.threads)]
        t0 = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        wall = time.perf_counter() - t0

        admitted = [r for r in results if r[0] == 201]
        refused = [r for r in results if r[0] == 429]
        other = [r[0] for r in results if r[0] not in (201, 429)]
        report = {
            "capacity": args.capacity,
            "requests": len(results),
            "concurrency": args.threads,
            "admitted": len(admitted),
            "refused_429": len(refused),
            "other_statuses": other,
            "over_admitted": max(0, len(admitted) - args.capacity),
            # Header names are case-insensitive (uvicorn sends them lowercase).
        "retry_after_header_present": all(
            any(k.lower() == "retry-after" for k in r[1]) for r in refused
        ),
            "body_has_retry_guidance": all(
                isinstance(r[2], dict) and r[2].get("detail", {}).get("retry_after_seconds") == 5
                for r in refused
            ),
            "latency_ms_admitted_p50": round(statistics.median([r[3] for r in admitted]) * 1000, 1) if admitted else None,
            "latency_ms_refused_p50": round(statistics.median([r[3] for r in refused]) * 1000, 1) if refused else None,
            "wall_s": round(wall, 3),
        }
        print(json.dumps(report, indent=2))
        if args.out:
            Path(args.out).write_text(json.dumps(report, indent=2) + "\n")
        _req("DELETE", f"{base}/workflows/{wf['id']}", None, token)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        try:
            import redis

            from app.config import get_settings

            redis.Redis.from_url(get_settings().redis_url).delete(env["RUN_STREAM_KEY"])
        except Exception:  # noqa: BLE001 - best-effort cleanup
            pass


if __name__ == "__main__":
    main()
