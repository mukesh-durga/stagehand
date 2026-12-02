"""Password hashing (bcrypt), access tokens (JWT), refresh tokens and CSRF tokens.

- Access token: a short-lived JWT carrying the user id, role and session id
  (``sid``). It is checked against the session row on every request, so
  revocation is immediate (app/services/auth_service.py).
- Refresh token: 32 random bytes, sent only as an HttpOnly cookie and stored
  only as its SHA-256.
- CSRF token: HMAC of the session id. The cookie-authenticated endpoints
  (refresh, logout) require it in a header, which another site cannot read or
  forge.
"""

import hashlib
import hmac
import secrets

from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from app.config import get_settings

# bcrypt operates on at most 72 bytes; longer inputs are truncated to stay
# within that limit (and to avoid bcrypt raising on oversized passwords).
_BCRYPT_MAX_BYTES = 72
_ISSUER = "stagehand"


def _pw_bytes(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_pw_bytes(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(_pw_bytes(password), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_access_token(
    *, subject: str, email: str, session_id: str | None = None, role: str = "user",
    extra: dict[str, Any] | None = None,
) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": subject,
        "email": email,
        "iss": _ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expires_minutes),
        "role": role,
    }
    if session_id is not None:
        payload["sid"] = session_id
    if extra:
        payload.update(extra)
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a token. Raises ``jwt.PyJWTError`` when invalid/expired."""
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],  # fixed list: no "alg" confusion
        issuer=_ISSUER,
        options={"require": ["exp", "iat", "sub", "iss"]},
    )


def new_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def csrf_token_for(session_id: str) -> str:
    key = get_settings().jwt_secret_key.encode("utf-8")
    return hmac.new(key, f"csrf:{session_id}".encode(), hashlib.sha256).hexdigest()


def csrf_matches(session_id: str, presented: str | None) -> bool:
    return bool(presented) and hmac.compare_digest(csrf_token_for(session_id), presented or "")
