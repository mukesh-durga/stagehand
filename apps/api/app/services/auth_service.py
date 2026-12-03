"""Authentication: signup, signin, sessions, refresh-token rotation, revocation.

Model (Phase 20):
- A sign-in creates an ``AuthSession``. Access tokens are short-lived JWTs
  carrying the session id; every request checks the session, so sign-out and
  revocation take effect at once.
- The refresh token is opaque, stored only as a SHA-256 hash, and rotated on
  every use. Presenting an already-rotated token:
  - within ``REFRESH_REUSE_GRACE_SECONDS`` is a concurrent refresh (two tabs):
    409, no tokens issued, nothing revoked;
  - later is treated as theft: the whole session is revoked (both the thief's
    and the owner's tokens stop working).
- The CSRF token for cookie-authenticated calls is an HMAC of the session id.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import jwt
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.security import (
    create_access_token,
    csrf_matches,
    csrf_token_for,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)
from app.db.models.user import AuthSession, RefreshToken, User
from app.db.repositories.user_repository import UserRepository
from app.schemas.auth import SessionRead, TokenResponse, UserCreate, UserLogin, UserRead
from app.services.exceptions import (
    CsrfError,
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    InvalidTokenError,
    RefreshInProgressError,
)


@dataclass
class ClientInfo:
    user_agent: str | None = None
    ip: str | None = None


@dataclass
class IssuedTokens:
    response: TokenResponse
    refresh_token: str
    session: AuthSession


def _now() -> datetime:
    return datetime.now(timezone.utc)


@lru_cache
def _dummy_hash() -> str:
    return hash_password("timing-equalizer-not-a-real-password")


def _user_read(user: User) -> UserRead:
    return UserRead(id=user.id, name=user.name, email=user.email, role=user.role or "user",
                    created_at=user.created_at)


def _issue(db: Session, user: User, session: AuthSession) -> IssuedTokens:
    """New refresh token row + access token for ``session`` (caller commits)."""
    refresh = new_refresh_token()
    db.add(RefreshToken(session_id=session.id, token_hash=hash_refresh_token(refresh)))
    settings = get_settings()
    access = create_access_token(subject=str(user.id), email=user.email,
                                 session_id=str(session.id), role=user.role or "user")
    return IssuedTokens(
        response=TokenResponse(access_token=access, expires_in=settings.jwt_expires_minutes * 60,
                               csrf_token=csrf_token_for(str(session.id)), user=_user_read(user)),
        refresh_token=refresh,
        session=session,
    )


def _start_session(db: Session, user: User, client: ClientInfo) -> IssuedTokens:
    session = AuthSession(
        id=uuid.uuid4(), user_id=user.id,
        expires_at=_now() + timedelta(days=get_settings().session_days),
        user_agent=(client.user_agent or "")[:255] or None, ip=(client.ip or "")[:64] or None,
    )
    db.add(session)
    db.flush()
    issued = _issue(db, user, session)
    db.commit()
    return issued


class SignupNotAllowedError(Exception):
    """Registration is closed, needs a valid invite code, or the account cap is reached."""


def check_signup_allowed(db: Session, invite_code: str | None) -> None:
    """Phase 61: limit who can create accounts on a shared free deployment."""
    import hmac

    from sqlalchemy import func, select

    s = get_settings()
    if s.signup_mode == "closed":
        raise SignupNotAllowedError("Registration is closed on this deployment.")
    if s.signup_mode == "invite":
        given = (invite_code or "").strip().encode()
        codes = [c.strip().encode() for c in s.signup_invite_codes.split(",") if c.strip()]
        # Compare against every code in constant time (no early exit that leaks which one matched).
        if not given or not any([hmac.compare_digest(given, c) for c in codes]):
            raise SignupNotAllowedError("A valid invite code is required to create an account.")
    if s.max_users > 0 and (db.scalar(select(func.count()).select_from(User)) or 0) >= s.max_users:
        raise SignupNotAllowedError("This deployment has reached its account limit.")


def signup(db: Session, data: UserCreate, client: ClientInfo | None = None) -> IssuedTokens:
    check_signup_allowed(db, data.invite_code)
    repo = UserRepository(db)
    if repo.get_by_email(data.email) is not None:
        raise EmailAlreadyExistsError(data.email)
    user = User(
        name=data.name,
        email=data.email,  # already normalized to lowercase by the schema
        password_hash=hash_password(data.password),
        role="user",  # never taken from the request
    )
    repo.add(user)
    db.flush()
    db.refresh(user)
    return _start_session(db, user, client or ClientInfo())


def signin(db: Session, data: UserLogin, client: ClientInfo | None = None) -> IssuedTokens:
    user = UserRepository(db).get_by_email(data.email)
    # Always run bcrypt, even for unknown emails, so response time does not
    # reveal which accounts exist.
    password_hash = user.password_hash if user is not None else _dummy_hash()
    if not verify_password(data.password, password_hash) or user is None:
        raise InvalidCredentialsError()
    return _start_session(db, user, client or ClientInfo())


def _active(session: AuthSession | None, now: datetime) -> bool:
    return session is not None and session.revoked_at is None and session.expires_at > now


def refresh(db: Session, presented: str | None, csrf: str | None) -> IssuedTokens:
    """Rotate a refresh token. Raises InvalidTokenError (401), CsrfError (403)
    or RefreshInProgressError (409)."""
    if not presented:
        raise InvalidTokenError("No refresh token")
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(presented))
                    .with_for_update())
    if row is None:
        raise InvalidTokenError("Invalid refresh token")
    session = db.get(AuthSession, row.session_id, with_for_update=True, populate_existing=True)
    # Read the clock only once the locks are held: a request that waited behind
    # the winning rotation must measure the token's age from the winner's
    # commit, not from before it waited (that made the age negative and let a
    # zero-second grace window answer 409).
    now = _now()
    if not _active(session, now):
        raise InvalidTokenError("Session ended")
    assert session is not None
    # CSRF first: a cross-site request must not even be able to trigger the
    # reuse-detection revocation below.
    if not csrf_matches(str(session.id), csrf):
        raise CsrfError("Missing or invalid CSRF token")
    if row.used_at is not None:
        if now - row.used_at <= timedelta(seconds=get_settings().refresh_reuse_grace_seconds):
            raise RefreshInProgressError()
        _revoke(session, "refresh_reuse", now)
        db.commit()
        raise InvalidTokenError("Refresh token reuse detected; session revoked")
    user = db.get(User, session.user_id)
    if user is None:
        raise InvalidTokenError("User no longer exists")
    row.used_at = now
    session.last_used_at = now
    issued = _issue(db, user, session)
    db.commit()
    return issued


def _revoke(session: AuthSession, reason: str, now: datetime) -> None:
    if session.revoked_at is None:
        session.revoked_at = now
        session.revoke_reason = reason[:32]


def revoke_session(db: Session, user: User, session_id: uuid.UUID, reason: str = "signed_out") -> bool:
    """Revoke one of ``user``'s sessions. False when it is not theirs (or unknown)."""
    session = db.get(AuthSession, session_id)
    if session is None or session.user_id != user.id:
        return False
    _revoke(session, reason, _now())
    db.commit()
    return True


def revoke_all(db: Session, user: User, reason: str = "signed_out_everywhere") -> int:
    result = db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now(), revoke_reason=reason)
    )
    db.commit()
    return int(result.rowcount or 0)


def logout_with_refresh(db: Session, presented: str | None, csrf: str | None) -> None:
    """Sign out using the refresh cookie (when the access token has expired)."""
    if not presented:
        return
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(presented)))
    if row is None:
        return
    session = db.get(AuthSession, row.session_id)
    if session is None:
        return
    if not csrf_matches(str(session.id), csrf):
        raise CsrfError("Missing or invalid CSRF token")
    _revoke(session, "signed_out", _now())
    db.commit()


def list_sessions(db: Session, user: User, current_sid: str | None) -> list[SessionRead]:
    now = _now()
    rows = db.scalars(
        select(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None), AuthSession.expires_at > now)
        .order_by(AuthSession.last_used_at.desc())
        .limit(50)
    )
    return [SessionRead(id=s.id, created_at=s.created_at, last_used_at=s.last_used_at,
                        expires_at=s.expires_at, user_agent=s.user_agent, ip=s.ip,
                        current=str(s.id) == current_sid) for s in rows]


def decode(token: str) -> dict:
    try:
        return decode_access_token(token)
    except jwt.PyJWTError as exc:
        raise InvalidTokenError("Invalid or expired token") from exc


def get_user_from_token(db: Session, token: str) -> User:
    """Validate an access token AND its session; return the user."""
    payload = decode(token)
    subject, sid = payload.get("sub"), payload.get("sid")
    if not subject:
        raise InvalidTokenError("Token missing subject")
    if not sid:
        # Tokens issued before sessions existed (24 h, unrevocable) are refused.
        raise InvalidTokenError("Token has no session; sign in again")
    try:
        user_id, session_id = uuid.UUID(str(subject)), uuid.UUID(str(sid))
    except ValueError as exc:
        raise InvalidTokenError("Malformed token") from exc
    session = db.get(AuthSession, session_id)
    if not _active(session, _now()) or session.user_id != user_id:  # type: ignore[union-attr]
        raise InvalidTokenError("Session ended; sign in again")
    user = UserRepository(db).get(user_id)
    if user is None:
        raise InvalidTokenError("User no longer exists")
    return user


def current_user_read(user: User) -> UserRead:
    return _user_read(user)
