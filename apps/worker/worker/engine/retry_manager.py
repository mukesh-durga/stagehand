"""RetryManager: run an operation with retries, timeout, and exponential backoff.

Kept synchronous to match the engine. Emits nothing itself — callers pass
``on_attempt`` / ``on_retry`` hooks to emit trace events on the main thread (the
operation runs in a worker thread only so a timeout can be enforced).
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

logger = logging.getLogger(__name__)

T = TypeVar("T")


class OperationTimeoutError(TimeoutError):
    """An attempt exceeded its timeout. Its outcome (and any billing) is unknown."""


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
    ) -> None:
        self.policy = policy or RetryPolicy()
        self._sleep = sleep
        self._on_attempt = on_attempt
        self._on_retry = on_retry
        self._non_retryable = non_retryable
        self._budget = retry_budget

    def _call_with_timeout(self, operation: Callable[[], T]) -> T:
        timeout_s = self.policy.timeout_ms / 1000 if self.policy.timeout_ms else None
        if not timeout_s:
            return operation()
        # Not a `with` block: ThreadPoolExecutor.__exit__ waits for the call to
        # finish, which made timeouts ineffective. On timeout we abandon the
        # thread (Python cannot kill it); the operation is responsible for
        # settling its own side effects (e.g. budget reservations) when it ends.
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="timed-call")
        future = executor.submit(operation)
        try:
            return future.result(timeout=timeout_s)
        except FuturesTimeout as exc:
            raise OperationTimeoutError(
                f"operation timed out after {self.policy.timeout_ms}ms"
            ) from exc
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def run(self, operation: Callable[[], T]) -> T:
        for attempt in range(self.policy.max_retries + 1):
            if self._on_attempt is not None:
                self._on_attempt(attempt + 1)
            try:
                return self._call_with_timeout(operation)
            except self._non_retryable:
                raise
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
                self._sleep(delay_ms / 1000)
        raise RuntimeError("unreachable")  # pragma: no cover
