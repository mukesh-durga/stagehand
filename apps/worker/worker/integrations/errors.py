"""Typed integration errors.

Each error says two things the engine needs: whether the target system may have
applied the request, and whether repeating it is safe. They subclass the tool
error classes (``worker.tools.base``), so retry, receipt and reconciliation
handling apply unchanged:

==============================  ==========================  =====================
Error                           Effect on the target        Engine treatment
==============================  ==========================  =====================
IntegrationConfigError          (startup; never runs)       worker refuses to start
IntegrationAuthError            none (401/403)              permanent
IntegrationRejectedError        none (3xx/400/404/409/422)  permanent
IntegrationEgressError          none (refused before send)  permanent
IntegrationRateLimitedError     none (429)                  retried after Retry-After
IntegrationUnavailableError     none (connect failed, 503)  retried
IntegrationDeadlineError        none (target refused late)  retried with a new deadline
IntegrationTimeoutError         unknown (sent, no answer)   ambiguous
IntegrationServerError          unknown (500/502/504)       ambiguous
IntegrationProtocolError        unknown (bad 2xx body)      ambiguous
==============================  ==========================  =====================

"Ambiguous" means: retried only for tools whose target deduplicates
(``idempotency="key"``) or that can be looked up after the attempt's deadline
(``reconciliation="lookup"``); otherwise the run pauses for reconciliation.
503 is classified "no effect" by contract: a connector's target must answer 503
only before applying anything (see docs/integrations.md).
"""

from __future__ import annotations

from worker.tools.base import ToolAmbiguousError, ToolExecutionError, ToolTransientError


class IntegrationConfigError(ValueError):
    """A connection or plugin is misconfigured. Raised at load time, never mid-run."""


class IntegrationError(Exception):
    """Base for errors raised while talking to an external system."""

    def __init__(self, message: str, *, connection: str = "", status: int | None = None,
                 retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.connection = connection
        self.status = status
        self.retry_after_s = retry_after_s


class IntegrationAuthError(IntegrationError, ToolExecutionError):
    """401/403: credentials missing, wrong or not allowed. Not retried."""


class IntegrationRejectedError(IntegrationError, ToolExecutionError):
    """The target refused the request (validation, conflict, not found). Not retried."""


class IntegrationNotFoundError(IntegrationRejectedError):
    """404 for a specific resource."""


class IntegrationEgressError(IntegrationError, ToolExecutionError):
    """The destination address is not allowed (DNS rebinding, private network,
    cloud metadata). Raised before connecting, so nothing reached the target.
    Not retried: the same name would resolve to the same refused address."""


class IntegrationRateLimitedError(IntegrationError, ToolTransientError):
    """429: nothing applied; retry after ``retry_after_s``."""


class IntegrationUnavailableError(IntegrationError, ToolTransientError):
    """Could not connect, or 503 (by contract: refused before applying)."""


class IntegrationDeadlineError(IntegrationError, ToolTransientError):
    """The target received the request after its deadline and did not apply it."""


class IntegrationTimeoutError(IntegrationError, ToolAmbiguousError):
    """The request was sent but no response arrived in time. Outcome unknown."""


class IntegrationServerError(IntegrationError, ToolAmbiguousError):
    """500/502/504 or another 5xx: the target may or may not have applied it."""


class IntegrationProtocolError(IntegrationError, ToolAmbiguousError):
    """A success status with a body that is not the expected JSON. Outcome unknown."""


class InFlightAttemptError(ToolTransientError):
    """A previous attempt may still reach the target until its deadline passes.

    Raised by the receipt guard for ``lookup`` tools (audit A-TL-7): a lookup
    before that deadline could miss an effect that is still in flight.
    """

    def __init__(self, message: str, *, retry_after_s: float) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s
