"""Connector contract (``stagehand.connector/v1``) and its adapter to tools.

A connector is a class that knows one external system's API. A *connection*
is one configured instance of it (base URL, credentials, options), from the
operator's integrations file. Each operation of each connection becomes an
ordinary registered tool named ``<connection>__<operation>``, so the engine,
the receipt guard, the retry layer and the agent allowlist treat it exactly
like a built-in tool. Adding a connector never touches the execution engine.

A connector declares, per operation:

* typed input and output models (validated before and after the call);
* whether it has a side effect, and how repeats are made safe
  (``idempotency``: natural / key / none) and how an unknown outcome is
  resolved (``reconciliation``: not_needed / lookup / manual);
* for ``lookup``: a method that asks the target whether the effect exists.
  Such a target must enforce ``X-Request-Deadline``; the receipt guard only
  trusts a negative lookup after the previous attempt's deadline (A-TL-7).

Contract checks run when a connector is registered (``validate_connector``)
and in tests (``worker.integrations.contract_testing``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, ValidationError

from worker.integrations.config import ConnectionConfig
from worker.integrations.errors import IntegrationConfigError
from worker.integrations.http import HttpClient
from worker.tools.base import Tool, ToolContext

CONNECTOR_CONTRACT = "stagehand.connector/v1"
# Thread-level timeout headroom over the HTTP deadline, so the client normally
# classifies a slow call itself instead of the engine abandoning its thread.
TIMEOUT_GRACE_MS = 1000

_IDEMPOTENCY = {"natural", "key", "none"}
_RECONCILIATION = {"not_needed", "lookup", "manual"}


class NoOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Operation:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: str  # method name: handler(input: dict, call: Call) -> dict
    side_effect: bool = False
    idempotency: str = "natural"
    reconciliation: str = "not_needed"
    lookup: str | None = None  # method name: lookup(input: dict, call: Call) -> dict | None


@dataclass(frozen=True)
class Call:
    """Per-attempt facts a handler may send to the target."""

    connection: str
    deadline_ms: int  # epoch ms; send as X-Request-Deadline (HttpClient does)
    idempotency_key: str | None = None  # stable per logical invocation
    run_id: str | None = None


class Connector:
    """Base class. Subclasses set ``system``, ``version`` and ``operations``."""

    contract: ClassVar[str] = CONNECTOR_CONTRACT
    system: ClassVar[str]
    version: ClassVar[int] = 1  # major version; connections pin it ("helpdesk@1")
    description: ClassVar[str] = ""
    options_model: ClassVar[type[BaseModel]] = NoOptions
    operations: ClassVar[tuple[Operation, ...]] = ()

    def __init__(self, conn: ConnectionConfig, client: HttpClient, options: BaseModel) -> None:
        self.conn = conn
        self.http = client
        self.options = options

    @classmethod
    def connector_id(cls) -> str:
        return f"{cls.system}@{cls.version}"


def validate_connector(cls: type[Connector]) -> None:
    """Structural contract checks, run at registration."""
    if getattr(cls, "contract", None) != CONNECTOR_CONTRACT:
        raise IntegrationConfigError(f"{cls.__name__}: unsupported contract {getattr(cls, 'contract', None)!r}")
    if not getattr(cls, "system", "") or "__" in cls.system:
        raise IntegrationConfigError(f"{cls.__name__}: needs a 'system' name without '__'")
    if not cls.operations:
        raise IntegrationConfigError(f"{cls.__name__}: declares no operations")
    seen: set[str] = set()
    for op in cls.operations:
        where = f"{cls.connector_id()}.{op.name}"
        if op.name in seen or "__" in op.name or not op.name.replace("_", "").isalnum():
            raise IntegrationConfigError(f"{where}: operation names must be unique identifiers without '__'")
        seen.add(op.name)
        if not callable(getattr(cls, op.handler, None)):
            raise IntegrationConfigError(f"{where}: handler {op.handler!r} is not a method")
        if op.idempotency not in _IDEMPOTENCY or op.reconciliation not in _RECONCILIATION:
            raise IntegrationConfigError(f"{where}: unknown idempotency/reconciliation class")
        if not op.side_effect and (op.idempotency != "natural" or op.reconciliation != "not_needed"):
            raise IntegrationConfigError(f"{where}: a read-only operation is naturally idempotent")
        if op.side_effect and op.idempotency == "natural":
            raise IntegrationConfigError(f"{where}: a side effect cannot be 'natural'; use key or none")
        if op.reconciliation == "lookup" and not callable(getattr(cls, op.lookup or "", None)):
            raise IntegrationConfigError(f"{where}: reconciliation 'lookup' needs a lookup method")
        if op.side_effect and op.idempotency == "none" and op.reconciliation == "not_needed":
            raise IntegrationConfigError(
                f"{where}: an unprotected side effect must declare lookup or manual reconciliation")


class ConnectorTool(Tool):
    """One operation of one connection, exposed as a tool."""

    def __init__(self, connector: Connector, op: Operation) -> None:
        conn = connector.conn
        self.connector = connector
        self.operation = op
        self.name = f"{conn.name}__{op.name}"
        self.description = f"[{conn.name}] {op.description}"
        self.input_model = op.input_model
        self.output_model = op.output_model
        self.side_effect = op.side_effect
        self.idempotency = op.idempotency
        self.reconciliation = op.reconciliation
        # The HTTP deadline is the connection timeout; the engine's thread
        # timeout gets headroom over it.
        self.request_timeout_ms = conn.timeout_ms
        self.timeout_ms = conn.timeout_ms + TIMEOUT_GRACE_MS
        self.max_retries = conn.max_retries
        self.allowed_owners = (frozenset(str(o) for o in conn.allowed_owners)
                               if conn.allowed_owners is not None else None)

    def _call(self, ctx: ToolContext | None) -> Call:
        conn = self.connector.conn
        deadline = (ctx.deadline_ms if ctx and ctx.deadline_ms else None) or \
            int(time.time() * 1000) + self.request_timeout_ms
        return Call(connection=conn.name, deadline_ms=deadline,
                    idempotency_key=ctx.idempotency_key if ctx else None,
                    run_id=ctx.run_id if ctx else None)

    def execute(self, input_data: dict[str, Any]) -> dict[str, Any]:
        return getattr(self.connector, self.operation.handler)(input_data, self._call(None))

    def execute_effect(self, input_data: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        return getattr(self.connector, self.operation.handler)(input_data, self._call(ctx))

    def reconcile(self, ctx: ToolContext) -> dict[str, Any] | None:
        lookup = getattr(self.connector, self.operation.lookup or "")
        return lookup(ctx.input or {}, self._call(ctx))

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "connection": self.connector.conn.name,
            "connector": self.connector.connector_id(),
            "contract": self.connector.contract,
            "allowed_owners": sorted(self.allowed_owners) if self.allowed_owners is not None else None,
        }


# --- connector types and connections ---------------------------------------------------------

_CONNECTORS: dict[str, type[Connector]] = {}


def register_connector(cls: type[Connector], *, replace: bool = False) -> None:
    validate_connector(cls)
    key = cls.connector_id()
    if key in _CONNECTORS and _CONNECTORS[key] is not cls and not replace:
        raise IntegrationConfigError(f"connector {key} is already registered")
    _CONNECTORS[key] = cls


def connector_types() -> dict[str, type[Connector]]:
    return dict(_CONNECTORS)


def build_connection(conn: ConnectionConfig, secret: str | None) -> list[ConnectorTool]:
    cls = _CONNECTORS.get(conn.connector)
    if cls is None:
        available = sorted(k for k in _CONNECTORS if k.startswith(conn.system + "@"))
        raise IntegrationConfigError(
            f"connection {conn.name!r}: connector {conn.connector} is not installed"
            + (f" (available: {available})" if available else ""))
    try:
        options = cls.options_model.model_validate(conn.options)
    except ValidationError as exc:
        raise IntegrationConfigError(f"connection {conn.name!r}: invalid options: {exc}") from exc
    connector = cls(conn, HttpClient(conn, secret), options)
    return [ConnectorTool(connector, op) for op in cls.operations]
