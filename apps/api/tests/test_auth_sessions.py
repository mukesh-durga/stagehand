"""Sessions, refresh-token rotation, revocation, CSRF and roles (Phase 20)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from app.api.routes.auth import REFRESH_COOKIE
from app.config import Settings, get_settings
from app.core import hardening
from app.core.security import create_access_token
from app.db.models.user import AuthSession, RefreshToken, User
from app.services import auth_service

from .conftest import make_user
from .test_runs import _create_workflow

ORIGIN = "http://localhost:5173"


def _signup(c: TestClient, email: str | None = None) -> dict:
    resp = c.post("/auth/signup", json={"name": "Ada", "email": email or f"u-{uuid.uuid4().hex[:8]}@example.com",
                                        "password": "supersecret1"})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _refresh(c: TestClient, csrf: str | None, origin: str | None = ORIGIN, cookie: str | None = None):
    headers = {}
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    if origin is not None:
        headers["Origin"] = origin
    if cookie is not None:
        c.cookies.set(REFRESH_COOKIE, cookie, path="/auth")
    return c.post("/auth/refresh", headers=headers)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def grace(monkeypatch):
    """Set the refresh-reuse grace window (seconds)."""
    def set_(seconds: int) -> None:
        monkeypatch.setattr(auth_service, "get_settings",
                            lambda: Settings(refresh_reuse_grace_seconds=seconds))
    return set_


# --- issuing ---------------------------------------------------------------------------


def test_signin_sets_an_httponly_refresh_cookie_and_returns_a_short_lived_bound_token(anon_client) -> None:
    body = _signup(anon_client)
    cookie = next(h for h in anon_client.post(
        "/auth/signin", json={"email": body["user"]["email"], "password": "supersecret1"}
    ).headers.get_list("set-cookie") if h.startswith(REFRESH_COOKIE))
    low = cookie.lower()
    assert "httponly" in low and "path=/auth" in low and "samesite=lax" in low
    assert "refresh" not in {k.lower() for k in body}  # the refresh token is never in the body
    claims = jwt.decode(body["access_token"], options={"verify_signature": False})
    assert claims["sid"] and claims["role"] == "user"
    assert claims["exp"] - claims["iat"] == get_settings().jwt_expires_minutes * 60 == body["expires_in"]
    assert body["csrf_token"] and body["user"]["role"] == "user"


def test_refresh_tokens_are_stored_only_as_hashes(anon_client, db_session: Session) -> None:
    _signup(anon_client)
    plain = anon_client.cookies.get(REFRESH_COOKIE)
    hashes = db_session.scalars(select(RefreshToken.token_hash)).all()
    assert plain and plain not in hashes and len(hashes[-1]) == 64


def test_role_cannot_be_chosen_at_signup(anon_client, db_session: Session) -> None:
    resp = anon_client.post("/auth/signup", json={"name": "Eve", "email": "eve@example.com",
                                                  "password": "supersecret1", "role": "admin"})
    assert resp.status_code == 201 and resp.json()["user"]["role"] == "user"
    assert db_session.scalar(select(User.role).where(User.email == "eve@example.com")) == "user"


# --- rotation --------------------------------------------------------------------------


def test_refresh_rotates_the_cookie_and_issues_a_working_access_token(anon_client) -> None:
    body = _signup(anon_client)
    first = anon_client.cookies.get(REFRESH_COOKIE)
    resp = _refresh(anon_client, body["csrf_token"])
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    second = anon_client.cookies.get(REFRESH_COOKIE)
    assert second and second != first
    new = resp.json()
    assert anon_client.get("/auth/me", headers=_bearer(new["access_token"])).status_code == 200
    # same session: the CSRF token is stable
    assert new["csrf_token"] == body["csrf_token"]


def test_refresh_requires_the_csrf_token_and_an_allowed_origin(anon_client) -> None:
    body = _signup(anon_client)
    assert _refresh(anon_client, None).status_code == 403
    assert _refresh(anon_client, "0" * 64).status_code == 403
    assert _refresh(anon_client, body["csrf_token"], origin="https://evil.example").status_code == 403
    # none of these consumed the token
    assert _refresh(anon_client, body["csrf_token"]).status_code == 200


def test_csrf_token_is_bound_to_its_session(anon_client) -> None:
    a = _signup(anon_client)
    a_cookie = anon_client.cookies.get(REFRESH_COOKIE)
    anon_client.cookies.clear()
    b = _signup(anon_client)
    assert a["csrf_token"] != b["csrf_token"]
    assert _refresh(anon_client, a["csrf_token"]).status_code == 403  # b's cookie, a's csrf
    assert _refresh(anon_client, a["csrf_token"], cookie=a_cookie).status_code == 200


def test_reusing_a_rotated_token_after_the_grace_window_revokes_the_session(anon_client, grace) -> None:
    grace(0)
    body = _signup(anon_client)
    stolen = anon_client.cookies.get(REFRESH_COOKIE)
    rotated = _refresh(anon_client, body["csrf_token"])
    assert rotated.status_code == 200
    latest_cookie = anon_client.cookies.get(REFRESH_COOKIE)
    latest_access = rotated.json()["access_token"]

    replay = _refresh(anon_client, body["csrf_token"], cookie=stolen)
    assert replay.status_code == 401 and "reuse" in replay.json()["detail"]
    # the whole session is gone: the owner's newest tokens stop working too
    assert anon_client.get("/auth/me", headers=_bearer(latest_access)).status_code == 401
    assert anon_client.get("/auth/me", headers=_bearer(body["access_token"])).status_code == 401
    assert _refresh(anon_client, body["csrf_token"], cookie=latest_cookie).status_code == 401


def test_concurrent_refresh_within_the_grace_window_is_409_and_revokes_nothing(anon_client, grace) -> None:
    grace(30)
    body = _signup(anon_client)
    old = anon_client.cookies.get(REFRESH_COOKIE)
    assert _refresh(anon_client, body["csrf_token"]).status_code == 200
    newest = anon_client.cookies.get(REFRESH_COOKIE)
    racing = _refresh(anon_client, body["csrf_token"], cookie=old)  # the other tab, same old token
    assert racing.status_code == 409 and racing.json()["detail"]["error"] == "refresh_in_progress"
    assert "access_token" not in racing.text
    # the session survives; the other tab retries with the cookie the first response set
    assert _refresh(anon_client, body["csrf_token"], cookie=newest).status_code == 200


def test_failed_refresh_clears_the_cookie(anon_client) -> None:
    resp = _refresh(anon_client, "x", cookie="not-a-real-token")
    assert resp.status_code == 401
    assert any(h.startswith(f"{REFRESH_COOKIE}=") and "max-age=0" in h.lower()
               for h in resp.headers.get_list("set-cookie"))


# --- revocation ------------------------------------------------------------------------


def test_logout_ends_the_session_immediately(anon_client) -> None:
    body = _signup(anon_client)
    token = body["access_token"]
    assert anon_client.post("/auth/logout", headers=_bearer(token)).status_code == 204
    assert anon_client.get("/auth/me", headers=_bearer(token)).status_code == 401  # not in 15 min: now
    assert _refresh(anon_client, body["csrf_token"]).status_code == 401


def test_logout_with_only_the_refresh_cookie_needs_csrf(anon_client) -> None:
    body = _signup(anon_client)
    assert anon_client.post("/auth/logout", headers={"Origin": ORIGIN}).status_code == 403
    assert anon_client.post("/auth/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": body["csrf_token"]}
                            ).status_code == 204
    assert anon_client.get("/auth/me", headers=_bearer(body["access_token"])).status_code == 401


def test_logout_all_revokes_only_the_callers_sessions(anon_client, db_session: Session) -> None:
    email = "multi@example.com"
    a = _signup(anon_client, email)
    b = anon_client.post("/auth/signin", json={"email": email, "password": "supersecret1"}).json()
    _, other = make_user(db_session, "bystander@example.com")
    resp = anon_client.post("/auth/logout-all", headers=_bearer(a["access_token"]))
    assert resp.json() == {"revoked_sessions": 2}
    for t in (a["access_token"], b["access_token"]):
        assert anon_client.get("/auth/me", headers=_bearer(t)).status_code == 401
    assert anon_client.get("/auth/me", headers=_bearer(other)).status_code == 200


def test_sessions_are_listed_and_revocable_only_by_their_owner(anon_client, db_session: Session) -> None:
    email = "devices@example.com"
    a = _signup(anon_client, email)
    b = anon_client.post("/auth/signin", json={"email": email, "password": "supersecret1"}).json()
    listed = anon_client.get("/auth/sessions", headers=_bearer(a["access_token"])).json()
    assert len(listed) == 2 and sum(s["current"] for s in listed) == 1
    b_sid = jwt.decode(b["access_token"], options={"verify_signature": False})["sid"]
    _, intruder = make_user(db_session, "intruder@example.com")
    assert anon_client.delete(f"/auth/sessions/{b_sid}", headers=_bearer(intruder)).status_code == 404
    assert anon_client.get("/auth/me", headers=_bearer(b["access_token"])).status_code == 200
    assert anon_client.delete(f"/auth/sessions/{b_sid}", headers=_bearer(a["access_token"])).status_code == 204
    assert anon_client.get("/auth/me", headers=_bearer(b["access_token"])).status_code == 401
    assert anon_client.get("/auth/me", headers=_bearer(a["access_token"])).status_code == 200


def test_tokens_without_a_session_or_with_an_expired_session_are_refused(anon_client, db_session) -> None:
    user, token = make_user(db_session, "legacy@example.com")
    legacy = create_access_token(subject=str(user.id), email=user.email)  # pre-Phase-20 shape
    assert anon_client.get("/auth/me", headers=_bearer(legacy)).status_code == 401
    sid = jwt.decode(token, options={"verify_signature": False})["sid"]
    db_session.get(AuthSession, uuid.UUID(sid)).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.flush()
    assert anon_client.get("/auth/me", headers=_bearer(token)).status_code == 401


def test_a_session_token_cannot_be_used_for_another_user(anon_client, db_session) -> None:
    alice, a_token = make_user(db_session, "alice@example.com")
    mallory, _ = make_user(db_session, "mallory@example.com")
    sid = jwt.decode(a_token, options={"verify_signature": False})["sid"]
    forged = create_access_token(subject=str(mallory.id), email=mallory.email, session_id=sid)
    assert anon_client.get("/auth/me", headers=_bearer(forged)).status_code == 401


def test_websocket_refuses_a_revoked_session(client: TestClient, fake_redis, test_user) -> None:
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    token = test_user[1]
    client.post("/auth/logout", headers=_bearer(token))
    with pytest.raises(WebSocketDisconnect) as ei:
        with client.websocket_connect(f"/ws/runs/{run_id}", subprotocols=["bearer", token]):
            pass
    assert ei.value.code == 4401


# --- roles -----------------------------------------------------------------------------


def test_admin_role_is_read_from_the_database_not_the_token(anon_client, db_session) -> None:
    user, token = make_user(db_session, "ops@example.com", role="admin")
    assert anon_client.get("/ops/workers", headers=_bearer(token)).status_code == 200
    user.role = "user"  # demoted: the token still says admin
    db_session.flush()
    assert anon_client.get("/ops/workers", headers=_bearer(token)).status_code == 403


@pytest.mark.parametrize("path", ["/ops/queue", "/ops/workers"])
def test_global_ops_data_is_admin_only(client: TestClient, fake_redis, path: str) -> None:
    assert client.get(path).status_code == 403


# --- client identity behind proxies (A-SEC-3) -----------------------------------------


def test_client_ip_takes_the_entry_appended_by_the_trusted_proxy(monkeypatch) -> None:
    from starlette.requests import Request

    def req(xff: str) -> Request:
        return Request({"type": "http", "headers": [(b"x-forwarded-for", xff.encode())],
                        "client": ("10.0.0.1", 1)})

    monkeypatch.setattr(hardening, "get_settings", lambda: Settings(trust_proxy_headers=True))
    # the client sent "1.1.1.1"; one proxy appended the real address
    assert hardening.client_ip(req("1.1.1.1, 203.0.113.7")) == "203.0.113.7"
    monkeypatch.setattr(hardening, "get_settings",
                        lambda: Settings(trust_proxy_headers=True, trusted_proxy_hops=2))
    assert hardening.client_ip(req("1.1.1.1, 203.0.113.7, 10.1.1.1")) == "203.0.113.7"
    assert hardening.client_ip(req("203.0.113.7")) == "10.0.0.1"  # fewer entries than hops: socket peer
    monkeypatch.setattr(hardening, "get_settings", lambda: Settings(trust_proxy_headers=False))
    assert hardening.client_ip(req("1.1.1.1")) == "10.0.0.1"


def test_cookie_settings_are_validated() -> None:
    with pytest.raises(ValueError):
        Settings(cookie_samesite="sometimes")
    with pytest.raises(ValueError):
        Settings(cookie_samesite="none", cookie_secure=False)
    assert Settings(app_env="production", jwt_secret_key="x" * 40).secure_cookies is True
    assert Settings().secure_cookies is False


# --- concurrency (real connections, committed data) ------------------------------------


@pytest.mark.parametrize("grace_s,expected", [(30, {"rotated": 1, "in_progress": 7}),
                                              (0, {"rotated": 1, "revoked": 7})])
def test_parallel_refreshes_of_one_token_rotate_it_exactly_once(monkeypatch, grace_s, expected) -> None:
    """Eight concurrent refreshes with the same token, each on its own
    connection. The row lock lets exactly one rotate; the rest see it used:
    within the grace window they get 409, after it they revoke the session.
    Without the lock several would rotate and mint parallel token chains."""
    import threading
    from collections import Counter

    from app.db.postgres import SessionLocal
    from app.services.exceptions import CsrfError, InvalidTokenError, RefreshInProgressError

    monkeypatch.setattr(auth_service, "get_settings",
                        lambda: Settings(refresh_reuse_grace_seconds=grace_s))
    email = f"race-{uuid.uuid4().hex[:8]}@example.com"
    with SessionLocal() as db:
        db.add(User(name="race", email=email, password_hash="x"))
        db.commit()
        user = db.scalar(select(User).where(User.email == email))
        issued = auth_service._start_session(db, user, auth_service.ClientInfo())
        token, csrf, user_id = issued.refresh_token, issued.response.csrf_token, user.id

    results: list[str] = []
    barrier = threading.Barrier(8)

    def attempt() -> None:
        with SessionLocal() as db:
            barrier.wait()
            try:
                auth_service.refresh(db, token, csrf)
                results.append("rotated")
            except RefreshInProgressError:
                db.rollback()
                results.append("in_progress")
            except InvalidTokenError as exc:
                db.rollback()
                results.append("revoked" if "reuse" in str(exc) or "ended" in str(exc) else f"other:{exc}")
            except CsrfError:
                results.append("csrf")

    try:
        threads = [threading.Thread(target=attempt) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert Counter(results) == Counter(expected), results
        with SessionLocal() as db:
            sessions = db.scalars(select(AuthSession).where(AuthSession.user_id == user_id)).all()
            tokens = db.scalars(select(RefreshToken).where(RefreshToken.session_id == sessions[0].id)).all()
            assert len(tokens) == 2  # the original + exactly one successor
            assert (sessions[0].revoked_at is not None) == ("revoked" in expected)
    finally:
        with SessionLocal() as db:
            db.delete(db.get(User, user_id))  # cascades to sessions and tokens
            db.commit()


def test_operator_cli_sets_roles_and_revokes_sessions(capsys) -> None:
    """Committed data on a real connection (the CLI opens its own session)."""
    from app import cli
    from app.db.postgres import SessionLocal

    email = f"cli-{uuid.uuid4().hex[:8]}@example.com"
    with SessionLocal() as db:
        db.add(User(name="cli", email=email, password_hash="x"))
        db.commit()
        user = db.scalar(select(User).where(User.email == email))
        auth_service._start_session(db, user, auth_service.ClientInfo())
        user_id = user.id
    try:
        assert cli.main(["set-role", email, "admin"]) == 0
        assert cli.main(["revoke-sessions", email]) == 0
        assert "revoked 1 session" in capsys.readouterr().out
        with SessionLocal() as db:
            assert db.get(User, user_id).role == "admin"
            assert all(s.revoked_at is not None for s in
                       db.scalars(select(AuthSession).where(AuthSession.user_id == user_id)))
        assert cli.main(["set-role", "nobody@example.com", "admin"]) == 1
    finally:
        with SessionLocal() as db:
            db.delete(db.get(User, user_id))
            db.commit()


def test_refresh_cookie_path_follows_a_same_origin_proxy_prefix(anon_client, monkeypatch) -> None:
    """Phase 61: behind the Vercel rewrite /api/* the browser calls
    /api/auth/refresh, so the cookie must be scoped to /api/auth."""
    from app.config import Settings, get_settings

    monkeypatch.setattr(get_settings(), "cookie_path", "/api/auth")
    r = anon_client.post("/auth/signup", json={"name": "P", "email": "proxy@example.com", "password": "pw-123456789"})
    assert r.status_code == 201 and "path=/api/auth" in r.headers["set-cookie"].lower()
    for bad in ("api/auth", "/", "/api"):
        with pytest.raises(ValueError, match="COOKIE_PATH"):
            Settings(cookie_path=bad)


def test_maintenance_purges_long_expired_sessions_and_their_refresh_tokens() -> None:
    """Phase 61: sessions expired over a week ago (and, by cascade, their
    refresh tokens) are deleted; live and recently expired ones are kept."""
    from app import main
    from app.db.postgres import SessionLocal

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        user = User(name="purge", email=f"purge-{uuid.uuid4().hex[:8]}@example.com", password_hash="x", role="user")
        db.add(user)
        db.flush()
        old = AuthSession(user_id=user.id, expires_at=now - timedelta(days=8))
        recent = AuthSession(user_id=user.id, expires_at=now - timedelta(days=1))
        live = AuthSession(user_id=user.id, expires_at=now + timedelta(days=7))
        db.add_all([old, recent, live])
        db.flush()
        db.add(RefreshToken(session_id=old.id, token_hash=uuid.uuid4().hex + uuid.uuid4().hex))
        db.commit()
        uid, old_id = user.id, old.id
    try:
        totals = main.run_maintenance()
        assert totals["sessions_purged"] >= 1
        with SessionLocal() as db:
            left = {s.id for s in db.query(AuthSession).filter(AuthSession.user_id == uid)}
            assert old_id not in left and len(left) == 2
            assert db.query(RefreshToken).filter(RefreshToken.session_id == old_id).count() == 0
    finally:
        with SessionLocal() as db:
            db.query(User).filter(User.id == uid).delete()
            db.commit()
