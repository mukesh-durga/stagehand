"""Domain exceptions for the service layer."""


class GraphValidationError(ValueError):
    """Raised when a workflow graph fails semantic validation (-> HTTP 400)."""


class WorkflowNotFoundError(Exception):
    """Raised when a workflow cannot be found (-> HTTP 404)."""


class RunNotFoundError(Exception):
    """Raised when a run cannot be found (-> HTTP 404)."""


class WorkflowNotReadyError(Exception):
    """Raised when a workflow has no current version to run (-> HTTP 409)."""


class RunNotEvaluatableError(Exception):
    """Raised when a run is not in a state that can be evaluated (-> HTTP 409)."""


class UnknownEvalTypeError(Exception):
    """Raised when an unknown eval type is requested (-> HTTP 400)."""


class EmailAlreadyExistsError(Exception):
    """Raised when signing up with an email that already exists (-> HTTP 409)."""


class InvalidCredentialsError(Exception):
    """Raised when signin credentials are invalid (-> HTTP 401)."""


class InvalidTokenError(Exception):
    """Raised when a bearer token is missing or invalid (-> HTTP 401)."""


class QueueFullError(Exception):
    """Admission refused: too many queued/running runs (-> HTTP 429)."""

    def __init__(self, scope: str, depth: int, capacity: int, retry_after: int) -> None:
        self.scope = scope
        self.depth = depth
        self.capacity = capacity
        self.retry_after = retry_after
        super().__init__(f"{scope} capacity reached ({depth}/{capacity})")


class InvalidRunStateError(Exception):
    """The run is not in a state that allows this operation (-> HTTP 409)."""


class ReceiptNotFoundError(Exception):
    """Raised when a tool receipt cannot be found for the run (-> HTTP 404)."""


class ReceiptNotReconcilableError(Exception):
    """The receipt does not require reconciliation (-> HTTP 409)."""


class InvalidResolutionError(Exception):
    """A "succeeded" resolution whose result the tool's output schema rejects (-> HTTP 422).

    Resuming would fail on it: the worker validates a reused result before
    passing it downstream.
    """


class RefreshInProgressError(Exception):
    """A just-rotated refresh token was presented again within the grace window."""


class CsrfError(Exception):
    """A cookie-authenticated request lacked a valid CSRF token or allowed Origin."""
