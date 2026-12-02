"""End-to-end connector demo with real processes (Phase 25).

Starts the local mock enterprise systems, the API and a worker, then shows one
workflow design adapted to two customers through configuration only:

1. Each customer's documents are ingested into *its* document store.
2. A tool-using agent answers a question from *its* knowledge base and opens a
   ticket in *its* helpdesk, in that helpdesk's priority scheme and queue.
3. Faults are injected on the way (a lost response on a keyed ticket create; a
   lost response on a lookup-class ingestion); the effects still happen once.
4. A ticket created inside Acme's helpdesk sends a signed webhook that starts
   a Stagehand triage run; a redelivery of the same event starts nothing new.

Isolation: database ``stagehand_demo`` (guarded; dropped at the end), Redis
logical DB 11 (guarded flush), random free ports, mock inference. Nothing is
sent outside this machine.

Usage (from apps/worker; Stagehand's Postgres and Redis up):
  .venv/bin/python demos/enterprise_demo.py            # writes demos/results/enterprise_demo.json
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

WORKER_ROOT = Path(__file__).resolve().parents[1]
REPO = WORKER_ROOT.parents[1]
API_ROOT = REPO / "apps" / "api"
API_PY = str(API_ROOT / ".venv" / "bin" / "python")
RESULTS = Path(__file__).resolve().parent / "results"
DEMO_DB = "stagehand_demo"
REDIS_DB = 11

HANDBOOKS = {
    "acme": [("Refund policy", "Annual plans are refundable within 30 days of purchase. Monthly plans are not "
              "refundable. Refunds are issued to the original payment method within 5 business days."),
             ("Chargebacks", "Escalate every chargeback to the billing team within one business day and freeze "
              "the account until the dispute is resolved.")],
    "globex": [("Database failover", "Promote the replica, rotate the connection string, then page the on-call "
                "DBA if replication lag exceeds 30 seconds."),
               ("Disk pressure", "When a volume passes 85 percent, expand it online and open an OPS ticket.")],
}
QUESTIONS = {"acme": "Is an annual plan refundable after two weeks?",
             "globex": "What do we do when replication lag is high during failover?"}


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _postgres_env() -> dict[str, str]:
    values = {"POSTGRES_HOST": "localhost", "POSTGRES_PORT": "5432", "POSTGRES_USER": "stagehand",
              "POSTGRES_PASSWORD": "stagehand"}
    env_file = REPO / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() in values:
                values[key.strip()] = value.strip().strip("'\"")
    values.update({k: os.environ[k] for k in values if k in os.environ})
    return values


def _http(method: str, url: str, body: Any = None, headers: dict[str, str] | None = None,
          raw: bytes | None = None) -> tuple[int, Any]:
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def _wait(check: Any, what: str, timeout: float = 60) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except Exception:  # noqa: BLE001 - not ready yet
            pass
        time.sleep(0.2)
    raise TimeoutError(what)


class Stack:
    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir
        self.procs: list[subprocess.Popen] = []
        self.mock_port, self.api_port = _port(), _port()
        self.mock = f"http://127.0.0.1:{self.mock_port}"
        self.api = f"http://127.0.0.1:{self.api_port}"
        self.admin_token = secrets.token_hex(12)
        self.tokens = {t: {s: secrets.token_hex(12) for s in ("helpdesk", "docstore", "knowledge")}
                       for t in ("acme", "globex")}
        self.base_env = {**os.environ, **_postgres_env(), "DATABASE_URL": "", "POSTGRES_DB": DEMO_DB,
                         "REDIS_URL": f"{os.environ.get('DEMO_REDIS_BASE', 'redis://localhost:6379')}/{REDIS_DB}",
                         "APP_ENV": "development", "TRACE_STORAGE": "postgres", "CLICKHOUSE_ENABLED": "false",
                         "MODEL_PROVIDER": "mock", "CHEAP_MODEL_NAME": "", "STRONG_MODEL_NAME": "",
                         "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "STAGEHAND_FAULTS": "",
                         "JWT_SECRET_KEY": secrets.token_hex(32), "AUTH_RATE_LIMIT_PER_MINUTE": "1000",
                         "INTEGRATIONS_FILE": "", "TOOL_CATALOG_EXTRA": ""}

    def _spawn(self, name: str, args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen:
        log = open(self.workdir / f"{name}.log", "w")  # noqa: SIM115 - closed with the process
        p = subprocess.Popen(args, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        self.procs.append(p)
        return p

    def start(self) -> None:
        # 1. Mock systems, with their own credentials.
        cfg = {"admin_token": self.admin_token, "tenants": {
            "acme": {"tokens": self.tokens["acme"], "priorities": ["P1", "P2", "P3", "P4"]},
            "globex": {"tokens": self.tokens["globex"]}}}
        (self.workdir / "tenants.json").write_text(json.dumps(cfg))
        self._spawn("mock", [sys.executable, "demos/mock_enterprise/server.py", "--port", str(self.mock_port),
                             "--config", str(self.workdir / "tenants.json")], WORKER_ROOT, dict(os.environ))
        _wait(lambda: _http("GET", f"{self.mock}/health")[0] == 200, "mock systems")

        # 2. Connections: the repo's example file, pointed at this mock instance.
        example = json.loads((REPO / "infra" / "integrations" / "example.json").read_text())
        for conn in example["connections"]:
            conn["base_url"] = conn["base_url"].replace("http://127.0.0.1:8090", self.mock)
        integrations = self.workdir / "integrations.json"
        integrations.write_text(json.dumps(example, indent=2))
        catalog = self.workdir / "deployment_tools.json"
        subprocess.run([sys.executable, "-m", "worker.tools.export_catalog", "--integrations", str(integrations),
                        "--out", str(catalog)], cwd=WORKER_ROOT, check=True, capture_output=True)
        secrets_env = {f"{t.upper()}_{s.upper()}_TOKEN": tok for t, by in self.tokens.items() for s, tok in by.items()}

        # 3. Isolated database and Redis DB.
        reset = f"""
import os, redis, sqlalchemy as sa
from sqlalchemy.engine import URL
db = os.environ["POSTGRES_DB"]; assert db.endswith("_demo"), db
url = URL.create("postgresql+psycopg2", username=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                 host=os.environ["POSTGRES_HOST"], port=int(os.environ["POSTGRES_PORT"]), database="postgres")
eng = sa.create_engine(url, isolation_level="AUTOCOMMIT")
with eng.connect() as c:
    c.execute(sa.text(f'DROP DATABASE IF EXISTS "{{db}}" WITH (FORCE)')); c.execute(sa.text(f'CREATE DATABASE "{{db}}"'))
r = os.environ["REDIS_URL"]; assert r.endswith("/{REDIS_DB}"), r; redis.Redis.from_url(r).flushdb()
"""
        subprocess.run([API_PY, "-c", reset], cwd=API_ROOT, env=self.base_env, check=True, capture_output=True)
        subprocess.run([API_PY, "-m", "alembic", "upgrade", "head"], cwd=API_ROOT, env=self.base_env, check=True,
                       capture_output=True)

        # 4. API (knows the deployment's tools) and a worker (holds the credentials).
        self._spawn("api", [API_PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port",
                            str(self.api_port)], API_ROOT, {**self.base_env, "TOOL_CATALOG_EXTRA": str(catalog)})
        _wait(lambda: _http("GET", f"{self.api}/health")[0] == 200, "API")
        self._spawn("worker", [sys.executable, "-m", "worker.main"], WORKER_ROOT,
                    {**self.base_env, **secrets_env, "INTEGRATIONS_FILE": str(integrations),
                     "LEASE_TTL_SECONDS": "4", "HEARTBEAT_INTERVAL_SECONDS": "1", "VISIBILITY_TIMEOUT_MS": "4000"})
        _wait(lambda: "consuming stream" in (self.workdir / "worker.log").read_text(), "worker", 60)

    def stop(self, drop: bool = True) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
        if drop:
            drop_sql = """
import os, redis, sqlalchemy as sa
from sqlalchemy.engine import URL
db = os.environ["POSTGRES_DB"]; assert db.endswith("_demo"), db
url = URL.create("postgresql+psycopg2", username=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                 host=os.environ["POSTGRES_HOST"], port=int(os.environ["POSTGRES_PORT"]), database="postgres")
with sa.create_engine(url, isolation_level="AUTOCOMMIT").connect() as c:
    c.execute(sa.text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
redis.Redis.from_url(os.environ["REDIS_URL"]).flushdb()
"""
            subprocess.run([API_PY, "-c", drop_sql], cwd=API_ROOT, env=self.base_env, capture_output=True)

    # helpers
    def admin(self, path: str, body: Any = None) -> Any:
        return _http("POST" if body is not None else "GET", self.mock + path, body,
                     {"X-Admin-Token": self.admin_token})[1]


class Client:
    def __init__(self, base: str) -> None:
        self.base, self.token = base, ""

    def __call__(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        return _http(method, self.base + path, body, {"Authorization": f"Bearer {self.token}"} if self.token else {})

    def run(self, workflow_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        status, run = self("POST", f"/workflows/{workflow_id}/run", {"input": payload})
        assert status == 201, (status, run)
        return self.wait(run["id"])

    def wait(self, run_id: str, timeout: float = 90) -> dict[str, Any]:
        return _wait(lambda: (lambda r: r if r["status"] not in ("queued", "running") else None)(
            self("GET", f"/runs/{run_id}")[1]), f"run {run_id}", timeout)

    def events(self, run_id: str) -> list[dict[str, Any]]:
        time.sleep(0.7)  # batched history writer
        return self("GET", f"/runs/{run_id}/trace")[1]


def _node(nid: str, kind: str, x: int, **config: Any) -> dict[str, Any]:
    return {"id": nid, "type": kind, "position": {"x": x, "y": 0}, "config": {"label": nid, **config}}


def _flow(name: str, *middle: dict[str, Any]) -> dict[str, Any]:
    nodes = [_node("in", "input", 0), *middle, _node("out", "output", 900)]
    ids = [n["id"] for n in nodes]
    return {"name": name, "graph": {"nodes": nodes, "edges": [{"id": f"{a}-{b}", "source": a, "target": b}
                                                             for a, b in zip(ids, ids[1:])]}}


def support_agent(customer: str) -> dict[str, Any]:
    """One design; the customer is a parameter that selects connections."""
    return _flow(f"{customer}: answer and escalate", _node(
        "agent", "agent", 300, prompt="Answer from the knowledge base; open a ticket for follow-up.",
        modelPolicy="cheap", executionMode="tools", maxRetries=0,
        allowedTools=[f"{customer}_kb__search", f"{customer}_desk__create_ticket"],
        # Deterministic stand-in for a model's tool choices (mock provider).
        mockPlan=[{"tool": f"{customer}_kb__search", "args": {"query": QUESTIONS[customer], "top_k": 2}},
                  {"tool": f"{customer}_desk__create_ticket",
                   "args": {"title": f"Follow-up: {QUESTIONS[customer]}", "severity": "high",
                            "description": "Customer asked; knowledge base consulted."}},
                  {"final": "Answered from the knowledge base and escalated."}]))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true", help="keep the demo database and logs")
    ap.add_argument("--out", default=str(RESULTS / "enterprise_demo.json"))
    args = ap.parse_args()
    workdir = Path(tempfile.mkdtemp(prefix="stagehand-enterprise-demo-"))
    stack = Stack(workdir)
    result: dict[str, Any] = {}
    print(f"logs: {workdir}")
    try:
        stack.start()
        api = Client(stack.api)
        status, auth = api("POST", "/auth/signup", {"name": "Demo", "email": f"demo-{secrets.token_hex(4)}@example.com",
                                                    "password": "enterprise demo password"})
        assert status == 201, auth
        api.token = auth["access_token"]

        def create(flow: dict[str, Any]) -> str:
            status, wf = api("POST", "/workflows", flow)
            assert status == 201, (status, wf)
            return wf["id"]

        # 1. Ingestion, with a lost response on Globex's (lookup-class) document store.
        stack.admin("/_admin/faults", {"tenant": "globex", "op": "ingest_document", "modes": ["lost_response"]})
        ingests = []
        for customer, docs in HANDBOOKS.items():
            wf = create(_flow(f"{customer}: ingest", _node("ingest", "tool", 300,
                                                           toolName=f"{customer}_docs__ingest_document",
                                                           title="{{title}}", text="{{text}}")))
            for title, text in docs:
                run = api.run(wf, {"title": title, "text": text})
                ingests.append({"customer": customer, "title": title, "status": run["status"]})

        # 2. The same agent design, per customer; a lost response on Acme's ticket create.
        stack.admin("/_admin/faults", {"tenant": "acme", "op": "create_ticket", "modes": ["lost_response"]})
        agents = {}
        for customer in HANDBOOKS:
            run = api.run(create(support_agent(customer)), {"question": QUESTIONS[customer]})
            events = api.events(run["id"])
            agents[customer] = {
                "status": run["status"], "error": run.get("error_message"),
                "tools_called": [e["tool_name"] for e in events if e["event_type"] == "tool_called"],
                "retries": sum(1 for e in events if e["event_type"] == "retry_scheduled"),
                "receipts_reused": sum(1 for e in events if e["event_type"] == "tool_receipt_reused"),
            }

        # 3. A ticket opened inside Acme's helpdesk starts a Stagehand run by webhook.
        triage = create(_flow("acme: triage new tickets", _node("search", "tool", 300, toolName="acme_kb__search",
                                                                 query="{{ticket.subject}}", top_k=1)))
        _, hook = api("POST", f"/workflows/{triage}/webhook")
        stack.admin("/_admin/webhook", {"tenant": "acme", "url": stack.api + hook["url_path"], "secret": hook["secret"]})
        _http("POST", f"{stack.mock}/acme/helpdesk/v1/tickets",
              {"subject": "Customer asks about chargebacks", "priority": "P3", "queue": "ACME-SUP"},
              {"Authorization": f"Bearer {stack.tokens['acme']['helpdesk']}", "Idempotency-Key": "human-1"})
        delivered = _wait(lambda: stack.admin("/_admin/state")["webhook_deliveries"], "webhook delivery", 30)
        _, runs = api("GET", f"/runs?workflow_id={triage}")
        webhook_run = api.wait(runs[0]["id"])
        # Redelivery of the same event (as a sender's retry would do): no new run.
        ticket = next(t for t in stack.admin("/_admin/state")["tickets"] if t["subject"].startswith("Customer asks"))
        body = json.dumps({"event": "ticket.created", "tenant": "acme", "ticket": {
            k: ticket[k] for k in ("id", "number", "subject", "body", "priority", "queue")}}).encode()
        ts = str(int(time.time()))
        sig = "v1=" + hmac.new(hook["secret"].encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        redelivery = _http("POST", stack.api + hook["url_path"], raw=body, headers={
            "X-Stagehand-Event-Id": f"ticket.created:{ticket['id']}", "X-Stagehand-Timestamp": ts,
            "X-Stagehand-Signature": sig})
        _, runs_after = api("GET", f"/runs?workflow_id={triage}")
        nodes = {n["node_id"]: n for n in api("GET", f"/runs/{webhook_run['id']}/nodes")[1]}
        passages = (((nodes.get("search") or {}).get("output") or {}).get("result") or {}).get("passages") or []

        state = stack.admin("/_admin/state")
        result.update({
            "ingestion": ingests,
            "documents_per_customer": {c: sum(1 for d in state["documents"] if d["tenant"] == c) for c in HANDBOOKS},
            "agent_runs": agents,
            "tickets": [{k: t[k] for k in ("tenant", "subject", "priority", "queue", "tags")} for t in state["tickets"]],
            "target_log": [{k: e[k] for k in ("tenant", "op", "outcome")} for e in state["log"]],
            "webhook": {"delivery_status": [d["status"] for d in delivered], "run_status": webhook_run["status"],
                        "top_passage": passages[0]["title"] if passages else None,
                        "redelivery": redelivery[1], "runs_for_workflow": len(runs_after)},
        })
    finally:
        stack.stop(drop=not args.keep)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str) + "\n")
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
