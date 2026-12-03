"""Request hardening: rate limits, body-size limits, request ids, safe errors.

Rate limiting is a Redis fixed-window counter per (scope, identity, minute).
Identity is the authenticated user id when available, else the client IP
(``X-Forwarded-For`` is honored only when TRUST_PROXY_HEADERS=true, since it is
client-controlled otherwise).

When Redis is unavailable the policy depends on the scope
(RATE_LIMIT_FAIL_CLOSED_SCOPES, default ``auth``):
- auth scopes (sign-in, sign-up, refresh) fail CLOSED with 503, so an outage
  cannot become an unlimited password-guessing window;
- the others fail OPEN and log a warning. Run admission has its own Postgres
  back-pressure, and evals are bounded per run.
See docs/security.md.
"""

from __future__ import annotations

import asyncio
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
    """The client address.

    Behind TRUSTED_PROXY_HOPS proxies that each append to X-Forwarded-For, the
    client is the entry that many places from the RIGHT. Entries further left
    were supplied by the client and are spoofable (audit A-SEC-3: the left-most
    entry used to be trusted)."""
    settings = get_settings()
    if settings.trust_proxy_headers:
        fwd = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        hops = max(1, settings.trusted_proxy_hops)
        if len(fwd) >= hops:
            return fwd[-hops]
    return request.client.host if request.client else "unknown"


def _identity(scope: str, request: Request) -> str:
    """Who a request counts against.

    Audit A-SEC-1: the identity used to be the raw Authorization header suffix,
    so any random header (unverified) opened a fresh bucket — unlimited sign-in
    attempts. Now: auth endpoints always count per client IP; other endpoints
    count per *verified* token subject, falling back to the IP.
    """
    if scope not in ("auth", "refresh"):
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
        except Exception:  # noqa: BLE001 - policy per scope, see module docstring
            closed = {s.strip() for s in settings.rate_limit_fail_closed_scopes.split(",") if s.strip()}
            if scope in closed:
                logger.error("rate limiter unavailable; refusing %s request", scope)
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={"error": "rate_limiter_unavailable", "scope": scope,
                            "message": "Temporarily unavailable; retry shortly."},
                    headers={"Retry-After": "5"},
                )
            logger.warning("rate limiter unavailable; allowing %s request", scope, exc_info=True)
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
# Refresh is per IP like auth; several tabs refresh every ~15 min, so the limit is looser.
refresh_rate_limit = rate_limit("refresh", lambda: get_settings().auth_rate_limit_per_minute * 3)
run_rate_limit = rate_limit("runs", lambda: get_settings().run_rate_limit_per_minute)
eval_rate_limit = rate_limit("evals", lambda: get_settings().eval_rate_limit_per_minute)


class BodySizeLimitMiddleware:
    """Reject request bodies over MAX_REQUEST_BYTES with 413 (pure ASGI, streaming-safe)."""

    def __init__(self, app: ASGIApp, max_bytes: int,
                 overrides: dict[tuple[str, str], int] | None = None) -> None:
        self.app = app
        self.max_bytes = max_bytes
        # (method, exact path) -> limit, e.g. the artifact upload route.
        self.overrides = overrides or {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.overrides.get((scope.get("method", ""), scope.get("path", "")), self.max_bytes)
        await self._limited(scope, receive, send, limit)

    async def _limited(self, scope: Scope, receive: Receive, send: Send, max_bytes: int) -> None:
        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > max_bytes:
            await _too_large(send, max_bytes)
            return
        seen = 0
        exceeded = False
        responded = False

        async def limited_receive() -> Message:
            nonlocal seen, exceeded
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > max_bytes:
                    exceeded = True
                    raise _BodyTooLarge()
            return message

        async def guarded_send(message: Message) -> None:
            # A chunked body crosses the limit while the framework is reading it;
            # FastAPI turns the read error into its own 400 "error parsing the
            # body". Replace whatever the app answers with the 413 (A-SEC-4).
            nonlocal responded
            if exceeded:
                if message["type"] == "http.response.start" and not responded:
                    responded = True
                    await _too_large(send, max_bytes)
                return
            if message["type"] == "http.response.start":
                responded = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except _BodyTooLarge:
            if not responded:
                responded = True
                await _too_large(send, max_bytes)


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


# --- request concurrency gate (Phase 27) ----------------------------------------------------

# How long a request may wait for a slot before it is refused with 503.
QUEUE_TIMEOUT_SECONDS = 10.0
_UNGATED_PATHS = frozenset({"/health"})  # never touches the database


def pool_capacity() -> int:
    """Requests admitted at once: the database pool's total connections."""
    s = get_settings()
    return max(1, s.max_concurrent_requests or (s.db_pool_size + s.db_max_overflow))


class ConcurrencyLimitMiddleware:
    """Admit at most ``pool_capacity()`` HTTP requests at a time.

    Sync dependencies and routes run on AnyIO's thread pool (40 threads) and
    share the database pool (10 + 20 by default). Without a gate, a burst
    larger than the pool deadlocks the process: every thread blocks waiting for
    a connection, while the requests that hold connections need a thread to
    finish and release them. Nothing progresses until the pool timeout, and the
    waiting requests fail with 500s (found by the Phase 27 concurrent
    authorization test; tests/test_concurrency_limit.py).

    With the gate, a request waits for a slot *in the event loop*, where waiting
    holds neither a thread nor a connection. One that cannot be admitted within
    ``QUEUE_TIMEOUT_SECONDS`` is refused with 503 + Retry-After. WebSockets are
    not gated: they hold a connection only while authenticating.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._sem: asyncio.Semaphore | None = None
        self._capacity = 0
        self.waiting = 0
        self.refused = 0

    def _semaphore(self) -> asyncio.Semaphore:
        cap = pool_capacity()
        if self._sem is None or cap != self._capacity:
            self._sem, self._capacity = asyncio.Semaphore(cap), cap
        return self._sem

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in _UNGATED_PATHS:
            await self.app(scope, receive, send)
            return
        sem = self._semaphore()
        self.waiting += 1
        try:
            if sem.locked():
                await asyncio.wait_for(sem.acquire(), timeout=QUEUE_TIMEOUT_SECONDS)
            else:
                await sem.acquire()  # a free slot: no suspension, no timer
        except (TimeoutError, asyncio.TimeoutError):
            self.refused += 1
            logger.warning("request refused after %.1fs: all %d slots busy", QUEUE_TIMEOUT_SECONDS, self._capacity)
            response = JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": {"error": "server_busy", "message": "Too many concurrent requests; retry shortly."}},
                headers={"Retry-After": "1"},
            )
            await response(scope, receive, send)
            return
        finally:
            self.waiting -= 1
        try:
            await self.app(scope, receive, send)
        finally:
            sem.release()


# The API serves JSON (and a WebSocket), never documents to render, so its
# policy denies everything a browser could load or frame (Phase 27). The web
# app's own CSP is set by its host; see apps/web/csp.mjs and docs/security.md.
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
_DOC_PATHS = ("/docs", "/redoc", "/openapi.json")  # dev only; they load Swagger UI from a CDN


def security_headers(path: str, *, hsts: bool) -> list[tuple[bytes, bytes]]:
    headers = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"cross-origin-opener-policy", b"same-origin"),
        (b"cross-origin-resource-policy", b"same-site"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
    ]
    if not path.startswith(_DOC_PATHS):
        headers.append((b"content-security-policy", API_CSP.encode()))
        headers.append((b"cache-control", b"no-store"))
    if hsts:
        headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
    return headers


class SecurityHeadersMiddleware:
    """Add security response headers to every HTTP response (pure ASGI, so
    streaming responses and errors raised in routes are covered).

    A header a route set itself is kept (e.g. a route-specific Cache-Control).
    HSTS is only sent when cookies are secure, i.e. behind HTTPS.
    """

    def __init__(self, app: ASGIApp, *, hsts: bool) -> None:
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        extra = security_headers(scope.get("path", ""), hsts=self.hsts)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                headers.extend((k, v) for k, v in extra if k not in present)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Never leak stack traces or internals; log them with the request id."""
    rid = getattr(request.state, "request_id", None)
    logger.exception("unhandled error (request_id=%s)", rid, exc_info=exc)
    # Starlette's error middleware runs outside RequestIdMiddleware, so the
    # correlation header is set here too.
    # Starlette's error middleware is outside every user middleware, so the
    # security headers are added here too.
    headers = {k.decode(): v.decode() for k, v in security_headers(request.url.path,
                                                                    hsts=get_settings().secure_cookies)}
    if rid:
        headers["X-Request-ID"] = rid
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": rid},
        headers=headers,
    )
