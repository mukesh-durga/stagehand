"""Safe tool framework: typed schemas, side-effect metadata, error classes.

Every tool declares:

* ``input_model`` / ``output_model`` — Pydantic models; inputs are validated
  before execution (``ToolInputError`` is permanent, never retried) and
  outputs are validated before they enter the workflow.
* ``side_effect`` — False for read-only/pure tools (safe to re-run freely).
* ``idempotency`` — how repeated execution is made safe:
    - ``natural``       read-only or pure; repeats are harmless
    - ``transactional`` local DB effect committed atomically with its receipt
    - ``key``           the target system deduplicates by our idempotency key
    - ``none``          no protection; a repeat may duplicate the effect
* ``reconciliation`` — what to do when an outcome is unknown:
    - ``not_needed``    (natural / transactional / key)
    - ``lookup``        ``reconcile(key)`` can ask the target whether it happened
    - ``manual``        a human must decide (run -> needs_reconciliation)
* ``timeout_ms`` / ``max_retries`` — defaults; node config may lower them.

Error classes decide retry behavior:

* ``ToolInputError``      invalid input; permanent.
* ``ToolExecutionError``  failed and definitely had no effect; permanent.
* ``ToolTransientError``  failed and definitely had no effect; retryable.
* ``ToolAmbiguousError``  outcome unknown (e.g. response lost after send).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, ValidationError


class ToolExecutionError(Exception):
    """The tool failed and definitely produced no side effect (not retried)."""


class ToolInputError(ToolExecutionError):
    """The tool input failed schema validation (permanent)."""


class ToolTransientError(Exception):
    """The tool failed before producing any effect; safe to retry."""


class ToolAmbiguousError(Exception):
    """The tool's outcome is unknown: the effect may or may not have happened."""


class LenientModel(BaseModel):
    """Base for tool inputs: ignores unrelated upstream fields."""

    model_config = ConfigDict(extra="ignore")


class AnyOutput(BaseModel):
    model_config = ConfigDict(extra="allow")


@dataclass
class ToolContext:
    """Execution context handed to side-effecting tools."""

    run_id: str
    node_id: str
    invocation_id: str
    idempotency_key: str
    fencing_token: int
    # Callable that runs ``fn(session)`` inside the run's fenced transaction.
    transaction: Any = None
    # External effects: epoch ms after which the target must not apply this
    # attempt (sent as X-Request-Deadline by connectors; audit A-TL-7).
    deadline_ms: int | None = None
    # The validated tool input (for lookups that search by a field of it).
    input: dict[str, Any] | None = None


class Tool:
    name: ClassVar[str]
    description: ClassVar[str]
    input_model: ClassVar[type[BaseModel]] = LenientModel
    output_model: ClassVar[type[BaseModel]] = AnyOutput
    side_effect: ClassVar[bool] = False
    idempotency: ClassVar[str] = "natural"
    reconciliation: ClassVar[str] = "not_needed"
    timeout_ms: ClassVar[int] = 15000
    max_retries: ClassVar[int] = 1
    # How long one attempt may take to reach the target (its deadline).
    # Connectors set it below ``timeout_ms``; None means ``timeout_ms``.
    request_timeout_ms: ClassVar[int | None] = None

    # Lightweight human-readable schemas (kept for the API/UI listing).
    input_schema: ClassVar[dict[str, Any]] = {}
    output_schema: ClassVar[dict[str, Any]] = {}

    def validate_input(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.input_model.model_validate(data).model_dump()
        except ValidationError as exc:
            raise ToolInputError(f"{self.name}: invalid input: {exc.errors()[:3]}") from exc

    def validate_output(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.output_model.model_validate(data).model_dump()
        except ValidationError as exc:
            raise ToolExecutionError(f"{self.name}: invalid output: {exc.errors()[:3]}") from exc

    def execute(self, input_data: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    # Side-effecting tools override this instead of ``execute``.
    def execute_effect(self, input_data: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        raise NotImplementedError

    def reconcile(self, ctx: ToolContext) -> dict[str, Any] | None:
        """For reconciliation='lookup': the recorded result if the effect exists."""
        raise NotImplementedError

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "side_effect": self.side_effect,
            "idempotency": self.idempotency,
            "reconciliation": self.reconciliation,
            "timeout_ms": self.timeout_ms,
            "max_retries": self.max_retries,
            "input_schema": self.input_model.model_json_schema(),
            "output_schema": self.output_model.model_json_schema(),
        }
