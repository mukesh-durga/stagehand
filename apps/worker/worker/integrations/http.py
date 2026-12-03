"""A small, policy-bound HTTP client for connectors (standard library only).

What it enforces for every connector:

* **Timeouts:** a connect timeout, and an overall deadline for the request.
  The deadline is also sent to the target (``X-Request-Deadline``, epoch ms),
  which must not apply a request it receives or finishes after that time. This
  is what makes a later lookup conclusive (audit A-TL-7).
* **Classification, not retries.** Failures become typed errors
  (``worker.integrations.errors``) that say whether the target may have applied
  the request. Retrying is left to the engine's single retry layer
  (``RetryManager``), which honours ``Retry-After``.
* **Authentication** from the connection's secret, never from tool input.
* **Idempotency keys** (``Idempotency-Key``) when the operation supplies one.
* **Destination checks at request time** (``netpolicy``): the hostname is
  resolved once, every address is validated (no loopback for public names,
  no private ranges unless allowed, never cloud metadata or link-local), and
  the client connects to that validated address. This closes DNS rebinding.
* **No redirects** (``http.client`` does not follow them; a 3xx is a refused
  request), a response size limit, and JSON only.
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import threading
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

from worker.engine.call_scope import CallAbortedError, current_scope
from worker.integrations.config import ConnectionConfig
from worker.integrations.errors import (
    IntegrationAuthError,
    IntegrationDeadlineError,
    IntegrationEgressError,
    IntegrationNotFoundError,
    IntegrationProtocolError,
    IntegrationRateLimitedError,
    IntegrationRejectedError,
    IntegrationServerError,
    IntegrationTimeoutError,
    IntegrationUnavailableError,
)
from worker.integrations.netpolicy import DestinationPolicy, Resolver, resolve_checked, system_resolver

MAX_RESPONSE_BYTES = 1_000_000
USER_AGENT = "stagehand-connector/1"


def _retry_after(value: str | None) -> float | None:
    """Seconds from a Retry-After header: delta-seconds or an HTTP-date (audit B-10)."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(value)
        return max(0.0, when.timestamp() - time.time())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


class HttpClient:
    def __init__(self, conn: ConnectionConfig, secret: str | None, *,
                 policy: DestinationPolicy | None = None, resolver: Resolver | None = None,
                 extra_headers: dict[str, str] | None = None) -> None:
        self.conn = conn
        self._secret = secret
        self._extra_headers = dict(extra_headers or {})
        parts = urlsplit(conn.base_url)
        self._https = parts.scheme == "https"
        self._host = parts.hostname or ""
        self._port = parts.port or (443 if self._https else 80)
        self._prefix = parts.path.rstrip("/")
        if policy is None:
            from worker.integrations.config import environment

            policy = DestinationPolicy.from_env(environment())
        self._policy = policy
        self._resolver = resolver or system_resolver

    def __repr__(self) -> str:  # never show the secret
        return f"HttpClient({self.conn.name!r}, {self.conn.base_url!r})"

    def _headers(self, idempotency_key: str | None, deadline_ms: int, has_body: bool) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT,
                   "X-Request-Deadline": str(deadline_ms)}
        if has_body:
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        headers.update(self._extra_headers)
        auth = self.conn.auth
        if auth.type == "bearer" and self._secret:
            headers["Authorization"] = f"Bearer {self._secret}"
        elif auth.type == "header" and self._secret:
            headers[auth.header] = self._secret
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        deadline_ms: int | None = None,
    ) -> dict[str, Any]:
        """Send one request and return its JSON object, or raise a typed error.

        ``path`` is fixed by connector code; path parameters must be quoted by
        the caller. ``deadline_ms`` (epoch ms) defaults to now + the connection's
        ``timeout_ms``.
        """
        now_ms = int(time.time() * 1000)
        deadline_ms = deadline_ms or now_ms + self.conn.timeout_ms
        name = self.conn.name
        remaining_s = (deadline_ms - now_ms) / 1000
        if remaining_s <= 0:
            raise IntegrationDeadlineError(f"{name}: deadline passed before sending", connection=name)
        url = self._prefix + path + (f"?{urlencode(query, doseq=True)}" if query else "")
        payload = json.dumps(body).encode() if body is not None else None

        conn_cls = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
        kwargs: dict[str, Any] = {"timeout": min(self.conn.connect_timeout_ms / 1000, remaining_s)}
        if self._https:
            kwargs["context"] = ssl.create_default_context()
        # Phase 0: resolve once and validate every address (DNS rebinding).
        try:
            addrs = resolve_checked(self._host, self._port, self._policy, self._resolver)
        except IntegrationEgressError as exc:
            exc.connection = name
            raise
        conn = conn_cls(self._host, self._port, **kwargs)
        # Connect to the validated address, never to a second resolution of the
        # name. Host header and TLS (SNI + certificate) still use the hostname.
        pinned = str(addrs[0])

        def _connect_pinned(_addr: Any, timeout: Any = None, source: Any = None) -> socket.socket:
            return socket.create_connection((pinned, self._port), timeout, source)

        conn._create_connection = _connect_pinned  # type: ignore[attr-defined]
        # Cancellation and the overall deadline both close the socket from
        # another thread (audit B-2). The socket timeout alone is per read, so a
        # slowly dripping response could outlive the deadline, and a cancelled
        # or timed-out attempt kept its request (and provider slot) open while
        # the retry sent another.
        scope = current_scope()
        scope.raise_if_aborted()
        # Keep our own reference: for a "Connection: close" response http.client
        # hands the socket to the response and sets conn.sock to None.
        held: dict[str, socket.socket] = {}
        unregister = scope.on_abort(lambda: _close_socket(held))
        timer = threading.Timer(max(0.001, deadline_ms / 1000 - time.time()), _close_socket, args=(held,))
        timer.daemon = True
        timer.start()
        try:
            # Phase 1: connect. A failure here means nothing reached the target.
            try:
                conn.connect()
            except (OSError, ssl.SSLError) as exc:
                if scope.aborted:
                    raise CallAbortedError(scope.reason or "aborted") from exc
                raise IntegrationUnavailableError(f"{name}: cannot connect ({type(exc).__name__})",
                                                  connection=name) from exc
            held["sock"] = conn.sock
            scope.raise_if_aborted()
            # Phase 2: send and wait. From here on the target may have the request.
            conn.sock.settimeout(max(0.001, deadline_ms / 1000 - time.time()))
            try:
                conn.request(method, url, body=payload,
                             headers=self._headers(idempotency_key, deadline_ms, payload is not None))
                resp = conn.getresponse()
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                # A shutdown from the abort or the deadline timer ends the read
                # early with a truncated body: classify it as what it was.
                if scope.aborted:
                    raise CallAbortedError(scope.reason or "aborted")
                if time.time() * 1000 >= deadline_ms:
                    raise IntegrationTimeoutError(f"{name}: no response before the deadline", connection=name)
            except (socket.timeout, TimeoutError) as exc:
                if scope.aborted:
                    raise CallAbortedError(scope.reason or "aborted") from exc
                raise IntegrationTimeoutError(f"{name}: no response before the deadline",
                                              connection=name) from exc
            except (OSError, http.client.HTTPException, ValueError) as exc:
                if scope.aborted:
                    raise CallAbortedError(scope.reason or "aborted") from exc
                if time.time() * 1000 >= deadline_ms:
                    raise IntegrationTimeoutError(f"{name}: no response before the deadline",
                                                  connection=name) from exc
                raise IntegrationTimeoutError(f"{name}: connection lost after sending ({type(exc).__name__})",
                                              connection=name) from exc
        finally:
            timer.cancel()
            unregister()
            conn.close()
        return self._interpret(resp.status, resp.getheader("Retry-After"), raw)

    def _interpret(self, status: int, retry_after: str | None, raw: bytes) -> dict[str, Any]:
        name = self.conn.name
        detail = ""
        data: Any = None
        if len(raw) > MAX_RESPONSE_BYTES:
            if 200 <= status < 300:
                raise IntegrationProtocolError(f"{name}: response larger than {MAX_RESPONSE_BYTES} bytes",
                                               connection=name, status=status)
            raw = raw[:MAX_RESPONSE_BYTES]
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
        if isinstance(data, dict):
            detail = str(data.get("error") or data.get("detail") or "")
            # Remove our own secret BEFORE truncating (audit B-9): cutting first
            # could leave a fragment of an echoed key that exact matching misses.
            if self._secret:
                detail = detail.replace(self._secret, "[REDACTED]")
            detail = detail[:300]
        kw = {"connection": name, "status": status}
        if 200 <= status < 300:
            if not isinstance(data, dict):
                raise IntegrationProtocolError(f"{name}: expected a JSON object (HTTP {status})", **kw)
            return data
        msg = f"{name}: HTTP {status}" + (f": {detail}" if detail else "")
        if status in (401, 403):
            raise IntegrationAuthError(msg, **kw)
        if status == 404:
            raise IntegrationNotFoundError(msg, **kw)
        if status == 408 and detail == "deadline_exceeded":
            raise IntegrationDeadlineError(msg, **kw)
        if status == 429:
            raise IntegrationRateLimitedError(msg, retry_after_s=_retry_after(retry_after), **kw)
        if status == 503:
            raise IntegrationUnavailableError(msg, retry_after_s=_retry_after(retry_after), **kw)
        if 300 <= status < 400:
            raise IntegrationRejectedError(f"{name}: HTTP {status} redirect not followed", **kw)
        if 400 <= status < 500:
            raise IntegrationRejectedError(msg, **kw)
        raise IntegrationServerError(msg, **kw)


def _close_socket(held: dict[str, socket.socket]) -> None:
    """Unblock a reader in another thread and drop the connection."""
    sock = held.get("sock")
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
