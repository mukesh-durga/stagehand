"""Engine error hierarchy."""


class EngineError(Exception):
    """Base class for recoverable engine errors that mark a run as failed."""


class WorkflowLoadError(EngineError):
    """The workflow version could not be loaded."""


class GraphValidationError(EngineError):
    """The workflow graph failed validation."""


class MaxStepsExceededError(EngineError):
    """The run exceeded its maximum allowed steps."""


class MaxRuntimeExceededError(EngineError):
    """The run exceeded its maximum allowed runtime."""


class InvalidJobError(Exception):
    """A Redis job payload was malformed (handled outside the run lifecycle)."""


class BudgetExceededError(EngineError):
    """A model call (or the run) would exceed the run's cost or token budget."""

    def __init__(
        self,
        kind: str,
        *,
        requested: float,
        available: float,
        limit: float,
        node_id: str = "",
    ) -> None:
        self.kind = kind  # "cost" | "tokens"
        self.requested = requested
        self.available = available
        self.limit = limit
        self.node_id = node_id
        unit = "USD" if kind == "cost" else "tokens"
        super().__init__(
            f"Run {kind} budget exceeded: requested {requested:g} {unit}, "
            f"available {available:g} of {limit:g} {unit}."
        )


class ReconciliationRequiredError(EngineError):
    """A side effect's outcome is unknown; a human must reconcile before resuming."""

    def __init__(self, message: str, *, receipt_id: str = "", tool_name: str = "") -> None:
        self.receipt_id = receipt_id
        self.tool_name = tool_name
        super().__init__(message)


class IdempotencyConflictError(EngineError):
    """The same logical tool invocation was attempted with different inputs."""


class RunCancelledError(EngineError):
    """The run was cancelled (e.g. a sibling branch failed or ownership was lost)."""


class AgentLimitError(EngineError):
    """A dynamic agent hit an iteration / tool-call / token / time limit and its
    termination behavior is "fail"."""


class AgentPolicyError(EngineError):
    """A dynamic agent repeatedly requested tools outside its allowlist."""


# Stable, machine-readable termination reasons stored on workflow_runs.
TERMINATION_REASONS = {
    "completed",
    "budget_exceeded",
    "max_steps_exceeded",
    "max_runtime_exceeded",
    "node_failed",
    "validation_failed",
    "cancelled",
    "needs_reconciliation",
    "agent_limit",
    "agent_policy_violation",
    "error",
}


def termination_reason_for(exc: BaseException) -> str:
    for e in (exc, exc.__cause__):
        if type(e).__name__ == "QuotaExceededError":  # worker.quota_ledger (daily quotas)
            return "quota_exceeded"
    if isinstance(exc, BudgetExceededError):
        return "budget_exceeded"
    if isinstance(exc, MaxStepsExceededError):
        return "max_steps_exceeded"
    if isinstance(exc, MaxRuntimeExceededError):
        return "max_runtime_exceeded"
    if isinstance(exc, (GraphValidationError, WorkflowLoadError)):
        return "validation_failed"
    if isinstance(exc, RunCancelledError):
        return "cancelled"
    if isinstance(exc, ReconciliationRequiredError):
        return "needs_reconciliation"
    if isinstance(exc, AgentLimitError):
        return "agent_limit"
    if isinstance(exc, AgentPolicyError):
        return "agent_policy_violation"
    if isinstance(exc, EngineError):
        return "node_failed"
    return "error"
