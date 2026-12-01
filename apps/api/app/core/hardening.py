"""Request hardening: rate limits, body-size limits, request ids, safe errors.

Rate limiting is a Redis fixed-window counter per (scope, identity, minute).
Identity is the authenticated user id when available, else the client IP
(``X-Forwarded-For`` is honored only when TRUST_PROXY_HEADERS=true, since it is
client-controlled otherwise). If Redis is unavailable the limiter fails OPEN
(availability over strictness) and logs a warning; this trade-off is documented
in docs/security.md.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings
from app.db.redis import get_redis

logger = logging.getLogger(__name__)


def _now() -> float:
    """Clock for rate-limit windows (patchable in tests)."""
    return time.time()


def client_ip(request: Request) -> str:
    if get_settings().trust_proxy_headers:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _identity(scope: str, request: Request) -> str:
    """Who a request counts against.

    Audit A-SEC-1: the identity used to be the raw Authorization header suffix,
    so any random header (unverified) opened a fresh bucket — unlimited sign-in
    attempts. Now: auth endpoints always count per client IP; other endpoints
    count per *verified* token subject, falling back to the IP.
    """
    if scope != "auth":
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            try:
                from app.core.security import decode_access_token

                sub = decode_access_token(auth[7:].strip()).get("sub")
                if sub:
                    return f"user:{sub}"
            except Exception:  # noqa: BLE001 - invalid token: count by IP
                pass
    return f"ip:{client_ip(request)}"


def rate_limit(scope: str, per_minute: Callable[[], int]) -> Callable[..., None]:
    """Dependency factory: limit requests per identity per minute."""

    def _check(request: Request, redis_client: Any = Depends(get_redis)) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        limit = per_minute()
        identity = _identity(scope, request)
        now = _now()
        window = int(now // 60)
        key = f"rl:{scope}:{identity}:{window}"
        try:
            count = redis_client.incr(key)
            if count == 1:
                redis_client.expire(key, 120)
        except Exception:  # noqa: BLE001 - fail open, see module docstring
            logger.warning("rate limiter unavailable; allowing request", exc_info=True)
            return
        if count > limit:
            retry_after = 60 - int(now) % 60
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "error": "rate_limited",
                    "scope": scope,
                    "limit_per_minute": limit,
                    "retry_after_seconds": retry_after,
                    "message": f"Too many {scope} requests; retry after {retry_after}s.",
                },
                headers={"Retry-After": str(retry_after)},
            )

    return _check


auth_rate_limit = rate_limit("auth", lambda: get_settings().auth_rate_limit_per_minute)
run_rate_limit = rate_limit("runs", lambda: get_settings().run_rate_limit_per_minute)
eval_rate_limit = rate_limit("evals", lambda: get_settings().eval_rate_limit_per_minute)


class BodySizeLimitMiddleware:
    """Reject request bodies over MAX_REQUEST_BYTES with 413 (pure ASGI, streaming-safe)."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > self.max_bytes:
            await _too_large(send, self.max_bytes)
            return
        seen = 0

        async def limited_receive() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    raise _BodyTooLarge()
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _BodyTooLarge:
            await _too_large(send, self.max_bytes)


class _BodyTooLarge(Exception):
    pass


async def _too_large(send: Send, limit: int) -> None:
    response = JSONResponse(
        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        content={"detail": f"Request body exceeds {limit} bytes"},
    )
    await response({"type": "http"}, _noop_receive, send)


async def _noop_receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Attach an X-Request-ID (client-supplied if sane, else generated)."""

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        rid = request.headers.get("x-request-id", "")
        if not (0 < len(rid) <= 64 and rid.replace("-", "").isalnum()):
            rid = uuid.uuid4().hex
        request.state.request_id = rid
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        return response


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Never leak stack traces or internals; log them with the request id."""
    rid = getattr(request.state, "request_id", None)
    logger.exception("unhandled error (request_id=%s)", rid, exc_info=exc)
    # Starlette's error middleware runs outside RequestIdMiddleware, so the
    # correlation header is set here too.
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": rid},
        headers={"X-Request-ID": rid} if rid else None,
    )
