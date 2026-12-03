"""Security regression tests: tenant isolation (IDOR), authn, rate limits, hardening."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from app.config import Settings, get_settings
from app.core import hardening
from app.db.models.eval import EvalResult
from app.db.models.routing import RoutingDecision
from app.db.models.run import NodeExecution, WorkflowRun
from app.db.models.tool_receipt import ToolReceipt
from app.db.models.usage import UsageEvent
from app.db.redis import get_redis
from app.main import app
from app.services import run_service

from .conftest import FakeRedis, make_user
from .test_runs import _create_workflow


@pytest.fixture
def victim(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> dict:
    """Workflow + run (with every child resource) owned by the default user."""
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    run = db_session.get(WorkflowRun, uuid.UUID(run_id))
    run.status = "needs_reconciliation"
    rec = ToolReceipt(
        idempotency_key=f"stagehand:{run_id}:t:0", run_id=run.id, node_id="t",
        invocation_id=f"{run_id}:t:0", tool_name="mock_send_notification",
        input_fingerprint="0" * 64, state="unknown", attempts_json=[],
        reconciliation_state="required", fencing_token=1,
    )
    db_session.add_all([
        rec,
        NodeExecution(run_id=run.id, workflow_version_id=run.workflow_version_id, node_id="t",
                      node_type="tool", invocation_id="x", status="needs_reconciliation",
                      attempts_json=[], depends_on=[], checkpoint_json={}),
        EvalResult(run_id=run.id, workflow_id=run.workflow_id, workflow_version_id=run.workflow_version_id,
                   eval_type="latency", success_score=1.0, passed=True, metadata_json={}),
        UsageEvent(run_id=run.id, workflow_id=run.workflow_id, workflow_version_id=run.workflow_version_id,
                   event_type="run_completed", quantity=1, metadata_json={}),
        # Phase 18: routing statistics are aggregates of the decision log
        RoutingDecision(run_id=run.id, node_id="a", workflow_id=run.workflow_id, route_key=f"{wf['id']}:v:a",
                        policy="ucb1", selected_model="m", outcome="completed", reward=1.0, quality=1.0),
    ])
    db_session.commit()
    return {"wf": wf["id"], "run": run_id, "receipt": str(rec.id), "route_key": f"{wf['id']}:v:a"}


@pytest.fixture
def attacker(anon_client: TestClient, db_session: Session):
    """A second, unrelated user. Uses the same TestClient with its own header."""
    _, token = make_user(db_session, "attacker@example.com")
    return {"Authorization": f"Bearer {token}"}


def test_other_users_resources_are_not_found(client: TestClient, victim: dict, attacker: dict) -> None:
    wf, run, rid = victim["wf"], victim["run"], victim["receipt"]
    probes = [
        ("GET", f"/workflows/{wf}", None),
        ("PUT", f"/workflows/{wf}", {"name": "pwned"}),
        ("DELETE", f"/workflows/{wf}", None),
        ("GET", f"/workflows/{wf}/versions", None),
        ("POST", f"/workflows/{wf}/run", {"input": {}}),
        ("GET", f"/runs/{run}", None),
        ("POST", f"/runs/{run}/replay", None),
        ("GET", f"/runs/{run}/replays", None),
        ("GET", f"/runs/{run}/trace", None),
        ("GET", f"/runs/{run}/nodes", None),
        ("POST", f"/runs/{run}/eval", {"eval_types": ["latency"]}),
        ("GET", f"/runs/{run}/evals", None),
        ("POST", f"/runs/{run}/cancel", None),
        ("GET", f"/runs/{run}/tool-receipts", None),
        ("POST", f"/runs/{run}/tool-receipts/{rid}/resolve", {"outcome": "succeeded"}),
        ("POST", f"/runs/{run}/resume", None),
    ]
    for method, path, body in probes:
        resp = client.request(method, path, json=body, headers=attacker)
        assert resp.status_code == 404, (method, path, resp.status_code)
    # Nothing was changed by the attempts.
    owner = client.get(f"/runs/{run}").json()
    assert owner["status"] == "needs_reconciliation"
    assert client.get(f"/runs/{run}/tool-receipts").json()[0]["reconciliation_state"] == "required"


def test_diff_requires_both_runs(client: TestClient, victim: dict, attacker: dict, fake_redis: FakeRedis) -> None:
    other_wf = client.post(
        "/workflows",
        headers=attacker,
        json={"name": "mine", "graph": {
            "nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
                      {"id": "out", "type": "output", "position": {"x": 1, "y": 0}, "config": {}}],
            "edges": [{"id": "e", "source": "in", "target": "out"}]}},
    ).json()
    own_run = client.post(f"/workflows/{other_wf['id']}/run", json={"input": {}}, headers=attacker).json()
    resp = client.get(f"/runs/{own_run['id']}/diff/{victim['run']}", headers=attacker)
    assert resp.status_code == 404


def test_listings_are_scoped_to_owner(client: TestClient, victim: dict, attacker: dict) -> None:
    assert client.get("/workflows", headers=attacker).json() == []
    assert client.get("/runs", headers=attacker).json() == []
    assert client.get("/routing/stats", headers=attacker).json() == []
    assert client.get(f"/routing/stats/{victim['route_key']}", headers=attacker).json() == []
    assert client.get("/usage/events", headers=attacker).json() == []
    assert client.get("/usage/summary", headers=attacker).json()["total_runs"] == 0
    # Resetting "all" stats only touches the caller's own rows.
    assert client.post("/routing/stats/reset", headers=attacker).json()["deleted"] == 0
    assert len(client.get("/routing/stats").json()) == 1
    # The owner still sees everything.
    assert len(client.get("/workflows").json()) == 1
    assert client.get("/usage/summary").json()["total_runs"] == 1


def test_websocket_rejects_other_users_run(client: TestClient, victim: dict, attacker: dict) -> None:
    token = attacker["Authorization"].split(" ", 1)[1]
    with pytest.raises(WebSocketDisconnect) as ei:
        with client.websocket_connect(f"/ws/runs/{victim['run']}", subprotocols=["bearer", token]):
            pass
    assert ei.value.code == 4404


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/workflows"), ("POST", "/workflows"), ("GET", "/runs"),
        ("GET", f"/runs/{uuid.uuid4()}"), ("GET", "/tools"), ("GET", "/routing/stats"),
        ("GET", "/usage/summary"), ("GET", "/templates"), ("GET", "/ops/queue"),
        ("POST", f"/workflows/{uuid.uuid4()}/run"), ("POST", "/routing/stats/reset"),
    ],
)
def test_protected_routes_require_authentication(anon_client: TestClient, method: str, path: str) -> None:
    assert anon_client.request(method, path, json={}).status_code == 401


def test_health_stays_public(anon_client: TestClient) -> None:
    assert anon_client.get("/health").status_code == 200


# --- tokens ------------------------------------------------------------------------


def _token(**claims) -> str:
    s = get_settings()
    now = datetime.now(timezone.utc)
    payload = {"sub": str(uuid.uuid4()), "iss": "stagehand", "iat": now, "exp": now + timedelta(minutes=5)}
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, s.jwt_secret_key, algorithm=s.jwt_algorithm)


@pytest.mark.parametrize(
    "token",
    [
        _token(exp=None),  # no expiry
        _token(exp=datetime.now(timezone.utc) - timedelta(seconds=1)),  # expired
        _token(iss="someone-else"),  # wrong issuer
        jwt.encode({"sub": "x", "iss": "stagehand", "exp": 9999999999, "iat": 0}, "wrong-secret", algorithm="HS256"),
        jwt.encode({"sub": "x", "iss": "stagehand", "exp": 9999999999, "iat": 0}, key=None, algorithm="none"),
    ],
)
def test_bad_tokens_are_rejected(anon_client: TestClient, token: str) -> None:
    assert anon_client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_production_requires_strong_secret() -> None:
    with pytest.raises(ValueError):
        Settings(app_env="production", jwt_secret_key="short")
    assert Settings(app_env="production", jwt_secret_key="x" * 40).jwt_secret_key == "x" * 40


# --- rate limits, body size, safe errors ------------------------------------------------


class CountingRedis(FakeRedis):
    def __init__(self) -> None:
        super().__init__()
        self.counts: dict[str, int] = {}

    def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key: str, seconds: int) -> bool:
        return True


def test_auth_endpoints_are_rate_limited(anon_client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(
        hardening, "get_settings", lambda: Settings(rate_limit_enabled=True, auth_rate_limit_per_minute=3)
    )
    # Fixed clock: a minute boundary mid-test would otherwise reset the window (flaky).
    monkeypatch.setattr(hardening, "_now", lambda: 1_800_000_000.0)
    app.dependency_overrides[get_redis] = lambda: CountingRedis()
    shared = CountingRedis()
    app.dependency_overrides[get_redis] = lambda: shared
    try:
        codes = [
            anon_client.post("/auth/signin", json={"email": "a@b.co", "password": "x"}).status_code
            for _ in range(5)
        ]
        assert codes == [401, 401, 401, 429, 429]
        resp = anon_client.post("/auth/signin", json={"email": "a@b.co", "password": "x"})
        assert int(resp.headers["Retry-After"]) <= 60
        assert resp.json()["detail"]["error"] == "rate_limited"
    finally:
        app.dependency_overrides.pop(get_redis, None)


def test_rate_limiter_failure_policy_is_per_scope(client: TestClient, fake_redis: FakeRedis, monkeypatch) -> None:
    """Limiter backend down (the fake has no INCR): auth scopes fail CLOSED (503,
    so an outage is not an unlimited password-guessing window); run creation
    fails OPEN (served; Postgres admission control still bounds it)."""
    monkeypatch.setattr(hardening, "get_settings", lambda: Settings(rate_limit_enabled=True))
    resp = client.post("/auth/signin", json={"email": "a@b.co", "password": "x"})
    assert resp.status_code == 503 and resp.json()["detail"]["error"] == "rate_limiter_unavailable"
    assert resp.headers["retry-after"] == "5"
    assert client.post("/auth/refresh").status_code == 503
    wf = _create_workflow(client)
    run = client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    assert run.status_code in (200, 201, 202), run.text  # served, not blocked
    assert fake_redis.jobs()  # and actually enqueued


def test_oversized_body_is_rejected(client: TestClient) -> None:
    big = {"name": "x", "graph": {"nodes": [], "edges": []}, "description": "a" * 1_100_000}
    assert client.post("/workflows", json=big).status_code == 413


def test_oversized_chunked_body_is_413_not_400(anon_client: TestClient) -> None:
    """Audit A-SEC-4: no Content-Length, so the limit trips mid-read."""
    def chunks():
        for _ in range(30):
            yield b"x" * 50_000

    resp = anon_client.post("/auth/signin", content=chunks(), headers={"content-type": "application/json"})
    assert resp.status_code == 413 and "exceeds" in resp.json()["detail"]
    small = anon_client.post("/auth/signin", content=iter([b'{"email": "a@b.co", ', b'"password": "x"}']),
                             headers={"content-type": "application/json"})
    assert small.status_code == 401  # a small chunked body is still served normally


def test_oversized_graph_and_input_are_rejected(client: TestClient, fake_redis: FakeRedis) -> None:
    nodes = [{"id": f"n{i}", "type": "agent", "position": {"x": 0, "y": 0}, "config": {}} for i in range(101)]
    assert client.post("/workflows", json={"name": "big", "graph": {"nodes": nodes, "edges": []}}).status_code == 422
    wf = _create_workflow(client)
    resp = client.post(f"/workflows/{wf['id']}/run", json={"input": {"blob": "x" * 70_000}})
    assert resp.status_code == 422


def test_unhandled_errors_do_not_leak_details(db_session: Session, test_user, monkeypatch) -> None:
    from app.db.postgres import get_db

    def boom(*a, **k):
        raise RuntimeError("database password is hunter2")

    monkeypatch.setattr(run_service, "list_runs", boom)
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            resp = c.get("/runs", headers={"Authorization": f"Bearer {test_user[1]}", "X-Request-ID": "req-123"})
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert resp.status_code == 500
    assert "hunter2" not in resp.text
    assert resp.json() == {"detail": "Internal server error", "request_id": "req-123"}
    assert resp.headers.get("X-Request-ID") == "req-123"


def test_per_user_run_quota(client: TestClient, fake_redis: FakeRedis, monkeypatch) -> None:
    monkeypatch.setattr(
        run_service, "get_settings",
        lambda: Settings(max_active_runs_per_user=2, max_inflight_runs=1000, max_active_runs_per_workflow=1000),
    )
    wf_a, wf_b = _create_workflow(client), _create_workflow(client)
    assert client.post(f"/workflows/{wf_a['id']}/run", json={"input": {}}).status_code == 201
    assert client.post(f"/workflows/{wf_b['id']}/run", json={"input": {}}).status_code == 201
    resp = client.post(f"/workflows/{wf_b['id']}/run", json={"input": {}})
    assert resp.status_code == 429 and resp.json()["detail"]["scope"] == "user"


def test_graph_rejects_unknown_tools_and_cycles(client: TestClient) -> None:
    base = [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {"id": "out", "type": "output", "position": {"x": 1, "y": 0}, "config": {}}]
    tool = {"id": "t", "type": "tool", "position": {"x": 0, "y": 0}, "config": {"toolName": "shell_exec"}}
    edges = [{"id": "1", "source": "in", "target": "t"}, {"id": "2", "source": "t", "target": "out"}]
    r = client.post("/workflows", json={"name": "x", "graph": {"nodes": [*base, tool], "edges": edges}})
    assert r.status_code == 400 and "unknown tool" in r.json()["detail"]
    a = {"id": "a", "type": "agent", "position": {"x": 0, "y": 0}, "config": {}}
    b = {"id": "b", "type": "agent", "position": {"x": 0, "y": 0}, "config": {}}
    cyc = [{"id": "1", "source": "in", "target": "a"}, {"id": "2", "source": "a", "target": "b"},
           {"id": "3", "source": "b", "target": "a"}, {"id": "4", "source": "b", "target": "out"}]
    r = client.post("/workflows", json={"name": "x", "graph": {"nodes": [*base, a, b], "edges": cyc}})
    assert r.status_code == 400 and "cycle" in r.json()["detail"]


def test_auth_rate_limit_ignores_unverified_authorization_header(anon_client: TestClient, monkeypatch) -> None:
    """Audit A-SEC-1: a random Authorization header used to open a fresh bucket per
    request, allowing unlimited sign-in attempts. Auth endpoints now count per IP."""
    import secrets

    monkeypatch.setattr(
        hardening, "get_settings", lambda: Settings(rate_limit_enabled=True, auth_rate_limit_per_minute=3)
    )
    monkeypatch.setattr(hardening, "_now", lambda: 1_800_000_000.0)
    shared = CountingRedis()
    app.dependency_overrides[get_redis] = lambda: shared
    try:
        codes = [
            anon_client.post(
                "/auth/signin",
                json={"email": "a@b.co", "password": "x"},
                headers={"Authorization": f"Bearer {secrets.token_hex(16)}"},
            ).status_code
            for _ in range(5)
        ]
        assert codes == [401, 401, 401, 429, 429]
    finally:
        app.dependency_overrides.pop(get_redis, None)


def test_rate_limit_identity_uses_verified_subject() -> None:
    """Non-auth scopes count per verified user; forged tokens fall back to the IP."""
    from starlette.requests import Request

    from app.core.security import create_access_token

    def req(auth: str | None) -> Request:
        headers = [(b"authorization", auth.encode())] if auth else []
        return Request({"type": "http", "headers": headers, "client": ("10.0.0.9", 1234)})

    good = create_access_token(subject="user-123", email="u@example.com")
    assert hardening._identity("runs", req(f"Bearer {good}")) == "user:user-123"
    assert hardening._identity("runs", req("Bearer forged.token.value")) == "ip:10.0.0.9"
    assert hardening._identity("runs", req(None)) == "ip:10.0.0.9"
    assert hardening._identity("auth", req(f"Bearer {good}")) == "ip:10.0.0.9"


def test_public_health_checks_do_not_leak_driver_errors(anon_client: TestClient, monkeypatch) -> None:
    """Audit A-SEC-5: /health/* is public; connection errors name hosts and users."""
    from app.api.routes import health

    class Broken:
        def ping(self):
            raise ConnectionError("Error connecting to secret-host.internal:6379 as admin")

    monkeypatch.setattr(health, "get_redis", lambda: Broken())
    body = anon_client.get("/health/redis").json()
    assert body == {"status": "error", "redis": "unavailable"}
    assert "secret-host" not in str(body)


# --- Phase 20: safe logging -----------------------------------------------------------------


def test_logs_never_carry_secret_shaped_text(caplog) -> None:
    import logging

    from app.core import safe_logging

    safe_logging.install()
    log = logging.getLogger("stagehand.test")
    jwt_like = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlLXZhbHVl"
    with caplog.at_level(logging.INFO):
        log.info("calling provider with key %s", "sk-ant-abcdefghijklmnopqrstuvwxyz0123")
        log.warning("auth header was Bearer %s", jwt_like)
        log.info("cookie: stagehand_refresh=Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMzQ1Njc4OTA; Path=/auth")
        try:
            raise ConnectionError("could not connect to postgresql://stagehand:hunter2secret@db:5432/app")
        except ConnectionError:
            log.exception("db down")
    text = caplog.text
    for secret in ("sk-ant-abcdefghij", jwt_like, "Zm9vYmFyYmF6", "hunter2secret"):
        assert secret not in text
    assert "postgresql://stagehand:[REDACTED]@db:5432/app" in text  # still diagnosable
    assert "calling provider with key [REDACTED]" in text


def test_access_log_argument_tuples_survive_scrubbing() -> None:
    """uvicorn's access formatter unpacks record.args; they must stay a tuple."""
    import logging

    from app.core import safe_logging

    safe_logging.install()
    record = logging.getLogRecordFactory()("uvicorn.access", logging.INFO, __file__, 1,
                                           '%s - "%s %s HTTP/%s" %d',
                                           ("127.0.0.1:5000", "GET", "/health", "1.1", 200), None)
    assert record.args == ("127.0.0.1:5000", "GET", "/health", "1.1", 200)
    assert record.getMessage() == '127.0.0.1:5000 - "GET /health HTTP/1.1" 200'


# --- Phase 20: authorization inventory of every route ------------------------------------

_PUBLIC = {
    ("GET", "/health"), ("GET", "/health/db"), ("GET", "/health/redis"), ("GET", "/health/clickhouse"),
    ("POST", "/auth/signup"), ("POST", "/auth/signin"),
    ("POST", "/auth/refresh"), ("POST", "/auth/logout"),  # cookie + CSRF token, checked in the handler
    ("GET", "/metrics"),  # scrape token or admin, checked in the handler
    ("POST", "/hooks/{endpoint_id}"),  # HMAC signature, checked in the handler (tests/test_webhooks.py)
    ("GET", "/openapi.json"), ("GET", "/docs"), ("GET", "/docs/oauth2-redirect"), ("GET", "/redoc"),
}
_ADMIN = {("GET", "/ops/queue"), ("GET", "/ops/workers"), ("POST", "/artifacts/maintenance/purge")}


def _route_inventory() -> list[tuple[str, str, str]]:
    def leaves(routes):
        for r in routes:
            if type(r).__name__ == "_IncludedRouter":
                yield from r.effective_candidates()
            else:
                yield r

    out = []
    for r in leaves(app.routes):
        methods = getattr(r, "methods", None)
        if not methods:
            continue  # the WebSocket route: authenticated in its handler (tests/test_ws.py)
        deps: set[str] = set()

        def walk(d) -> None:
            for x in d.dependencies:
                deps.add(getattr(x.call, "__name__", ""))
                walk(x)

        if getattr(r, "dependant", None) is not None:
            walk(r.dependant)
        kind = "admin" if "require_admin" in deps else "user" if "get_current_user" in deps else "public"
        for m in methods - {"HEAD"}:
            out.append((m, r.path, kind))
    return out


def test_every_route_is_authenticated_unless_explicitly_public() -> None:
    inventory = _route_inventory()
    assert len(inventory) > 40  # the enumeration really sees the routers
    unexpected_public = {(m, p) for m, p, k in inventory if k == "public"} - _PUBLIC
    assert not unexpected_public, f"routes without authentication: {unexpected_public}"
    assert {(m, p) for m, p, k in inventory if k == "admin"} == _ADMIN


def test_anonymous_requests_to_every_protected_route_get_401(anon_client: TestClient) -> None:
    for method, path, kind in _route_inventory():
        if kind == "public":
            continue
        concrete = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        resp = anon_client.request(method, concrete, json={})
        assert resp.status_code == 401, (method, path, resp.status_code)


def test_ordinary_users_get_403_from_every_admin_route(client: TestClient, fake_redis) -> None:
    for method, path, kind in _route_inventory():
        if kind == "admin":
            assert client.request(method, path).status_code == 403, path
