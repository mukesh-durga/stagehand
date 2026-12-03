"""Run the multimodal reference workflows end to end and record what happened (Phase 48).

Real API process + a real worker process on an isolated stream, local models
only (Ollama, whisper.cpp, Tesseract). Inputs: ``demos/media`` (synthetic).

Scenarios:
  A  document review: three invoices (full text, missing PO, scanned)
  B  visual incident triage: alert screenshot + runbook PDF
  C  audio support: an urgent and a routine call
  D  cross-modal briefing: contract + status screenshot + call, in parallel
  E  personal key (BYOK) through Ollama's OpenAI-compatible API: add a
     credential, worker-side connectivity test, then a run in resource mode
     ``auto`` whose hosted-model quota is set to zero, so the step moves to
     the user's own key (traced as resource_switched).

Usage (from apps/worker; infra and Ollama up):
  .venv/bin/python demos/run_multimodal_workflows.py [--only A B C D E]
Writes demos/results/multimodal_runs.json.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

WORKER_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = WORKER_ROOT.parent / "api"
MEDIA = Path(__file__).resolve().parent / "media"
RESULTS = Path(__file__).resolve().parent / "results"
sys.path.insert(0, str(API_ROOT))


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Api:
    def __init__(self, base: str) -> None:
        self.base, self.token = base, None

    def _send(self, method: str, path: str, data: bytes | None, ctype: str | None) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def __call__(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        return self._send(method, path, json.dumps(body).encode() if body is not None else None,
                          "application/json" if body is not None else None)

    def upload(self, name: str) -> dict[str, Any]:
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n").encode() + (MEDIA / name).read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        status, art = self._send("POST", "/artifacts", body, f"multipart/form-data; boundary={boundary}")
        assert status == 201, (name, status, art)
        return art

    def wait(self, run_id: str, timeout: float = 900) -> dict[str, Any]:
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            _, run = self("GET", f"/runs/{run_id}")
            if run["status"] not in ("queued", "running"):
                return run
            time.sleep(0.5)
        return run


def clone(api: Api, slug: str) -> str:
    status, wf = api("POST", f"/templates/{slug}/clone", {})
    assert status == 201, (slug, status, wf)
    return wf["id"]


def run_once(api: Api, wf_id: str, artifacts: dict[str, str], label: str) -> dict[str, Any]:
    t0 = time.monotonic()
    status, run = api("POST", f"/workflows/{wf_id}/run", {"input": {"artifacts": artifacts}})
    assert status in (200, 201, 202), (label, status, run)
    run = api.wait(run["id"])
    wall = round(time.monotonic() - t0, 1)
    time.sleep(0.8)  # let the batched trace writer flush
    _, trace = api("GET", f"/runs/{run['id']}/trace")
    trace = trace or []
    events: dict[str, int] = {}
    for e in trace:
        events[e["event_type"]] = events.get(e["event_type"], 0) + 1
    done = [e for e in trace if e["event_type"] == "model_completed"]
    tools = [e.get("tool_name") for e in trace if e["event_type"] == "tool_completed"]
    def meta(e: dict[str, Any]) -> dict[str, Any]:
        m = e.get("metadata_json") or e.get("metadata") or {}
        return json.loads(m) if isinstance(m, str) else m

    switched = [meta(e) for e in trace if e["event_type"] == "resource_switched"]
    calls = [{"node": e.get("node_id"), "model": e.get("model_name"),
              **{k: meta(e).get(k) for k in ("selected_resource", "provider_kind", "input_modalities")
                 if meta(e).get(k) is not None}}
             for e in trace if e["event_type"] == "model_called"]
    _, nodes = api("GET", f"/runs/{run['id']}/nodes")
    steps = {n["node_id"]: _step_summary(n.get("output")) for n in nodes or []
             if n.get("status") == "completed" and n.get("output") is not None}
    return {"label": label, "run_id": run["id"], "status": run["status"],
            "termination_reason": run.get("termination_reason"), "error": run.get("error_message"),
            "wall_seconds": wall, "latency_ms": run.get("total_latency_ms"),
            "models": sorted({e.get("model_name") for e in done if e.get("model_name")}),
            "input_tokens": sum(e.get("input_tokens") or 0 for e in done),
            "output_tokens": sum(e.get("output_tokens") or 0 for e in done),
            "cost_usd": run.get("estimated_cost_usd"), "tools": tools, "event_counts": events,
            "resource_switched": switched, "model_calls": calls, "steps": steps,
            "output": run.get("output") if run.get("output") is not None else run.get("output_json")}


_KEEP = ("json", "fields", "missing", "not_found", "conflicts", "needs_review", "review_reasons", "language",
         "engine", "capability", "resource")


def _step_summary(out: Any) -> Any:
    """What a step produced, trimmed for the record (never raw media; text cut to 400 chars)."""
    if not isinstance(out, dict):
        return out
    keep: dict[str, Any] = {k: out[k] for k in _KEEP if k in out}
    if isinstance(out.get("text"), str):
        keep["text"] = out["text"][:400]
    if isinstance(out.get("evidence"), dict):
        keep["evidence_pages"] = {k: (v or {}).get("page") for k, v in out["evidence"].items()}
    if isinstance(out.get("results"), list):
        keep["results"] = [{"page": r.get("page"), "score": r.get("score"), "text": str(r.get("text", ""))[:120]}
                           for r in out["results"]]
    if isinstance(out.get("result"), dict):
        keep["result"] = out["result"]
    return keep


def scenario_a(api: Api) -> list[dict[str, Any]]:
    wf = clone(api, "document-review-evidence")
    out = []
    for name, expect in (("inv_native_full.pdf", "approve"), ("inv_native_no_po.pdf", "review"),
                         ("inv_scan_full.pdf", "approve")):
        r = run_once(api, wf, {"invoice": api.upload(name)["id"]}, f"A {name}")
        got = "review" if "mock_create_ticket" in r["tools"] else "approve" if r["tools"] else None
        r.update(expected_branch=expect, branch=got)
        out.append(r)
        print(r["label"], r["status"], got, r["wall_seconds"], "s")
    return out


def scenario_b(api: Api) -> list[dict[str, Any]]:
    wf = clone(api, "visual-incident-triage")
    arts = {"screenshot": api.upload("alert_checkout.png")["id"], "runbook": api.upload("runbooks.pdf")["id"]}
    r = run_once(api, wf, arts, "B checkout alert")
    print(r["label"], r["status"], r["wall_seconds"], "s")
    return [r]


def scenario_c(api: Api) -> list[dict[str, Any]]:
    wf = clone(api, "audio-support-intelligence")
    out = []
    for name, expect in (("call_urgent.wav", "urgent"), ("call_routine.wav", "reply")):
        r = run_once(api, wf, {"call": api.upload(name)["id"]}, f"C {name}")
        r.update(expected_branch=expect, branch="urgent" if "mock_send_notification" in r["tools"] else "reply")
        out.append(r)
        print(r["label"], r["status"], r["branch"], r["wall_seconds"], "s")
    return out


def scenario_d(api: Api) -> list[dict[str, Any]]:
    wf = clone(api, "cross-modal-briefing")
    arts = {"contract": api.upload("contract.pdf")["id"], "screenshot": api.upload("status_page.png")["id"],
            "call": api.upload("call_urgent.wav")["id"]}
    r = run_once(api, wf, arts, "D cross-modal briefing")
    print(r["label"], r["status"], r["wall_seconds"], "s")
    return [r]


def scenario_e(api: Api, strong: str, cheap: str) -> dict[str, Any]:
    status, cred = api("POST", "/providers/credentials", {
        "provider": "openai_compatible", "label": "Local Ollama (my own endpoint)",
        "base_url": "http://127.0.0.1:11434/v1", "default_models": {"light": cheap, "strong": strong},
        "auto_route": True})
    assert status == 201, (status, cred)
    api("POST", f"/providers/credentials/{cred['id']}/test")
    for _ in range(120):
        _, cred = api("GET", f"/providers/credentials/{cred['id']}")
        if cred["last_test"]["status"] in ("ok", "failed"):
            break
        time.sleep(0.5)
    wf = clone(api, "audio-support-intelligence")
    _, full = api("GET", f"/workflows/{wf}")
    graph = full["graph"]
    for n in graph["nodes"]:
        if n["type"] == "agent":
            n["config"]["resourceMode"] = "auto"
    assert api("PUT", f"/workflows/{wf}", {"graph": graph})[0] == 200
    r = run_once(api, wf, {"call": api.upload("call_urgent.wav")["id"]}, "E auto mode, hosted quota 0")
    _, quotas = api("GET", "/usage/quotas")
    return {"credential": {k: cred[k] for k in ("provider", "label", "base_url", "secret_hint", "status",
                                                 "last_test")}, "run": r,
            "quota_view": {"metrics": quotas["metrics"], "provider_credentials": quotas["provider_credentials"]}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", default=["A", "B", "C", "D", "E"])
    ap.add_argument("--strong", default="qwen2.5:3b")
    ap.add_argument("--cheap", default="qwen2.5:0.5b")
    args = ap.parse_args()
    from app.core.sealedbox import generate_keypair

    private, public = generate_keypair()  # demo-only pair, never written to disk
    stream = f"demo-mm:{uuid.uuid4().hex[:8]}"
    base = {**os.environ, "RUN_STREAM_KEY": stream, "RUN_CONSUMER_GROUP": f"{stream}:g", "RATE_LIMIT_ENABLED": "false",
            "SWEEP_INTERVAL_SECONDS": "86400", "BYOK_ALLOW_LOOPBACK_ENDPOINTS": "true",
            "PROVIDER_TASK_QUEUE_KEY": f"{stream}:provider_tasks"}
    port = _port()
    api_env = {**base, "CREDENTIAL_PUBLIC_KEY": public}
    worker_env = {**base, "CREDENTIAL_PRIVATE_KEY": private, "MODEL_PROVIDER": "ollama",
                  "STRONG_MODEL_NAME": args.strong, "CHEAP_MODEL_NAME": args.cheap}
    api_proc = subprocess.Popen([str(API_ROOT / ".venv/bin/python"), "-m", "uvicorn", "app.main:app", "--port",
                                 str(port), "--log-level", "warning"], cwd=API_ROOT, env=api_env)
    api = Api(f"http://127.0.0.1:{port}")
    report: dict[str, Any] = {"models": {"strong": args.strong, "cheap": args.cheap},
                              "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    workers: list[subprocess.Popen] = []
    try:
        for _ in range(80):
            try:
                if api("GET", "/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)
        _, auth = api("POST", "/auth/signup", {"name": "mm-demo", "email": f"mm-{uuid.uuid4().hex[:6]}@example.com",
                                               "password": "demo-password-1"})
        api.token = auth["access_token"]
        workers = [subprocess.Popen([sys.executable, "-m", "worker.main"], cwd=WORKER_ROOT, env=worker_env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
        time.sleep(3)
        for key, fn in (("A", scenario_a), ("B", scenario_b), ("C", scenario_c), ("D", scenario_d)):
            if key in args.only:
                report[key] = fn(api)
        if "E" in args.only:
            for w in workers:
                w.terminate()
                w.wait(timeout=60)
            # Same worker, but the hosted-model quota for users is zero for this scenario.
            workers = [subprocess.Popen([sys.executable, "-m", "worker.main"], cwd=WORKER_ROOT,
                                        env={**worker_env, "QUOTA_USER_INFERENCE_REQUESTS": "0"},
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
            time.sleep(3)
            report["E"] = scenario_e(api, args.strong, args.cheap)
            print("E", report["E"]["run"]["status"], report["E"]["run"]["resource_switched"])
    finally:
        for w in workers:
            if w.poll() is None:
                w.terminate()
        for w in workers:
            try:
                w.wait(timeout=60)
            except subprocess.TimeoutExpired:
                w.kill()
        api_proc.terminate()
        api_proc.wait(timeout=10)
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / "multimodal_runs.json"
    path.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
