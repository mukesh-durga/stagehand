"""Tests for authentication (Milestone 20)."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models.user import User


def _creds(email: str | None = None) -> dict[str, str]:
    return {
        "name": "Ada Lovelace",
        "email": email or f"user-{uuid.uuid4().hex[:8]}@example.com",
        "password": "supersecret1",
    }


def test_signup_creates_user_and_returns_token(anon_client: TestClient, db_session) -> None:
    body = _creds()
    resp = anon_client.post("/auth/signup", json=body)
    assert resp.status_code == 201
    data = resp.json()
    assert data["token_type"] == "bearer"
    assert data["access_token"]
    assert data["user"]["email"] == body["email"]
    assert "password" not in data["user"]
    assert "password_hash" not in data["user"]

    # Real row exists in Postgres.
    row = db_session.scalar(select(User).where(User.email == body["email"]))
    assert row is not None
    assert row.name == "Ada Lovelace"


def test_password_is_hashed_not_plaintext(anon_client: TestClient, db_session) -> None:
    body = _creds()
    anon_client.post("/auth/signup", json=body)
    row = db_session.scalar(select(User).where(User.email == body["email"]))
    assert row is not None
    assert row.password_hash != body["password"]
    assert row.password_hash.startswith("$2")  # bcrypt hash prefix


def test_duplicate_email_rejected(anon_client: TestClient) -> None:
    body = _creds()
    assert anon_client.post("/auth/signup", json=body).status_code == 201
    dup = anon_client.post("/auth/signup", json={**_creds(), "email": body["email"]})
    assert dup.status_code == 409


def test_signup_rejects_short_password(anon_client: TestClient) -> None:
    resp = anon_client.post("/auth/signup", json={**_creds(), "password": "short"})
    assert resp.status_code == 422


def test_signup_rejects_invalid_email(anon_client: TestClient) -> None:
    resp = anon_client.post("/auth/signup", json={**_creds(), "email": "not-an-email"})
    assert resp.status_code == 422


def test_signin_succeeds_with_correct_password(anon_client: TestClient) -> None:
    body = _creds()
    anon_client.post("/auth/signup", json=body)
    resp = anon_client.post("/auth/signin", json={"email": body["email"], "password": body["password"]})
    assert resp.status_code == 200
    assert resp.json()["access_token"]


def test_signin_fails_with_wrong_password(anon_client: TestClient) -> None:
    body = _creds()
    anon_client.post("/auth/signup", json=body)
    resp = anon_client.post("/auth/signin", json={"email": body["email"], "password": "wrongpassword"})
    assert resp.status_code == 401


def test_signin_fails_with_unknown_email(anon_client: TestClient) -> None:
    resp = anon_client.post(
        "/auth/signin", json={"email": "nobody@example.com", "password": "supersecret1"}
    )
    assert resp.status_code == 401


def test_email_is_normalized_lowercase(anon_client: TestClient) -> None:
    body = _creds(email=f"Mixed-{uuid.uuid4().hex[:6]}@Example.COM")
    anon_client.post("/auth/signup", json=body)
    # Sign in with a different case must still match.
    resp = anon_client.post(
        "/auth/signin", json={"email": body["email"].upper(), "password": body["password"]}
    )
    assert resp.status_code == 200


def test_me_requires_token(anon_client: TestClient) -> None:
    assert anon_client.get("/auth/me").status_code == 401


def test_me_rejects_invalid_token(anon_client: TestClient) -> None:
    resp = anon_client.get("/auth/me", headers={"Authorization": "Bearer not.a.valid.token"})
    assert resp.status_code == 401


def test_me_returns_current_user_with_valid_token(anon_client: TestClient) -> None:
    body = _creds()
    token = anon_client.post("/auth/signup", json=body).json()["access_token"]
    resp = anon_client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["email"] == body["email"]
    assert "password_hash" not in data


def test_signup_modes_restrict_who_can_register(anon_client, monkeypatch) -> None:
    """Phase 61: a public free tier can require an invite code or close signups."""
    from app.config import Settings, get_settings

    s = get_settings()
    body = {"name": "I", "email": "invitee@example.com", "password": "pw-123456789"}
    monkeypatch.setattr(s, "signup_mode", "invite")
    monkeypatch.setattr(s, "signup_invite_codes", "alpha-7f3k, beta-9q2z")
    assert anon_client.post("/auth/signup", json=body).status_code == 403
    assert anon_client.post("/auth/signup", json={**body, "invite_code": "wrong"}).status_code == 403
    ok = anon_client.post("/auth/signup", json={**body, "invite_code": "beta-9q2z"})
    assert ok.status_code == 201
    monkeypatch.setattr(s, "signup_mode", "closed")
    closed = anon_client.post("/auth/signup", json={**body, "email": "late@example.com", "invite_code": "beta-9q2z"})
    assert closed.status_code == 403 and "closed" in closed.json()["detail"]
    monkeypatch.setattr(s, "signup_mode", "open")
    monkeypatch.setattr(s, "max_users", 1)
    assert anon_client.post("/auth/signup", json={**body, "email": "x@example.com"}).status_code == 403
    import pytest

    with pytest.raises(ValueError, match="SIGNUP_MODE=invite needs"):
        Settings(signup_mode="invite", signup_invite_codes=" , ")
