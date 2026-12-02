"""Abort handles for in-flight provider and tool calls (Phase 17).

Python cannot kill a thread. Until Phase 17, a model call that timed out, or
whose run was cancelled, kept running in an abandoned thread. The provider
kept generating, and the call held a concurrency slot.

A ``CallScope`` is created by ``RetryManager`` for each attempt and installed
in the attempt's thread. Code that can interrupt its own blocking I/O (the
Ollama provider closes its socket) registers an aborter with
``current_scope().on_abort(fn)``. When the run is cancelled, loses its lease,
or the attempt times out, ``RetryManager`` calls ``scope.abort(reason)``: the
blocking call fails promptly, and the thread ends instead of being abandoned.

Measured on Ollama (docs/cancellation.md): closing the connection stops
server-side generation for both streaming and non-streaming requests.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

logger = logging.getLogger(__name__)

_local = threading.local()


class CallAbortedError(Exception):
    """The call was interrupted on purpose (cancellation, lease loss or timeout).

    The provider may already have done (and billed) part of the work."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"call aborted: {reason}")
        self.reason = reason


class CallScope:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._aborters: list[Callable[[], None]] = []
        self.reason: str | None = None

    @property
    def aborted(self) -> bool:
        return self.reason is not None

    def on_abort(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Register ``fn``; it runs at once if the scope is already aborted.

        Returns a function that unregisters it (call it when the I/O is done)."""
        with self._lock:
            run_now = self.aborted
            if not run_now:
                self._aborters.append(fn)
        if run_now:
            _safe(fn)

        def remove() -> None:
            with self._lock:
                if fn in self._aborters:
                    self._aborters.remove(fn)

        return remove

    def abort(self, reason: str) -> None:
        with self._lock:
            if self.aborted:
                return
            self.reason = reason
            fns, self._aborters = self._aborters, []
        for fn in fns:
            _safe(fn)

    def raise_if_aborted(self) -> None:
        if self.reason is not None:
            raise CallAbortedError(self.reason)


def _safe(fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:  # noqa: BLE001 - aborting is best effort
        logger.debug("aborter failed", exc_info=True)


class _NullScope(CallScope):
    """Used outside RetryManager: nothing can abort the call."""

    def on_abort(self, fn: Callable[[], None]) -> Callable[[], None]:
        return lambda: None

    def abort(self, reason: str) -> None:  # pragma: no cover - never aborted
        pass


_NULL = _NullScope()


def current_scope() -> CallScope:
    return getattr(_local, "scope", None) or _NULL


def run_in_scope(scope: CallScope, fn: Callable[[], object]) -> object:
    _local.scope = scope
    try:
        return fn()
    finally:
        _local.scope = None


class AbandonedCalls:
    """Process-wide count of attempts that did not stop within the grace
    period after an abort (exported as a metric)."""

    _lock = threading.Lock()
    count = 0

    @classmethod
    def add(cls) -> None:
        with cls._lock:
            cls.count += 1
