"""Phase 45b: durable daily quotas - atomic, idempotent, per user and global."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import get_settings
from app.core import quota_ledger as ledger
from app.db.postgres import SessionLocal
from tests.conftest import make_user
from tests.test_runs import _create_workflow, valid_graph


def test_ledger_copies_are_identical():
    root = Path(__file__).resolve().parents[3]
    assert (root / "apps/api/app/core/quota_ledger.py").read_text() == \
        (root / "apps/worker/worker/quota_ledger.py").read_text()


def test_reserve_settle_is_idempotent_and_bounded(db_session):
    scope = f"test:{uuid.uuid4()}"
    r = ledger.reserve(db_session, reservation_id="a", metric="tokens", amount=60, scopes=[(scope, 100)])
    assert r.created
    again = ledger.reserve(db_session, reservation_id="a", metric="tokens", amount=60, scopes=[(scope, 100)])
    assert not again.created  # a repeated request reserves once
    with pytest.raises(ledger.QuotaExceededError) as err:
        ledger.reserve(db_session, reservation_id="b", metric="tokens", amount=50, scopes=[(scope, 100)])
    assert err.value.used == 60 and err.value.limit == 100 and err.value.retry_after_s > 0
    assert ledger.settle(db_session, "a", actual=30) is True
    assert ledger.settle(db_session, "a", actual=30) is False  # settled exactly once
    assert ledger.usage(db_session, scope)["tokens"] == {"used": 30, "reserved": 0}
    # The refusal rolled back cleanly: "b" left no reservation behind.
    assert db_session.execute(text("SELECT count(*) FROM quota_reservations WHERE id='b'")).scalar() == 0


def test_all_scopes_or_none(db_session):
    user, glob = f"user:{uuid.uuid4()}", f"test-global:{uuid.uuid4()}"
    ledger.charge(db_session, reservation_id="g1", metric="runs", amount=1, scopes=[(glob, 1)])
    with pytest.raises(ledger.QuotaExceededError) as err:
        ledger.reserve(db_session, reservation_id="u1", metric="runs", amount=1, scopes=[(user, 5), (glob, 1)])
    assert err.value.scope == glob
    assert ledger.usage(db_session, user) == {}  # the user scope was not charged either


def test_open_reservations_are_charged_in_full_when_stale(db_session):
    scope = f"test:{uuid.uuid4()}"
    ledger.reserve(db_session, reservation_id="crash-1", metric="tokens", amount=40, scopes=[(scope, 100)])
    db_session.execute(text("UPDATE quota_reservations SET created_at = now() - interval '2 hours' "
                            "WHERE id = 'crash-1'"))
    assert ledger.settle_stale(db_session, older_than=timedelta(hours=1)) >= 1
    assert ledger.usage(db_session, scope)["tokens"] == {"used": 40, "reserved": 0}


def test_concurrent_reservations_never_exceed_the_limit():
    """Twelve threads with their own connections race for a limit of 5."""
    scope = f"test:{uuid.uuid4()}"
    results: list[bool] = []
    barrier = threading.Barrier(12)

    def attempt(i: int) -> None:
        with SessionLocal() as db:
            barrier.wait()
            try:
                ledger.reserve(db, reservation_id=f"{scope}:{i}", metric="runs", amount=1, scopes=[(scope, 5)])
                db.commit()
                results.append(True)
            except ledger.QuotaExceededError:
                db.rollback()
                results.append(False)

    try:
        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results.count(True) == 5
        with SessionLocal() as db:
            assert ledger.usage(db, scope)["runs"]["reserved"] == 5
    finally:
        with SessionLocal() as db:
            db.execute(text("DELETE FROM quota_usage WHERE scope_key = :s"), {"s": scope})
            db.execute(text("DELETE FROM quota_reservations WHERE id LIKE :p"), {"p": f"{scope}:%"})
            db.commit()


def test_daily_run_quota_returns_429_with_reset_and_options(client: TestClient, fake_redis, monkeypatch):
    monkeypatch.setattr(get_settings(), "quota_user_runs", 2)
    wf = _create_workflow(client)
    first = client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    assert first.status_code in (200, 201, 202)
    client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    third = client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    assert third.status_code == 429 and int(third.headers["Retry-After"]) > 0
    body = third.json()
    assert body["quota"]["metric"] == "runs" and body["quota"]["scope"] == "user" and body["quota"]["limit"] == 2
    assert {o["id"] for o in body["options"]} == {"wait", "own_provider", "self_host"}
    assert "00:00 UTC" in body["detail"]
    # A replay is a new run and is refused too.
    replay = client.post(f"/runs/{first.json()['id']}/replay")
    assert replay.status_code == 429


def test_global_budget_applies_to_everyone_including_admins(client: TestClient, anon_client: TestClient,
                                                           db_session, fake_redis, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "quota_user_runs", 1)
    _, admin_token = make_user(db_session, "admin@example.com", role="admin")
    h = {"Authorization": f"Bearer {admin_token}"}
    wf = anon_client.post("/workflows", json={"name": "a", "graph": valid_graph()},
                          headers=h).json()
    for _ in range(3):  # admins are exempt from per-user limits
        assert anon_client.post(f"/workflows/{wf['id']}/run", json={"input": {}}, headers=h).status_code < 300
    used = ledger.usage(db_session, "global").get("runs", {"used": 0})["used"]
    monkeypatch.setattr(s, "quota_global_runs", used)  # platform budget now exhausted
    refused = anon_client.post(f"/workflows/{wf['id']}/run", json={"input": {}}, headers=h)
    assert refused.status_code == 429 and refused.json()["quota"]["scope"] == "global"


def test_upload_quota(client: TestClient, monkeypatch):
    from tests.media_samples import png

    monkeypatch.setattr(get_settings(), "quota_user_upload_bytes", 10)
    resp = client.post("/artifacts", files={"file": ("a.png", png(), "image/png")})
    assert resp.status_code == 429 and resp.json()["quota"]["metric"] == "upload_bytes"
    assert client.get("/artifacts").json() == []  # nothing stored


def test_quota_status_view(client: TestClient, fake_redis, monkeypatch):
    monkeypatch.setattr(get_settings(), "quota_user_runs", 10)
    wf = _create_workflow(client)
    client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    view = client.get("/usage/quotas").json()
    runs = next(m for m in view["metrics"] if m["metric"] == "runs")
    assert runs["used"] == 1 and runs["limit"] == 10 and runs["remaining"] == 9
    assert view["reset_rule"] == "Daily quotas reset at 00:00 UTC." and view["resets_at"].endswith("+00:00")
    assert any("not by the provider" in n for n in view["notes"])


def test_platform_storage_cap_applies_to_every_tenant(client: TestClient, db_session, anon_client, monkeypatch):
    from tests.media_samples import png

    s = get_settings()
    monkeypatch.setattr(s, "quota_enabled", True)
    first = client.post("/artifacts", files={"file": ("a.png", png(), "image/png")})
    assert first.status_code == 201
    # The cap is platform-wide: a second tenant is refused once stored bytes would exceed it.
    monkeypatch.setattr(s, "quota_global_storage_bytes", first.json()["size_bytes"] + 10)
    _, token = make_user(db_session, "second-tenant@example.com")
    resp = anon_client.post("/artifacts", headers={"Authorization": f"Bearer {token}"},
                            files={"file": ("b.png", png(12, 12), "image/png")})
    assert resp.status_code == 429
    body = resp.json()
    assert body["quota"]["scope"] == "global" and body["quota"]["metric"] == "upload_bytes"
    assert "Retry-After" in resp.headers and {o["id"] for o in body["options"]} >= {"wait", "self_host"}
