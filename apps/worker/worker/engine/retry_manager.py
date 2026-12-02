"""RetryManager: run an operation with retries, timeout, and exponential backoff.

Kept synchronous to match the engine. Emits nothing itself — callers pass
``on_attempt`` / ``on_retry`` hooks to emit trace events on the main thread (the
operation runs in a worker thread so a timeout or cancellation can be enforced).

Phase 17: each attempt runs in a ``CallScope``. On timeout, or when
``cancel_event`` is set (user cancel or lease loss), the scope is aborted, so a
provider that registered an aborter stops its I/O, and the attempt thread is
given ``abort_grace_s`` to finish. Only an attempt that ignores the abort is
abandoned (counted in ``AbandonedCalls``). Backoff waits are interruptible.
"""

import logging
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import TypeVar

from worker import metrics
from worker.engine.call_scope import AbandonedCalls, CallAbortedError, CallScope, run_in_scope
from worker.engine.errors import RunCancelledError

logger = logging.getLogger(__name__)

T = TypeVar("T")


class OperationTimeoutError(TimeoutError):
    """An attempt exceeded its timeout. Its outcome (and any billing) is unknown."""


class OperationCancelledError(RunCancelledError):
    """``cancel_event`` was set while an attempt ran or a retry was waiting.

    The event is set on user cancellation, lease loss and sibling failure; the
    orchestrator's fenced finish tells these apart."""


# How often a waiting caller checks ``cancel_event``.
_POLL_S = 0.05


# Upper bound on any single wait, including provider-requested Retry-After.
MAX_RETRY_DELAY_MS = 30_000


class RetryBudget:
    """A run-wide cap on retries, shared by all nodes and branches.

    Per-call ``max_retries`` bounds one call; this bounds the whole run, so a
    degraded provider cannot trigger a retry storm across parallel branches.
    """

    def __init__(self, max_retries: int) -> None:
        self.max_retries = max_retries
        self.used = 0
        self._lock = threading.Lock()

    def try_consume(self) -> bool:
        with self._lock:
            if self.used >= self.max_retries:
                return False
            self.used += 1
            return True


class RetryBudgetExhaustedError(Exception):
    """The run-wide retry budget is spent; the last error is re-raised as cause."""


@dataclass
class RetryPolicy:
    max_retries: int = 2
    initial_backoff_ms: int = 250
    backoff_multiplier: float = 2.0
    timeout_ms: int = 30000
    jitter_ms: int = 50


def compute_backoff_ms(policy: RetryPolicy, attempt: int, *, jitter: bool = True) -> int:
    """Delay before the retry following a failed ``attempt`` (0-based)."""
    base = policy.initial_backoff_ms * (policy.backoff_multiplier**attempt)
    delay = int(base)
    if jitter and policy.jitter_ms:
        delay += random.randint(0, policy.jitter_ms)
    return delay


# on_attempt(attempt_number); on_retry(attempt_number, exc, next_delay_ms)
OnAttempt = Callable[[int], None]
OnRetry = Callable[[int, BaseException, int], None]


class RetryManager:
    def __init__(
        self,
        policy: RetryPolicy | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        on_attempt: OnAttempt | None = None,
        on_retry: OnRetry | None = None,
        non_retryable: tuple[type[BaseException], ...] = (),
        retry_budget: RetryBudget | None = None,
        cancel_event: threading.Event | None = None,
        abort_grace_s: float = 0.5,  # aborts measured at 0.01-0.06 s (docs/cancellation.md)
    ) -> None:
        self.policy = policy or RetryPolicy()
        self._sleep = sleep
        self._on_attempt = on_attempt
        self._on_retry = on_retry
        self._non_retryable = non_retryable
        self._budget = retry_budget
        self._cancel = cancel_event
        self._grace_s = abort_grace_s

    def _call_with_timeout(self, operation: Callable[[], T]) -> T:
        timeout_s = self.policy.timeout_ms / 1000 if self.policy.timeout_ms else None
        if not timeout_s and self._cancel is None:
            return operation()
        if self._cancel is not None and self._cancel.is_set():
            raise OperationCancelledError("cancelled before the attempt started")
        scope = CallScope()
        # Not a `with` block: ThreadPoolExecutor.__exit__ waits for the call to
        # finish. We wait ourselves, bounded by the grace period after an abort.
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="timed-call")
        future = executor.submit(run_in_scope, scope, operation)
        deadline = time.monotonic() + timeout_s if timeout_s else None
        try:
            while True:
                wait = _POLL_S if self._cancel is not None else None
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    wait = remaining if wait is None else min(wait, remaining)
                try:
                    return future.result(timeout=max(wait, 0) if wait is not None else None)  # type: ignore[return-value]
                except FuturesTimeout:
                    pass
                if self._cancel is not None and self._cancel.is_set():
                    self._abort(scope, future, "cancelled")
                    raise OperationCancelledError("cancelled while the call was in flight")
                if deadline is not None and time.monotonic() >= deadline:
                    self._abort(scope, future, "timeout")
                    raise OperationTimeoutError(
                        f"operation timed out after {self.policy.timeout_ms}ms"
                    )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _abort(self, scope: CallScope, future, reason: str) -> None:  # type: ignore[no-untyped-def]
        """Interrupt the attempt and give it a short grace period to end.

        Whatever the attempt raises after the abort is superseded by the
        caller's timeout/cancel error; it settles its own bookkeeping (budget
        reservations) on the way out."""
        scope.abort(reason)
        metrics.CALLS_ABORTED.labels(reason).inc()
        try:
            future.result(timeout=self._grace_s)
        except FuturesTimeout:
            AbandonedCalls.add()
            metrics.CALLS_ABANDONED.inc()
            logger.warning("attempt did not stop within %.1fs of abort (%s); abandoned",
                           self._grace_s, reason)
        except BaseException:  # noqa: BLE001 - expected: the aborted call raised
            pass

    def _wait_backoff(self, seconds: float) -> None:
        if self._cancel is None:
            self._sleep(seconds)
            return
        if self._sleep is not time.sleep:  # injected (tests): keep it, then check
            self._sleep(seconds)
            if self._cancel.is_set():
                raise OperationCancelledError("cancelled while waiting to retry")
            return
        if self._cancel.wait(seconds):
            raise OperationCancelledError("cancelled while waiting to retry")

    def run(self, operation: Callable[[], T]) -> T:
        for attempt in range(self.policy.max_retries + 1):
            if self._on_attempt is not None:
                self._on_attempt(attempt + 1)
            try:
                return self._call_with_timeout(operation)
            except self._non_retryable:
                raise
            except (OperationCancelledError, CallAbortedError):
                raise  # never retried
            except Exception as exc:  # noqa: BLE001 - retry on any other failure
                if attempt >= self.policy.max_retries:
                    raise
                if self._budget is not None and not self._budget.try_consume():
                    raise RetryBudgetExhaustedError(
                        f"run retry budget ({self._budget.max_retries}) exhausted: {exc}"
                    ) from exc
                delay_ms = compute_backoff_ms(self.policy, attempt)
                # Honor provider back-pressure (e.g. HTTP 429 Retry-After), capped.
                retry_after = getattr(exc, "retry_after_s", None)
                if retry_after:
                    delay_ms = max(delay_ms, int(float(retry_after) * 1000))
                delay_ms = min(delay_ms, MAX_RETRY_DELAY_MS)
                if self._on_retry is not None:
                    self._on_retry(attempt + 1, exc, delay_ms)
                self._wait_backoff(delay_ms / 1000)
        raise RuntimeError("unreachable")  # pragma: no cover
