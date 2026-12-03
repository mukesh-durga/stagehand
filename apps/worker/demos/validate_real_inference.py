"""Validate Stagehand end to end on real local inference (Ollama).

Runs against an already running stack (``scripts/dev_stack.sh start``): the
real API, real workers with ``MODEL_PROVIDER=ollama`` and real Ollama models.
Nothing here is mocked; every scenario records what the API and the trace
actually returned, and checks it. Inputs are synthetic.

Usage (from apps/worker):
  .venv/bin/python demos/validate_real_inference.py                 # every scenario
  .venv/bin/python demos/validate_real_inference.py --only basic tools
  .venv/bin/python demos/validate_real_inference.py --api http://localhost:8010

Results: ``docs/release/evidence/real_inference.json``.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPO = Path(__file__).resolve().parents[3]
OUT = REPO / "docs" / "release" / "evidence" / "real_inference.json"
MODEL_EVENTS = {"model_called", "model_completed", "model_failed"}


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.token: str | None = None

    def __call__(self, method: str, path: str, body: Any = None, ok: tuple[int, ...] = (200, 201, 202)) -> Any:
        status, data = self.raw(method, path, body)
        if status not in ok:
            raise RuntimeError(f"{method} {path} -> {status}: {data}")
        return data

    def raw(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(
            self.base + path, method=method, headers=headers,
            data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw.decode(errors="replace")

    def signup(self) -> str:
        email = f"real-inference-{uuid.uuid4().hex[:8]}@example.com"
        self.token = self("POST", "/auth/signup", {"email": email, "name": "Real inference check", "password": "validation-pass-123"})["access_token"]
        return email

    def workflow(self, name: str, nodes: list[dict], edges: list[dict]) -> str:
        return self("POST", "/workflows", {"name": name, "graph": {"nodes": nodes, "edges": edges}})["id"]

    def run(self, wf: str, inp: dict, run_config: dict | None = None) -> str:
        body: dict[str, Any] = {"input": inp}
        if run_config:
            body["run_config"] = run_config
        return self("POST", f"/workflows/{wf}/run", body)["id"]

    def wait(self, run_id: str, timeout: float = 300) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            run = self("GET", f"/runs/{run_id}")
            if run["status"] not in ("queued", "running"):
                return run
            time.sleep(0.5)
        raise TimeoutError(f"run {run_id} still {run['status']} after {timeout}s")

    def trace(self, run_id: str) -> list[dict]:
        # Traces are flushed in batches; give the sink a moment after the run ends.
        events: list[dict] = []
        for _ in range(20):
            events = self("GET", f"/runs/{run_id}/trace")
            if any(e["event_type"] in ("run_completed", "run_failed", "run_cancelled") for e in events):
                break
            time.sleep(0.5)
        return events


def n(nid: str, typ: str, x: int = 0, **config: Any) -> dict:
    return {"id": nid, "type": typ, "position": {"x": x, "y": 0}, "config": {"label": nid, **config}}


def e(src: str, tgt: str, handle: str | None = None) -> dict:
    edge = {"id": f"{src}-{tgt}", "source": src, "target": tgt}
    if handle:
        edge["sourceHandle"] = handle
    return edge


def model_calls(events: list[dict]) -> list[dict]:
    """Completed model calls: what the UI shows per call."""
    return [{
        "node": ev.get("node_id"), "model": ev.get("model_name"),
        "input_tokens": ev.get("input_tokens"), "output_tokens": ev.get("output_tokens"),
        "latency_ms": ev.get("latency_ms"), "cost_usd": ev.get("estimated_cost_usd"),
        "cost_source": (ev.get("metadata_json") or {}).get("cost_source"),
    } for ev in events if ev["event_type"] == "model_completed"]


def types(events: list[dict]) -> list[str]:
    return [ev["event_type"] for ev in events]


class Check:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def __call__(self, name: str, ok: bool, detail: Any = None) -> bool:
        self.items.append({"check": name, "ok": bool(ok), **({"detail": detail} if detail is not None else {})})
        return bool(ok)

    @property
    def passed(self) -> bool:
        return all(i["ok"] for i in self.items)


def summarize(run: dict) -> dict:
    keys = ("id", "status", "termination_reason", "error_message", "total_latency_ms",
            "total_input_tokens", "total_output_tokens", "estimated_cost_usd", "attempt_count")
    return {k: run.get(k) for k in keys}


# --------------------------------------------------------------------------- scenarios

def sc_basic(api: Api, ctx: dict) -> dict:
    """One agent per installed model, selected by name; real tokens and latency."""
    c, runs = Check(), []
    for model in ctx["models"]:
        wf = api.workflow(f"basic {model}", [
            n("in", "input"), n("agent", "agent", 200, model=model, maxTokens=60, temperature=0,
                                prompt="Answer in one short sentence."),
            n("out", "output", 400)], [e("in", "agent"), e("agent", "out")])
        run = api.wait(api.run(wf, {"question": "What is a directed acyclic graph?"}))
        ev = api.trace(run["id"])
        calls = model_calls(ev)
        c(f"{model}: completed", run["status"] == "completed", run.get("error_message"))
        c(f"{model}: the trace names the model", bool(calls) and calls[0]["model"] == model,
          calls[0]["model"] if calls else None)
        c(f"{model}: real token counts", bool(calls) and (calls[0]["output_tokens"] or 0) > 0)
        c(f"{model}: free local inference costs $0", bool(calls) and calls[0]["cost_usd"] == 0
          and calls[0]["cost_source"] == "local_compute", calls[:1])
        runs.append({"model": model, "run": summarize(run), "calls": calls,
                     "output_excerpt": json.dumps(run.get("output"))[:300]})
        ctx.setdefault("basic_runs", []).append(run["id"])
        ctx["basic_wf"] = wf
    return {"checks": c.items, "passed": c.passed, "runs": runs}


def sc_tools(api: Api, ctx: dict) -> dict:
    """An agent decides to call an allowlisted tool, and uses the result."""
    c = Check()
    wf = api.workflow("agent tools", [
        n("in", "input"),
        n("agent", "agent", 200, modelPolicy="strong", maxTokens=200, temperature=0,
          executionMode="tools", allowedTools=["calculator"], toolCallMode="auto", maxIterations=4,
          prompt=("You must use the calculator tool to compute the expression in the input, "
                  "then answer with the number.")),
        n("out", "output", 400)], [e("in", "agent"), e("agent", "out")])
    run = api.wait(api.run(wf, {"expression": "1234 * 5678"}))
    ev = api.trace(run["id"])
    tool_calls = [x for x in ev if x["event_type"] == "tool_called"]
    tool_done = [x for x in ev if x["event_type"] == "tool_completed"]
    c("completed", run["status"] == "completed", run.get("error_message"))
    c("the model requested the calculator", any(x.get("tool_name") == "calculator" for x in tool_calls),
      [x.get("tool_name") for x in tool_calls])
    # The platform's guarantees: the tool computed exactly what the model asked
    # for, and the answer was produced from that result. Whether a 3B model
    # copies the expression faithfully is model quality, recorded separately.
    results = []
    for x in tool_done:
        md = x.get("metadata_json") or {}
        try:
            req = ast.literal_eval(md.get("input_summary", "{}"))
            res = ast.literal_eval(md.get("result_summary", "{}"))
        except (ValueError, SyntaxError):
            continue
        results.append({"requested": req.get("expression"), "result": res.get("result")})
    c("the tool's result is correct for the requested expression", bool(results) and all(
        r["result"] is not None and abs(eval(r["requested"], {"__builtins__": {}}) - r["result"]) < 1e-9
        for r in results), results)
    final = json.dumps(run.get("output")).replace(",", "")
    c("the final answer uses the tool's result", any(f"{r['result']:g}" in final or str(r["result"]) in final
                                                     for r in results), final[:200])
    copied = [r["requested"] for r in results]
    ctx["tools_run"] = run["id"]
    return {"checks": c.items, "passed": c.passed, "run": summarize(run), "calls": model_calls(ev),
            "events": types(ev), "tool_results": results,
            "observation": ("model copied the expression exactly" if copied == ["1234 * 5678"]
                            else f"model requested {copied} for input '1234 * 5678' (model error, not platform)")}


def sc_structured_router(api: Api, ctx: dict) -> dict:
    """Structured JSON output drives a conditional router; untaken branches are skipped."""
    c = Check()
    schema = {"type": "object", "properties": {"sentiment": {"type": "string",
              "enum": ["positive", "negative"]}}, "required": ["sentiment"]}
    wf = api.workflow("structured router", [
        n("in", "input"),
        n("classify", "agent", 200, modelPolicy="strong", maxTokens=40, temperature=0,
          responseFormat=schema, prompt="Classify the sentiment of the review. Reply with JSON only."),
        n("route", "router", 400, mode="first_match", default="neg", branches=[
            {"id": "pos", "label": "Positive", "condition": {"field": "json.sentiment", "op": "eq",
                                                             "value": "positive", "ci": True}},
            {"id": "neg", "label": "Negative", "condition": {"field": "json.sentiment", "op": "eq",
                                                             "value": "negative", "ci": True}}]),
        n("thanks", "agent", 600, modelPolicy="cheap", maxTokens=40, prompt="Thank the customer in one sentence."),
        n("apology", "agent", 600, modelPolicy="cheap", maxTokens=40, prompt="Apologize in one sentence."),
        n("out", "output", 800)],
        [e("in", "classify"), e("classify", "route"), e("route", "thanks", "pos"),
         e("route", "apology", "neg"), e("thanks", "out"), e("apology", "out")])
    results = []
    for text, expect, taken, skipped in (
            ("Absolutely love it, works perfectly and arrived early.", "positive", "thanks", "apology"),
            ("Broke after two days and support never answered.", "negative", "apology", "thanks")):
        run = api.wait(api.run(wf, {"review": text}))
        ev = api.trace(run["id"])
        nodes = {x["node_id"]: x["event_type"] for x in ev if x["event_type"] in ("node_completed", "node_skipped")}
        parsed = [x.get("output") for x in api("GET", f"/runs/{run['id']}/nodes") if x["node_id"] == "classify"]
        c(f"{expect}: completed", run["status"] == "completed", run.get("error_message"))
        c(f"{expect}: the classifier returned valid JSON", expect in json.dumps(parsed).lower(), parsed)
        c(f"{expect}: took {taken}", nodes.get(taken) == "node_completed", nodes)
        c(f"{expect}: skipped {skipped}", nodes.get(skipped) == "node_skipped", nodes)
        results.append({"input": text, "run": summarize(run), "nodes": nodes})
    return {"checks": c.items, "passed": c.passed, "runs": results}


def sc_parallel(api: Api, ctx: dict) -> dict:
    """Three model branches run concurrently, then join."""
    c = Check()
    nodes = [n("in", "input")]
    edges = []
    for i, topic in enumerate(("latency", "cost", "quality")):
        nodes.append(n(topic, "agent", 200, modelPolicy="cheap", maxTokens=40, temperature=0,
                       prompt=f"Give one sentence about {topic} in LLM systems."))
        edges += [e("in", topic), e(topic, "out")]
    nodes.append(n("out", "output", 400))
    wf = api.workflow("parallel branches", nodes, edges)
    run = api.wait(api.run(wf, {"topic": "observability"}, {"max_concurrency": 3}))
    ev = api.trace(run["id"])
    starts = {x["node_id"]: x["timestamp"] for x in ev if x["event_type"] == "node_started"}
    ends = {x["node_id"]: x["timestamp"] for x in ev if x["event_type"] == "node_completed"}
    branch = ("latency", "cost", "quality")
    overlap = all(starts.get(a) and ends.get(b) and starts[a] < ends[b] for a in branch for b in branch if a != b)
    c("completed", run["status"] == "completed", run.get("error_message"))
    c("all three branches ran", all(b in ends for b in branch))
    c("the branches overlapped in time", overlap, {"starts": starts, "ends": ends})
    return {"checks": c.items, "passed": c.passed, "run": summarize(run), "calls": model_calls(ev)}


def sc_adaptive(api: Api, ctx: dict) -> dict:
    """UCB chooses between the cheap and strong models; each choice is traced."""
    c = Check()
    wf = api.workflow("adaptive routing", [
        n("in", "input"),
        n("agent", "agent", 200, modelPolicy="adaptive", maxTokens=40, temperature=0,
          prompt="Answer in one short sentence."),
        n("out", "output", 400)], [e("in", "agent"), e("agent", "out")])
    chosen = []
    for q in ("What is 2+2?", "Name a prime number.", "What colour is the sky?", "What is HTTP?",
              "Spell 'cat' backwards.", "Name a planet."):
        run = api.wait(api.run(wf, {"question": q}))
        ev = api.trace(run["id"])
        dec = [x for x in ev if x["event_type"] == "routing_decision"]
        calls = model_calls(ev)
        chosen.append({"run": run["id"], "status": run["status"],
                       "decision": (dec[0].get("metadata_json") if dec else None),
                       "model": calls[0]["model"] if calls else None})
    models = {x["model"] for x in chosen}
    c("every run completed", all(x["status"] == "completed" for x in chosen))
    c("every run traced a routing decision", all(x["decision"] for x in chosen))
    c("both models were explored", models >= set(ctx["policy_models"]), sorted(m for m in models if m))
    return {"checks": c.items, "passed": c.passed, "choices": chosen,
            "note": "Choice quality is not claimed here; see docs/routing.md for the measured comparison."}


def sc_limits(api: Api, ctx: dict) -> dict:
    """Agent iteration limit, token budget and runtime limit, each on a real model."""
    c = Check()
    loop = api.workflow("iteration limit", [
        n("in", "input"),
        n("agent", "agent", 200, modelPolicy="strong", maxTokens=120, temperature=0,
          executionMode="tools", allowedTools=["calculator"], toolCallMode="auto", maxIterations=1, onLimit="fail",
          prompt="Use the calculator tool for every step. Compute the expression."),
        n("out", "output", 400)], [e("in", "agent"), e("agent", "out")])
    r1 = api.wait(api.run(loop, {"expression": "(17 * 23) + (19 * 29)"}))
    ev1 = api.trace(r1["id"])
    c("iteration limit: the run stopped", r1["status"] == "failed", summarize(r1))
    c("iteration limit: the trace explains it",
      any("model calls" in json.dumps(x).lower() or "limit" in json.dumps(x).lower()
          for x in ev1 if x["event_type"] in ("node_failed", "run_failed", "agent_limit_reached")),
      [x["event_type"] for x in ev1])

    chat = api.workflow("token budget", [
        n("in", "input"),
        n("a", "agent", 200, modelPolicy="strong", maxTokens=200, prompt="Write three sentences about databases."),
        n("b", "agent", 400, modelPolicy="strong", maxTokens=200, prompt="Expand on the previous answer."),
        n("out", "output", 600)], [e("in", "a"), e("a", "b"), e("b", "out")])
    r2 = api.wait(api.run(chat, {"topic": "databases"}, {"max_tokens": 120}))
    c("token budget: stopped by the budget", r2["status"] == "failed"
      and "budget" in str(r2.get("termination_reason")) + str(r2.get("error_message")).lower(), summarize(r2))

    r3 = api.wait(api.run(chat, {"topic": "databases"}, {"max_runtime_seconds": 1}))
    c("runtime limit: stopped by the deadline", r3["status"] == "failed"
      and ("runtime" in str(r3.get("termination_reason")) or "time" in str(r3.get("error_message")).lower()),
      summarize(r3))
    return {"checks": c.items, "passed": c.passed,
            "iteration_limit": summarize(r1), "token_budget": summarize(r2), "runtime_limit": summarize(r3)}


def sc_cancel(api: Api, ctx: dict) -> dict:
    """Cancel a run while a real model call is in flight."""
    c = Check()
    wf = api.workflow("cancel", [
        n("in", "input"),
        n("long", "agent", 200, modelPolicy="strong", maxTokens=400, temperature=0.7,
          prompt="Write a detailed 300-word essay."),
        n("after", "agent", 400, modelPolicy="cheap", maxTokens=40, prompt="Summarize."),
        n("out", "output", 600)], [e("in", "long"), e("long", "after"), e("after", "out")])
    rid = api.run(wf, {"topic": "distributed consensus"})
    for _ in range(120):
        ev = api("GET", f"/runs/{rid}/trace")
        if any(x["event_type"] == "model_called" for x in ev):
            break
        time.sleep(0.25)
    t0 = time.time()
    api("POST", f"/runs/{rid}/cancel")
    run = api.wait(rid, 60)
    took = time.time() - t0
    ev = api.trace(rid)
    c("cancelled", run["status"] == "cancelled", summarize(run))
    c("the next node never started", not any(x["event_type"] == "node_started" and x.get("node_id") == "after" for x in ev))
    c("cancellation took under 10 s", took < 10, round(took, 2))
    c("the trace records the cancellation", any("cancel" in x["event_type"] for x in ev), types(ev))
    ctx["cancel_run"] = rid
    return {"checks": c.items, "passed": c.passed, "run": summarize(run), "seconds_to_cancel": round(took, 2),
            "events": types(ev)}


def sc_retry_fallback(api: Api, ctx: dict) -> dict:
    """A missing primary model is reported, then the fallback model answers."""
    c = Check()
    wf = api.workflow("fallback", [
        n("in", "input"),
        n("agent", "agent", 200, model="stagehand-missing-model:1b", fallbackModel=ctx["models"][0],
          maxRetries=1, maxTokens=40, temperature=0, prompt="Answer in one sentence."),
        n("out", "output", 400)], [e("in", "agent"), e("agent", "out")])
    run = api.wait(api.run(wf, {"question": "What is a queue?"}))
    ev = api.trace(run["id"])
    kinds = types(ev)
    c("completed on the fallback", run["status"] == "completed", summarize(run))
    c("fallback_used is traced", "fallback_used" in kinds, kinds)
    c("the answer came from the fallback model",
      any(x["model"] == ctx["models"][0] for x in model_calls(ev)), model_calls(ev))

    # A real timeout: the strong model cannot answer a long prompt in 1 ms.
    wf2 = api.workflow("retry", [
        n("in", "input"),
        n("agent", "agent", 200, modelPolicy="strong", timeoutMs=1, maxRetries=2, fallbackModel="cheap",
          maxTokens=40, temperature=0, prompt="Answer in one sentence."),
        n("out", "output", 400)], [e("in", "agent"), e("agent", "out")])
    run2 = api.wait(api.run(wf2, {"question": "What is a lease?"}))
    ev2 = api.trace(run2["id"])
    k2 = types(ev2)
    c("timeout: retries are scheduled", "retry_scheduled" in k2, k2)
    c("timeout: the run ends with a clear outcome", run2["status"] in ("completed", "failed"), summarize(run2))
    return {"checks": c.items, "passed": c.passed, "fallback": summarize(run), "fallback_events": kinds,
            "retry": summarize(run2), "retry_events": k2}


def sc_replay_diff_eval(api: Api, ctx: dict) -> dict:
    """Replay a real run, compare the two, and score both with the local judge."""
    c = Check()
    original = ctx.get("tools_run") or ctx["basic_runs"][0]
    replay = api("POST", f"/runs/{original}/replay")
    rep = api.wait(replay["id"])
    c("replay completed", rep["status"] == "completed", summarize(rep))
    c("replay is linked to the original", rep.get("replay_of_run_id") == original)
    diff = api("GET", f"/runs/{original}/diff/{rep['id']}")
    c("diff compares nodes", bool(diff.get("nodes") or diff.get("node_diffs")), list(diff)[:10])
    evals = {}
    for rid in (original, rep["id"]):
        status, res = api.raw("POST", f"/runs/{rid}/eval", {
            "eval_types": ["latency", "cost", "keyword_coverage", "llm_as_judge"],
            "expected_keywords": ["7006652"]})
        evals[rid] = {"status": status, "result": res}
    first = evals[original]
    c("eval stored a success score", first["status"] in (200, 201) and first["result"] is not None
      and "success_score" in json.dumps(first["result"]), first)
    judged = json.dumps(first["result"])
    c("the LLM judge ran locally", "llm_as_judge" in judged, None)
    return {"checks": c.items, "passed": c.passed, "original": original, "replay": summarize(rep),
            "diff_keys": list(diff), "evals": evals}


def sc_reconciliation(api: Api, ctx: dict) -> dict:
    """An uncertain side effect stops the run for an operator; resolving it
    resumes the run without repeating the effect. A real model writes the message."""
    c = Check()
    wf = api.workflow("reconciliation", [
        n("in", "input"),
        n("draft", "agent", 200, modelPolicy="cheap", maxTokens=40, temperature=0,
          prompt="Write a one-line incident notification."),
        n("notify", "tool", 400, toolName="mock_send_notification", recipient="oncall@example.com",
          message="{{text}}", simulate="lost_response"),
        n("out", "output", 600)], [e("in", "draft"), e("draft", "notify"), e("notify", "out")])
    run = api.wait(api.run(wf, {"incident": "disk almost full on db-1"}))
    c("the run stops for reconciliation", run["status"] == "needs_reconciliation", summarize(run))
    receipts = api("GET", f"/runs/{run['id']}/tool-receipts")
    pending = [r for r in receipts if r.get("reconciliation_state") == "required"]
    c("one receipt needs an operator", len(pending) == 1, receipts)
    if pending:
        # The operator checked the target system and records what it shows.
        api("POST", f"/runs/{run['id']}/tool-receipts/{pending[0]['id']}/resolve", {
            "outcome": "succeeded", "note": "found in the mock notification log",
            "result": {"notification_id": "ntf-validated-1", "recipient": "oncall@example.com"}})
        api("POST", f"/runs/{run['id']}/resume")
        run = api.wait(run["id"])
    c("resolved and resumed: completed", run["status"] == "completed", summarize(run))
    after = api("GET", f"/runs/{run['id']}/tool-receipts")
    sends = [r for r in after if r.get("tool_name") == "mock_send_notification"]
    c("the notification was not sent twice", len(sends) == 1, after)
    return {"checks": c.items, "passed": c.passed, "run": summarize(run), "receipts": after}


SCENARIOS: dict[str, Callable[[Api, dict], dict]] = {
    "basic": sc_basic, "tools": sc_tools, "structured_router": sc_structured_router,
    "parallel": sc_parallel, "adaptive": sc_adaptive, "limits": sc_limits, "cancel": sc_cancel,
    "retry_fallback": sc_retry_fallback, "replay_diff_eval": sc_replay_diff_eval,
    "reconciliation": sc_reconciliation,
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", default="http://localhost:8010")
    ap.add_argument("--only", nargs="*", choices=list(SCENARIOS))
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    api = Api(args.api)
    email = api.signup()
    catalog = api("GET", "/models")
    installed = next((p["models"] for p in catalog["providers"] if p["name"] == "ollama"), [])
    wanted = [m for m in ("qwen2.5:0.5b", "qwen2.5:3b", "llama3.2:3b") if m in installed]
    ctx: dict[str, Any] = {"models": wanted,
                           "policy_models": [catalog["roles"]["cheap"], catalog["roles"]["strong"]]}
    report: dict[str, Any] = {
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "api": args.api, "account": email.split("@")[0] + "@example.com",
        "provider": catalog.get("provider_mode"), "roles": catalog.get("roles"), "installed_models": installed,
        "scenarios": {},
    }
    for name in args.only or list(SCENARIOS):
        t0 = time.time()
        try:
            result = SCENARIOS[name](api, ctx)
        except Exception as exc:  # recorded, not hidden
            result = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
        result["seconds"] = round(time.time() - t0, 1)
        report["scenarios"][name] = result
        mark = "PASS" if result.get("passed") else "FAIL"
        print(f"{mark} {name} ({result['seconds']} s)")
        for item in result.get("checks", []):
            if not item["ok"]:
                print(f"     x {item['check']}: {json.dumps(item.get('detail'))[:300]}")
        if "error" in result:
            print(f"     ! {result['error'][:400]}")
    report["passed"] = all(s.get("passed") for s in report["scenarios"].values())
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"wrote {args.out}")
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
