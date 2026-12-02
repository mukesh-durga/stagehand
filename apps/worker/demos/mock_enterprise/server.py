"""Local mock enterprise systems for connector development and tests.

One process, standard library only, in-memory SQLite. Per *tenant* (a
customer) it serves three systems under ``/<tenant>/<system>``:

* ``helpdesk``  ticket management. ``POST /v1/tickets`` deduplicates by the
  ``Idempotency-Key`` header (same key + same body → the same ticket,
  ``replayed: true``; same key + different body → 409). Each tenant has its own
  priority scheme; other values are rejected (422).
* ``docstore``  document ingestion. ``POST /v1/documents`` has **no**
  idempotency keys (like many legacy APIs), but ``GET
  /v1/documents?external_ref=`` finds what was ingested.
* ``knowledge`` retrieval. ``POST /v1/search`` ranks chunks of the tenant's
  ingested documents (BM25).

Contract behaviours connectors rely on:

* Auth: ``Authorization: Bearer <token>`` per tenant and system (401 / 403).
* Deadlines: a request carrying ``X-Request-Deadline`` (epoch ms) is not
  applied if it is received, or would be applied, after that time
  (408 ``deadline_exceeded``).
* 503 is only returned before anything is applied.

Faults are scripted per tenant and operation through ``POST /_admin/faults``
(admin token): ``unavailable``, ``rate_limited``, ``server_error`` (500, not
applied), ``lost_response`` (applied, connection closed), ``slow_apply:<ms>``
(waits, then applies only if still before the deadline),
``slow_response:<ms>`` (applied, answer delayed).

Helpdesk tickets can trigger a signed webhook (``POST /_admin/webhook``), e.g.
to start a Stagehand workflow.

This simulates systems for local development. It is not, and does not imitate,
any commercial product.

Run: ``python demos/mock_enterprise/server.py --port 8090 --config tenants.json``
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

SYSTEMS = ("helpdesk", "docstore", "knowledge")
_WORD = re.compile(r"[a-z0-9]+")


@dataclass
class Tenant:
    name: str
    tokens: dict[str, str]  # system -> bearer token
    priorities: list[str] = field(default_factory=lambda: ["low", "normal", "high", "urgent"])
    webhook_url: str | None = None
    webhook_secret: str | None = None


class HttpError(Exception):
    def __init__(self, status: int, error: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(error)
        self.status, self.error, self.headers = status, error, headers or {}


class LostResponse(Exception):
    """Applied; drop the connection without answering."""


class State:
    def __init__(self, tenants: dict[str, Tenant], admin_token: str) -> None:
        self.tenants = tenants
        self.admin_token = admin_token
        self.lock = threading.RLock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE tickets (id TEXT PRIMARY KEY, tenant TEXT, number INTEGER, subject TEXT, body TEXT,
                                  priority TEXT, queue TEXT, tags TEXT, status TEXT, created REAL);
            CREATE TABLE idem (tenant TEXT, key TEXT, body_hash TEXT, ticket_id TEXT, PRIMARY KEY (tenant, key));
            CREATE TABLE documents (id TEXT PRIMARY KEY, tenant TEXT, collection TEXT, title TEXT,
                                    external_ref TEXT, chunks INTEGER, created REAL);
            CREATE TABLE chunks (document_id TEXT, tenant TEXT, collection TEXT, title TEXT, text TEXT);
        """)
        self.faults: dict[tuple[str, str], list[str]] = {}
        self.log: list[dict[str, Any]] = []  # every request: tenant, op, outcome
        self.webhook_deliveries: list[dict[str, Any]] = []

    def next_fault(self, tenant: str, op: str) -> str | None:
        with self.lock:
            queue = self.faults.get((tenant, op)) or []
            return queue.pop(0) if queue else None

    def record(self, tenant: str, op: str, outcome: str) -> None:
        with self.lock:
            self.log.append({"tenant": tenant, "op": op, "outcome": outcome, "at": time.time()})


# --- systems ---------------------------------------------------------------------------------


def _check_deadline(headers: Any) -> None:
    raw = headers.get("X-Request-Deadline")
    if raw and time.time() * 1000 > int(raw):
        raise HttpError(408, "deadline_exceeded")


def _apply_faults_before(state: State, tenant: str, op: str, headers: Any) -> str | None:
    fault = state.next_fault(tenant, op)
    if fault == "unavailable":
        raise HttpError(503, "unavailable", {"Retry-After": "0"})
    if fault == "rate_limited":
        raise HttpError(429, "rate_limited", {"Retry-After": "1"})
    if fault == "server_error":
        raise HttpError(500, "internal_error")
    if fault and fault.startswith("slow_apply:"):
        time.sleep(int(fault.split(":")[1]) / 1000)
    return fault


def _after_apply(fault: str | None) -> None:
    if fault == "lost_response":
        raise LostResponse()
    if fault and fault.startswith("slow_response:"):
        time.sleep(int(fault.split(":")[1]) / 1000)


def _ticket_row(row: tuple) -> dict[str, Any]:
    keys = ("id", "tenant", "number", "subject", "body", "priority", "queue", "tags", "status", "created")
    d = dict(zip(keys, row))
    d["tags"] = json.loads(d["tags"])
    return d


def create_ticket(state: State, tenant: Tenant, body: dict[str, Any], headers: Any) -> tuple[int, dict]:
    _check_deadline(headers)
    fault = _apply_faults_before(state, tenant.name, "create_ticket", headers)
    subject = str(body.get("subject") or "").strip()
    priority = body.get("priority")
    if not subject or len(subject) > 200:
        raise HttpError(422, "subject is required (≤ 200 chars)")
    if priority not in tenant.priorities:
        raise HttpError(422, f"priority must be one of {tenant.priorities}")
    key = headers.get("Idempotency-Key")
    body_hash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with state.lock:
        _check_deadline(headers)  # at the moment of applying
        if key:
            prior = state.db.execute("SELECT body_hash, ticket_id FROM idem WHERE tenant=? AND key=?",
                                     (tenant.name, key)).fetchone()
            if prior:
                if prior[0] != body_hash:
                    raise HttpError(409, "idempotency_key_reused_with_different_request")
                row = state.db.execute("SELECT * FROM tickets WHERE id=?", (prior[1],)).fetchone()
                state.record(tenant.name, "create_ticket", "replayed")
                return 200, {**_ticket_row(row), "replayed": True}
        number = (state.db.execute("SELECT max(number) FROM tickets WHERE tenant=?",
                                   (tenant.name,)).fetchone()[0] or 1000) + 1
        tid = uuid.uuid4().hex[:12]
        state.db.execute("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (tid, tenant.name, number, subject, str(body.get("body") or ""), priority,
                          str(body.get("queue") or "support"), json.dumps(body.get("tags") or []), "open",
                          time.time()))
        if key:
            state.db.execute("INSERT INTO idem VALUES (?,?,?,?)", (tenant.name, key, body_hash, tid))
        state.record(tenant.name, "create_ticket", "applied")
        row = state.db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    ticket = _ticket_row(row)
    _send_webhook(state, tenant, ticket)
    _after_apply(fault)
    return 201, {**ticket, "replayed": False}


def get_ticket(state: State, tenant: Tenant, ticket_id: str) -> tuple[int, dict]:
    with state.lock:
        row = state.db.execute("SELECT * FROM tickets WHERE id=? AND tenant=?", (ticket_id, tenant.name)).fetchone()
    if not row:
        raise HttpError(404, "ticket not found")
    return 200, _ticket_row(row)


def _chunks(text: str, size: int = 60) -> list[str]:
    words = text.split()
    return [" ".join(words[i:i + size]) for i in range(0, len(words), size)] or [text]


def ingest(state: State, tenant: Tenant, body: dict[str, Any], headers: Any) -> tuple[int, dict]:
    _check_deadline(headers)
    fault = _apply_faults_before(state, tenant.name, "ingest_document", headers)
    collection, title, text = body.get("collection"), body.get("title"), body.get("text")
    if not collection or not title or not text:
        raise HttpError(422, "collection, title and text are required")
    with state.lock:
        _check_deadline(headers)
        did = uuid.uuid4().hex[:12]
        parts = _chunks(str(text))
        state.db.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?)",
                         (did, tenant.name, collection, title, str(body.get("external_ref") or ""), len(parts),
                          time.time()))
        state.db.executemany("INSERT INTO chunks VALUES (?,?,?,?,?)",
                             [(did, tenant.name, collection, title, p) for p in parts])
        state.record(tenant.name, "ingest_document", "applied")
    _after_apply(fault)
    return 201, {"id": did, "collection": collection, "chunks": len(parts), "external_ref": body.get("external_ref")}


def find_documents(state: State, tenant: Tenant, external_ref: str) -> tuple[int, dict]:
    with state.lock:
        rows = state.db.execute(
            "SELECT id, collection, chunks, external_ref FROM documents WHERE tenant=? AND external_ref=?",
            (tenant.name, external_ref)).fetchall()
    return 200, {"documents": [dict(zip(("id", "collection", "chunks", "external_ref"), r)) for r in rows]}


def search(state: State, tenant: Tenant, body: dict[str, Any], headers: Any) -> tuple[int, dict]:
    _apply_faults_before(state, tenant.name, "search", headers)
    query, collection = str(body.get("query") or ""), body.get("collection")
    top_k = max(1, min(int(body.get("top_k") or 3), 20))
    with state.lock:
        rows = state.db.execute("SELECT document_id, title, text FROM chunks WHERE tenant=? AND collection=?",
                                (tenant.name, collection)).fetchall()
    docs = [(d, t, x, Counter(_WORD.findall(f"{t} {x}".lower()))) for d, t, x in rows]  # title + text
    if not docs:
        return 200, {"results": []}
    avg = sum(sum(c.values()) for *_, c in docs) / len(docs)
    terms = set(_WORD.findall(query.lower()))
    df = {t: sum(1 for *_, c in docs if t in c) for t in terms}
    scored = []
    for d, title, text, counts in docs:
        length = sum(counts.values())
        score = 0.0
        for t in terms:
            if counts[t]:
                idf = math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * counts[t] * 2.2 / (counts[t] + 1.2 * (0.25 + 0.75 * length / avg))
        if score > 0:
            scored.append({"document_id": d, "title": title, "text": text, "score": round(score, 4)})
    scored.sort(key=lambda r: -r["score"])
    return 200, {"results": scored[:top_k]}


def _send_webhook(state: State, tenant: Tenant, ticket: dict[str, Any]) -> None:
    if not tenant.webhook_url or not tenant.webhook_secret:
        return
    body = json.dumps({"event": "ticket.created", "tenant": tenant.name,
                       "ticket": {k: ticket[k] for k in ("id", "number", "subject", "body", "priority", "queue")}}
                      ).encode()
    ts = str(int(time.time()))
    sig = hmac.new(tenant.webhook_secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(tenant.webhook_url, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Stagehand-Event-Id": f"ticket.created:{ticket['id']}",
        "X-Stagehand-Timestamp": ts, "X-Stagehand-Signature": f"v1={sig}"})

    def deliver() -> None:
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                status = resp.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except OSError as exc:
            status = str(exc)
        with state.lock:
            state.webhook_deliveries.append({"ticket": ticket["id"], "status": status})

    threading.Thread(target=deliver, daemon=True).start()


# --- HTTP plumbing -----------------------------------------------------------------------------


def make_handler(state: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:  # quiet
            pass

        def _send(self, status: int, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                raise HttpError(413, "body too large")
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError as exc:
                raise HttpError(400, "invalid JSON") from exc
            if not isinstance(data, dict):
                raise HttpError(400, "expected a JSON object")
            return data

        def _handle(self, method: str) -> None:
            try:
                status, payload = self._route(method)
                self._send(status, payload)
            except LostResponse:
                self.close_connection = True
                self.connection.shutdown(2)
            except HttpError as exc:
                self._send(exc.status, {"error": exc.error}, exc.headers)

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def _admin(self, path: str, method: str) -> tuple[int, dict]:
            if not hmac.compare_digest(self.headers.get("X-Admin-Token", ""), state.admin_token):
                raise HttpError(401, "admin token required")
            if path == "/_admin/faults" and method == "POST":
                b = self._body()
                with state.lock:
                    state.faults[(b["tenant"], b["op"])] = list(b.get("modes") or [])
                return 200, {"ok": True}
            if path == "/_admin/webhook" and method == "POST":
                b = self._body()
                t = state.tenants[b["tenant"]]
                t.webhook_url, t.webhook_secret = b.get("url"), b.get("secret")
                return 200, {"ok": True}
            if path == "/_admin/state" and method == "GET":
                with state.lock:
                    tickets = [_ticket_row(r) for r in state.db.execute("SELECT * FROM tickets")]
                    docs = state.db.execute("SELECT id, tenant, collection, title, external_ref FROM documents"
                                            ).fetchall()
                    return 200, {"tickets": tickets,
                                 "documents": [dict(zip(("id", "tenant", "collection", "title", "external_ref"), d))
                                               for d in docs],
                                 "log": list(state.log), "webhook_deliveries": list(state.webhook_deliveries)}
            raise HttpError(404, "not found")

        def _route(self, method: str) -> tuple[int, dict]:
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            if path == "/health":
                return 200, {"ok": True}
            if path.startswith("/_admin/"):
                return self._admin(path, method)
            segs = path.strip("/").split("/")
            if len(segs) < 3 or segs[0] not in state.tenants or segs[1] not in SYSTEMS:
                raise HttpError(404, "not found")
            tenant, system, rest = state.tenants[segs[0]], segs[1], "/" + "/".join(segs[2:])
            auth = self.headers.get("Authorization", "")
            if not auth.startswith("Bearer "):
                raise HttpError(401, "missing bearer token")
            if not hmac.compare_digest(auth[7:], tenant.tokens.get(system, "")):
                raise HttpError(403, "token not valid for this tenant and system")
            if system == "helpdesk":
                if rest == "/v1/tickets" and method == "POST":
                    return create_ticket(state, tenant, self._body(), self.headers)
                m = re.fullmatch(r"/v1/tickets/([A-Za-z0-9_-]+)", rest)
                if m and method == "GET":
                    return get_ticket(state, tenant, m.group(1))
            if system == "docstore":
                if rest == "/v1/documents" and method == "POST":
                    return ingest(state, tenant, self._body(), self.headers)
                if rest == "/v1/documents" and method == "GET":
                    return find_documents(state, tenant, (query.get("external_ref") or [""])[0])
            if system == "knowledge" and rest == "/v1/search" and method == "POST":
                return search(state, tenant, self._body(), self.headers)
            raise HttpError(404, "not found")

    return Handler


def load_config(data: dict[str, Any]) -> State:
    tenants = {name: Tenant(name=name, tokens=dict(t["tokens"]), priorities=list(t.get("priorities") or
                            ["low", "normal", "high", "urgent"])) for name, t in data["tenants"].items()}
    return State(tenants, data["admin_token"])


def serve(state: State, host: str = "127.0.0.1", port: int = 0) -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = ThreadingHTTPServer((host, port), make_handler(state))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, thread


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--config", required=True, help="JSON: {admin_token, tenants: {name: {tokens, priorities}}}")
    args = ap.parse_args()
    with open(args.config) as f:
        state = load_config(json.load(f))
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    server.daemon_threads = True
    print(f"mock enterprise systems on http://{args.host}:{server.server_address[1]} "
          f"(tenants: {', '.join(state.tenants)})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
