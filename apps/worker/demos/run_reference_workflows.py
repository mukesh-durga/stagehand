"""Execute the three reference workflows for real and record what happened.

Real API process + real worker processes; A and B use local Ollama models, C
uses the mock provider with fixed latency so a worker can be SIGKILLed mid-run
at a controlled point. All inputs are synthetic. Results:
``demos/results/reference_runs.json`` (summarized in docs/workflows/).

Usage (from apps/worker; infra up, `ollama serve` running):
  .venv/bin/python demos/run_reference_workflows.py --cheap qwen2.5:0.5b --strong qwen2.5:3b
  .venv/bin/python demos/run_reference_workflows.py --only C   # mock provider; no Ollama needed
  ... --out /tmp/check.json   # validate without replacing the dated recording
"""

from __future__ import annotations

import argparse
import json
import os
import signal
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
RESULTS = Path(__file__).resolve().parent / "results"

SUPPORT_CASES = [
    ("Checkout returns HTTP 500 for every customer since the 14:00 deploy.", "technical"),
    ("The mobile app crashes when I open the settings screen.", "technical"),
    ("I was charged twice for the March subscription.", "billing"),
    ("My invoice shows the wrong company name, please fix it.", "billing"),
    ("I can't log in after resetting my password.", "account"),
    ("Do you have an office in Lisbon?", "other"),
    ("Search results load forever for all users in the EU region.", "technical"),
    ("Please refund the unused months of my annual plan.", "billing"),
]
EXPECTED_TOOLS = {
    "technical": ["mock_create_ticket", "mock_send_notification"],
    "billing": ["mock_create_ticket"],
    "account": [],
    "other": [],
}

INVOICES = [
    ("INVOICE #4471\nFrom: Northwind Traders\nTotal due: $1,250.00\nDue date: 2026-12-15",
     {"vendor": "Northwind Traders", "total": 1250.0, "due_date": "2026-12-15"}),
    ("Acme Cloud Services — invoice 88-A. Amount payable 342.75 USD by 2027-01-05.",
     {"vendor": "Acme Cloud Services", "total": 342.75, "due_date": "2027-01-05"}),
    ("Bill from Globex Corporation. Please remit $9,800 no later than January 20, 2027.",
     {"vendor": "Globex Corporation", "total": 9800.0, "due_date": "2027-01-20"}),
    ("Statement — Initech LLC\nSubtotal 400.00\nTax 32.00\nTOTAL 432.00\nPayment terms: due 2026-12-31",
     {"vendor": "Initech LLC", "total": 432.0, "due_date": "2026-12-31"}),
    ("Hooli invoice. Amount: see attached. Due: upon receipt.",
     {"vendor": "Hooli", "total": None, "due_date": None}),
    ("Umbrella Health — services rendered Nov. Total $2,075.40, due 15 Dec 2026.",
     {"vendor": "Umbrella Health", "total": 2075.4, "due_date": "2026-12-15"}),
]


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Api:
    def __init__(self, base: str) -> None:
        self.base = base
        self.token: str | None = None

    def __call__(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode() if body is not None else None,
            method=method, headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def wait(self, run_id: str, timeout: float = 300) -> dict[str, Any]:
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            _, run = self("GET", f"/runs/{run_id}")
            if run["status"] not in ("queued", "running"):
                return run
            time.sleep(0.3)
        return run


def start_workers(n: int, env: dict[str, str]) -> list[subprocess.Popen]:
    return [
        subprocess.Popen([sys.executable, "-m", "worker.main"], cwd=WORKER_ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(n)
    ]


def stop(procs: list[subprocess.Popen]) -> None:
    for p in procs:
        if p.poll() is None:
            p.terminate()
    for p in procs:
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()


def trace_of(api: Api, run_id: str) -> list[dict[str, Any]]:
    time.sleep(0.6)  # let the batched history writer flush
    return api("GET", f"/runs/{run_id}/trace")[1]


def run_support(api: Api) -> dict[str, Any]:
    _, wf = api("POST", "/templates/support-incident-triage/clone", {})
    rows = []
    for text, expected in SUPPORT_CASES:
        _, run = api("POST", f"/workflows/{wf['id']}/run", {"input": {"message": text}})
        run = api.wait(run["id"])
        nodes = {n["node_id"]: n for n in api("GET", f"/runs/{run['id']}/nodes")[1]}
        classified = ((nodes.get("classify") or {}).get("output") or {}).get("json") or {}
        tr = trace_of(api, run["id"])
        branch = next((e["metadata_json"].get("selected") for e in tr if e["event_type"] == "branch_selected"), None)
        model = next((e["model_name"] for e in tr if e["event_type"] == "routing_decision"), None)
        receipts = api("GET", f"/runs/{run['id']}/tool-receipts")[1]
        # Real evaluation through the API: did the run use the tools its TRUE queue requires?
        _, evals = api("POST", f"/runs/{run['id']}/eval", {
            "eval_types": ["tool_usage", "latency"], "expected_tools": EXPECTED_TOOLS[expected],
            "max_latency_ms": 30000})
        tool_score = next((e["tool_correctness_score"] for e in evals if e["eval_type"] == "tool_usage"), None)
        rows.append({
            "expected_queue": expected, "predicted_queue": classified.get("queue"),
            "severity": classified.get("severity"), "branch": branch, "classify_model": model,
            "status": run["status"], "termination_reason": run["termination_reason"],
            "latency_ms": run["total_latency_ms"], "tokens": (run["total_input_tokens"] or 0) + (run["total_output_tokens"] or 0),
            "skipped": sorted(n for n, v in nodes.items() if v["status"] == "skipped"),
            "receipts": [(r["tool_name"], r["state"]) for r in receipts], "tool_usage_score": tool_score,
        })
        print(json.dumps(rows[-1]), flush=True)
    correct = sum(r["predicted_queue"] == r["expected_queue"] for r in rows)
    return {"workflow_id": wf["id"], "runs": rows, "queue_accuracy": round(correct / len(rows), 3),
            "completed": sum(r["status"] == "completed" for r in rows),
            "duplicate_tickets": sum(max(0, [t for t, _ in r["receipts"]].count("mock_create_ticket") - 1) for r in rows)}


def _num(v: Any) -> float | None:
    try:
        return float(str(v).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return None


def run_invoices(api: Api) -> dict[str, Any]:
    _, wf = api("POST", "/templates/invoice-processing/clone", {})
    rows = []
    for text, ref in INVOICES:
        _, run = api("POST", f"/workflows/{wf['id']}/run", {"input": {"document": text}})
        run = api.wait(run["id"])
        out = run["output"] or {}
        nodes = {n["node_id"]: n for n in api("GET", f"/runs/{run['id']}/nodes")[1]}
        grounding = ((nodes.get("ground") or {}).get("output") or {}).get("result") or {}
        escalated = nodes.get("strong", {}).get("status") == "completed"
        final = (out.get("result") or {})
        review = nodes.get("reground", {}).get("status") == "completed" and not final.get("grounded")
        got = dict(final.get("fields") or {})
        if review:  # unverifiable values are withheld for a human, never passed on
            for k in final.get("ungrounded") or []:
                got[k] = None
        hits = {
            "vendor": str(got.get("vendor", "")).strip().lower() == str(ref["vendor"]).lower(),
            "total": (ref["total"] is None and _num(got.get("total")) in (None, 0.0))
            or (_num(got.get("total")) is not None and ref["total"] is not None
                and abs(_num(got.get("total")) - ref["total"]) < 0.01),
            "due_date": str(got.get("due_date") or "") == str(ref["due_date"] or ""),
        }
        rows.append({"status": run["status"], "escalated": escalated, "needs_review": review,
                     "ungrounded": grounding.get("ungrounded"), "fields": hits,
                     "field_accuracy": round(sum(hits.values()) / 3, 3),
                     "tokens": (run["total_input_tokens"] or 0) + (run["total_output_tokens"] or 0),
                     "latency_ms": run["total_latency_ms"]})
        print(json.dumps(rows[-1]), flush=True)
    # Budget-aware execution: the same document under a deliberately tiny token budget.
    _, tight = api("POST", f"/workflows/{wf['id']}/run",
                   {"input": {"document": INVOICES[0][0]}, "run_config": {"max_tokens": 150}})
    tight = api.wait(tight["id"])
    return {
        "workflow_id": wf["id"], "runs": rows,
        "mean_field_accuracy": round(sum(r["field_accuracy"] for r in rows) / len(rows), 3),
        "escalation_rate": round(sum(r["escalated"] for r in rows) / len(rows), 3),
        "review_rate": round(sum(r["needs_review"] for r in rows) / len(rows), 3),
        "invented_values_passed_on": sum(
            1 for r, (_, ref) in zip(rows, INVOICES) for k in ("total", "due_date")
            if ref[k] is None and not r["fields"][k]),
        "budget_run": {"status": tight["status"], "termination_reason": tight["termination_reason"],
                       "consumed_tokens": (tight.get("budget") or {}).get("consumed_tokens"),
                       "limit_tokens": (tight.get("budget") or {}).get("limit_tokens")},
    }


def run_resilience(api: Api, env: dict[str, str]) -> dict[str, Any]:
    _, wf = api("POST", "/templates/resilient-ops-runbook/clone", {})
    workers = start_workers(2, env)
    by_pid = {p.pid: p for p in workers}
    try:
        time.sleep(2.5)
        _, run = api("POST", f"/workflows/{wf['id']}/run", {"input": {"alert": "p99 latency above 2s on checkout"}})
        rid = run["id"]
        killed = None
        for _ in range(200):  # kill the owner once the first step is checkpointed
            _, r = api("GET", f"/runs/{rid}")
            done = [n for n in api("GET", f"/runs/{rid}/nodes")[1] if n["status"] == "completed"]
            if r["status"] == "running" and done and r["lease_owner"]:
                pid = int(r["lease_owner"].split(":")[1])
                if pid in by_pid:
                    os.kill(pid, signal.SIGKILL)
                    killed = {"pid": pid, "at": time.time(), "completed_before_kill": [n["node_id"] for n in done]}
                    break
            time.sleep(0.1)
        final = api.wait(rid, timeout=120)
        recovered_after_s = round(time.time() - killed["at"], 2) if killed else None
        nodes = api("GET", f"/runs/{rid}/nodes")[1]
        receipts = api("GET", f"/runs/{rid}/tool-receipts")[1]
        tr = trace_of(api, rid)
        _, replay = api("POST", f"/runs/{rid}/replay")
        replay = api.wait(replay["id"], timeout=120)
        _, diff = api("GET", f"/runs/{rid}/diff/{replay['id']}")
        return {
            "workflow_id": wf["id"], "killed": killed, "status": final["status"],
            "attempt_count": final["attempt_count"], "seconds_from_kill_to_done": recovered_after_s,
            "node_attempts": {n["node_id"]: n["attempt_count"] for n in nodes},
            "tickets": [(r["tool_name"], r["state"], len(r["attempts"])) for r in receipts],
            "trace_markers": [e["event_type"] for e in tr if e["event_type"] in
                              ("run_recovered", "checkpoint_reused", "tool_receipt_reused")],
            "trace_events": len(tr),
            "replay": {"status": replay["status"], "replay_of": replay["replay_of_run_id"]},
            "diff_summary": diff.get("summary"),
        }
    finally:
        stop(workers)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cheap", help="cheap Ollama model (needed for A and B)")
    ap.add_argument("--strong", help="strong Ollama model (needed for A and B)")
    ap.add_argument("--only", nargs="*", choices=["A", "B", "C"], default=["A", "B", "C"])
    ap.add_argument("--out", help="write results here instead of demos/results/reference_runs.json "
                                  "(validation runs that must not replace the dated recording)")
    args = ap.parse_args()
    uses_llm = bool({"A", "B"} & set(args.only))
    if uses_llm and not (args.cheap and args.strong):
        ap.error("--cheap and --strong are required for workflows A and B (C uses the mock provider)")

    stream = f"demo:{uuid.uuid4().hex[:8]}"
    base_env = {**os.environ, "RUN_STREAM_KEY": stream, "RUN_CONSUMER_GROUP": f"{stream}:g",
                "RATE_LIMIT_ENABLED": "false", "SWEEP_INTERVAL_SECONDS": "86400",
                "LEASE_TTL_SECONDS": "6", "HEARTBEAT_INTERVAL_SECONDS": "2",
                "VISIBILITY_TIMEOUT_MS": "8000", "RECLAIM_INTERVAL_SECONDS": "1"}
    port = _port()
    api_proc = subprocess.Popen([str(API_ROOT / ".venv/bin/python"), "-m", "uvicorn", "app.main:app",
                                 "--port", str(port), "--log-level", "warning"], cwd=API_ROOT, env=base_env)
    api = Api(f"http://127.0.0.1:{port}")
    # C runs on the mock provider, so a C-only run leaves the recorded models alone.
    report: dict[str, Any] = {"models": {"cheap": args.cheap, "strong": args.strong}} if uses_llm else {}
    try:
        for _ in range(80):
            try:
                if api("GET", "/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)
        _, auth = api("POST", "/auth/signup", {"name": "demo", "email": f"demo-{uuid.uuid4().hex[:6]}@example.com",
                                               "password": "demo-password-1"})
        api.token = auth["access_token"]
        llm_env = {**base_env, "MODEL_PROVIDER": "ollama", "CHEAP_MODEL_NAME": args.cheap,
                   "STRONG_MODEL_NAME": args.strong}
        if uses_llm:
            workers = start_workers(2, llm_env)
            try:
                time.sleep(2.5)
                if "A" in args.only:
                    report["A_support_triage"] = run_support(api)
                if "B" in args.only:
                    report["B_invoice_processing"] = run_invoices(api)
            finally:
                stop(workers)
        if "C" in args.only:
            mock_env = {**base_env, "MODEL_PROVIDER": "mock", "MOCK_LATENCY_MS": "1500"}
            report["C_resilient_ops"] = run_resilience(api, mock_env)
            print(json.dumps(report["C_resilient_ops"], indent=2))
    finally:
        api_proc.terminate()
        api_proc.wait(timeout=10)
    path = Path(args.out) if args.out else RESULTS / "reference_runs.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = json.loads(path.read_text()) if path.exists() else {}
    merged.update(report)  # partial re-runs (--only) replace just their sections
    path.write_text(json.dumps(merged, indent=2, default=str) + "\n")
    print(json.dumps({k: {kk: v.get(kk) for kk in ("queue_accuracy", "mean_field_accuracy",
                                                    "escalation_rate", "status", "attempt_count")
                          if kk in v} for k, v in report.items() if isinstance(v, dict) and k != "models"}))


if __name__ == "__main__":
    main()
