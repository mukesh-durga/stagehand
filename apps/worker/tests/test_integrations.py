"""Phase 25: connection config validation, HTTP error classification, and contracts."""

from __future__ import annotations

import json
import time

import pytest

from worker.ai.model_router import ProviderConfigError, get_provider, provider_names, register_provider
from worker.ai.providers.mock_provider import MockModelProvider
from worker.integrations import connectors  # noqa: F401 - registers the example connectors
from worker.integrations.config import ConnectionConfig, read_file
from worker.integrations.connector import Connector, Operation, connector_types, validate_connector
from worker.integrations.contract_testing import (
    ContractViolation,
    check_provider_contract,
    check_tool_contract,
)
from worker.integrations.errors import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationDeadlineError,
    IntegrationNotFoundError,
    IntegrationRateLimitedError,
    IntegrationRejectedError,
    IntegrationServerError,
    IntegrationTimeoutError,
    IntegrationUnavailableError,
)
from worker.integrations.http import HttpClient
from worker.integrations.loader import load_connections, load_plugins
from worker.tools.base import ToolAmbiguousError, ToolExecutionError, ToolTransientError
from worker.tools.registry import get_tool, list_tools, unregister_tool

from .integration_support import MockSystems

# --- configuration ---------------------------------------------------------------------------


def _write(tmp_path, data) -> str:
    path = tmp_path / "integrations.json"
    path.write_text(json.dumps(data))
    return str(path)


def test_example_configuration_loads_and_registers_one_tool_per_operation(connected: MockSystems) -> None:
    names = set(list_tools())
    assert {"acme_desk__create_ticket", "acme_desk__get_ticket", "acme_docs__ingest_document",
            "acme_kb__search", "globex_desk__create_ticket"} <= names
    tool = get_tool("acme_desk__create_ticket")
    assert tool.describe()["connector"] == "helpdesk@1" and tool.describe()["contract"] == "stagehand.connector/v1"
    assert tool.idempotency == "key" and tool.request_timeout_ms < tool.timeout_ms


@pytest.mark.parametrize("change, message", [
    ({"name": "Acme"}, "lowercase"),
    ({"name": "acme__desk"}, "lowercase"),
    ({"connector": "helpdesk@9"}, "not installed"),
    ({"connector": "crm@1"}, "not installed"),
    ({"base_url": "http://example.com/helpdesk"}, "INTEGRATION_ALLOWED_HOSTS"),
    ({"base_url": "ftp://127.0.0.1/x"}, "http(s)"),
    ({"base_url": "http://user:pw@127.0.0.1/x"}, "credentials"),
    ({"auth": {"type": "bearer", "token_env": "MISSING_TOKEN"}}, "MISSING_TOKEN is not set"),
    ({"auth": {"type": "bearer"}}, "needs token_env"),
    ({"options": {"priority_map": {"severe": "P1"}}}, "invalid options"),
    ({"options": {"queue": "x", "surprise": True}}, "invalid options"),
    ({"timeout_ms": 10}, "timeout_ms"),
    ({"extra_field": 1}, "extra"),
])
def test_invalid_connections_are_refused_at_load(tmp_path, mock_systems: MockSystems, change, message) -> None:
    data = mock_systems.connections(acme_desk=change)
    with pytest.raises(IntegrationConfigError, match=message):
        load_connections(_write(tmp_path, data), env=mock_systems.env())
    assert "acme_desk__create_ticket" not in list_tools()  # nothing half-registered


def test_duplicate_connection_names_are_refused(tmp_path, mock_systems: MockSystems) -> None:
    data = mock_systems.connections()
    data["connections"].append(dict(data["connections"][0]))
    with pytest.raises(IntegrationConfigError, match="duplicate"):
        read_file(_write(tmp_path, data))


def test_plain_http_is_only_allowed_to_loopback(tmp_path, mock_systems: MockSystems) -> None:
    data = mock_systems.connections(acme_desk={"base_url": "http://desk.internal/x"})
    env = {**mock_systems.env(), "INTEGRATION_ALLOWED_HOSTS": "desk.internal,127.0.0.1"}
    with pytest.raises(IntegrationConfigError, match="loopback"):
        load_connections(_write(tmp_path, data), env=env)


def test_a_tool_name_collision_is_refused(tmp_path, connected: MockSystems) -> None:
    with pytest.raises(IntegrationConfigError, match="already registered"):
        load_connections(_write(tmp_path, connected.connections()), env=connected.env())


def test_connector_contract_is_checked_at_registration() -> None:
    class NoLookup(Connector):
        system = "broken"
        operations = (Operation("put", "x", connectors.IngestInput, connectors.IngestOutput, handler="put",
                                side_effect=True, idempotency="none", reconciliation="lookup"),)

        def put(self, data, call):  # pragma: no cover - never called
            return {}

    with pytest.raises(IntegrationConfigError, match="lookup method"):
        validate_connector(NoLookup)

    class Unprotected(NoLookup):
        operations = (Operation("put", "x", connectors.IngestInput, connectors.IngestOutput, handler="put",
                                side_effect=True, idempotency="none"),)

    with pytest.raises(IntegrationConfigError, match="lookup or manual"):
        validate_connector(Unprotected)


# --- error classification against the live mock systems ----------------------------------------


def _client(systems: MockSystems, tenant="acme", system="helpdesk", token=None, **conn) -> HttpClient:
    cfg = ConnectionConfig(name="probe", connector=f"{system}@1", base_url=f"{systems.base}/{tenant}/{system}",
                           auth={"type": "bearer", "token_env": "X"}, timeout_ms=conn.pop("timeout_ms", 1500),
                           connect_timeout_ms=300, **conn)
    return HttpClient(cfg, token if token is not None else systems.tokens[tenant][system])


_TICKET = {"subject": "s", "priority": "P3", "queue": "q", "tags": []}


@pytest.mark.parametrize("fault, error, safe_to_retry, maybe_applied", [
    ("unavailable", IntegrationUnavailableError, True, False),
    ("rate_limited", IntegrationRateLimitedError, True, False),
    ("server_error", IntegrationServerError, None, True),
    ("lost_response", IntegrationTimeoutError, None, True),
    ("slow_response:2500", IntegrationTimeoutError, None, True),
])
def test_failures_are_classified_by_whether_the_target_may_have_applied_them(
        mock_systems: MockSystems, fault, error, safe_to_retry, maybe_applied) -> None:
    mock_systems.faults("acme", "create_ticket", fault)
    with pytest.raises(error) as info:
        _client(mock_systems).request("POST", "/v1/tickets", body=_TICKET, idempotency_key=f"k-{fault}")
    exc = info.value
    assert isinstance(exc, ToolTransientError) is bool(safe_to_retry)
    assert isinstance(exc, ToolAmbiguousError) is maybe_applied
    if isinstance(exc, IntegrationRateLimitedError):
        assert exc.retry_after_s == 1.0
    applied = [e for e in mock_systems.snapshot()["log"] if e["outcome"] == "applied"]
    # Ambiguous cases really are ambiguous: lost/slow responses were applied, the 500 was not.
    assert bool(applied) is fault.startswith(("lost_response", "slow_response"))


def test_permanent_errors_are_not_retryable(mock_systems: MockSystems) -> None:
    with pytest.raises(IntegrationAuthError):
        _client(mock_systems, token="wrong").request("GET", "/v1/tickets/x")
    with pytest.raises(IntegrationAuthError):  # a valid token for another tenant
        _client(mock_systems, token=mock_systems.tokens["globex"]["helpdesk"]).request("GET", "/v1/tickets/x")
    with pytest.raises(IntegrationNotFoundError):
        _client(mock_systems).request("GET", "/v1/tickets/nope")
    with pytest.raises(IntegrationRejectedError, match="priority must be one of"):
        _client(mock_systems).request("POST", "/v1/tickets", body={**_TICKET, "priority": "urgent"})
    for exc_type in (IntegrationAuthError, IntegrationRejectedError):
        assert issubclass(exc_type, ToolExecutionError) and not issubclass(exc_type, ToolTransientError)


def test_connection_refused_is_definitely_not_applied(mock_systems: MockSystems) -> None:
    cfg = ConnectionConfig(name="probe", connector="helpdesk@1", base_url="http://127.0.0.1:9/acme/helpdesk",
                           connect_timeout_ms=300)
    with pytest.raises(IntegrationUnavailableError):
        HttpClient(cfg, None).request("GET", "/v1/tickets/x")


def test_the_target_refuses_a_request_after_its_deadline(mock_systems: MockSystems) -> None:
    mock_systems.faults("acme", "create_ticket", "slow_apply:600")
    deadline = int(time.time() * 1000) + 300
    with pytest.raises((IntegrationTimeoutError, IntegrationDeadlineError)):
        _client(mock_systems).request("POST", "/v1/tickets", body=_TICKET, idempotency_key="late",
                                      deadline_ms=deadline)
    time.sleep(0.5)  # let the server finish its slow path
    assert mock_systems.snapshot()["tickets"] == []  # not applied after the deadline
    with pytest.raises(IntegrationDeadlineError):
        _client(mock_systems).request("GET", "/v1/tickets/x", deadline_ms=int(time.time() * 1000) - 1)


def test_idempotency_key_replays_and_detects_reuse(mock_systems: MockSystems) -> None:
    c = _client(mock_systems)
    a = c.request("POST", "/v1/tickets", body=_TICKET, idempotency_key="same")
    b = c.request("POST", "/v1/tickets", body=_TICKET, idempotency_key="same")
    assert a["id"] == b["id"] and b["replayed"] and not a["replayed"]
    with pytest.raises(IntegrationRejectedError, match="different_request"):
        c.request("POST", "/v1/tickets", body={**_TICKET, "subject": "other"}, idempotency_key="same")


def test_secrets_never_appear_in_reprs_or_errors(mock_systems: MockSystems) -> None:
    token = mock_systems.tokens["acme"]["helpdesk"]
    client = _client(mock_systems)
    assert token not in repr(client)
    mock_systems.faults("acme", "create_ticket", "server_error")
    with pytest.raises(IntegrationServerError) as info:
        client.request("POST", "/v1/tickets", body=_TICKET)
    assert token not in str(info.value)


# --- contracts -------------------------------------------------------------------------------


def test_every_registered_tool_meets_the_tool_contract(connected: MockSystems) -> None:
    for name in list_tools():
        check_tool_contract(get_tool(name))


def test_tool_contract_catches_unsafe_declarations(connected: MockSystems) -> None:
    tool = get_tool("acme_docs__ingest_document")
    tool.reconciliation = "not_needed"  # none + not_needed: an unprotected side effect
    try:
        with pytest.raises(ContractViolation, match="does not fit"):
            check_tool_contract(tool)
    finally:
        tool.reconciliation = "lookup"


def test_every_example_connector_validates() -> None:
    assert {"helpdesk@1", "docstore@1", "knowledge@1"} <= set(connector_types())
    for cls in connector_types().values():
        validate_connector(cls)


def test_mock_provider_meets_the_provider_contract() -> None:
    check_provider_contract(MockModelProvider(), model="mock-cheap")
    check_provider_contract(MockModelProvider(report_usage=False), model="mock-cheap")


def test_plugin_registers_a_provider_without_engine_changes(monkeypatch) -> None:
    """The example plugin adds MODEL_PROVIDER=openai_compatible via STAGEHAND_PLUGINS."""
    registered = load_plugins("worker.integrations.examples.openai_compatible")
    assert "openai_compatible" in provider_names() and registered in ([], ["provider openai_compatible"])
    from worker.config import get_settings

    settings = get_settings().model_copy(update={"model_provider": "openai_compatible"})
    provider = get_provider(settings)
    assert provider.kind == "openai_compatible"
    from worker.ai.pricing import price_for

    assert price_for("openai_compatible", "qwen2.5:0.5b").source == "local_compute"  # loopback base URL


def test_unknown_provider_and_reserved_names_are_refused() -> None:
    from worker.config import get_settings

    with pytest.raises(ProviderConfigError, match="not installed"):
        get_provider(get_settings().model_copy(update={"model_provider": "nonexistent"}))
    with pytest.raises(ProviderConfigError, match="reserved"):
        register_provider("ollama", lambda s: None)


def test_missing_or_broken_plugins_stop_start_up() -> None:
    with pytest.raises(IntegrationConfigError, match="cannot be imported"):
        load_plugins("no_such_module_for_stagehand")
    with pytest.raises(IntegrationConfigError, match="register"):
        load_plugins("json")  # importable, but not a plugin


def test_unregister_keeps_builtins() -> None:
    with pytest.raises(ValueError):
        unregister_tool("calculator")


def test_deployment_catalog_lists_connection_tools_without_secrets(tmp_path) -> None:
    """The file the API reads via TOOL_CATALOG_EXTRA (infra/integrations/example.json)."""
    from pathlib import Path

    from worker.tools.export_catalog import connection_catalog, render

    example = Path(__file__).resolve().parents[3] / "infra" / "integrations" / "example.json"
    tools = connection_catalog(str(example))
    names = {t["name"] for t in tools}
    assert len(tools) == 2 * 2 + 2 * 1 + 2 * 1  # helpdesk: 2 ops, docstore: 1, knowledge: 1; two customers
    assert {"acme_desk__create_ticket", "globex_kb__search", "acme_docs__ingest_document"} <= names
    # Users see what a tool does and how it is protected; not where or how it authenticates.
    assert all("auth" not in t and "base_url" not in t for t in tools)
    assert "TOKEN" not in render(tools)
    entry = next(t for t in tools if t["name"] == "acme_docs__ingest_document")
    assert (entry["idempotency"], entry["reconciliation"], entry["connector"]) == ("none", "lookup", "docstore@1")


def test_secrets_and_egress_settings_are_read_from_dotenv_too(tmp_path, monkeypatch) -> None:
    """pydantic-settings does not export .env; integrations read it explicitly (process env wins)."""
    from worker import config as worker_config
    from worker.integrations.config import environment

    dotenv = tmp_path / ".env"
    dotenv.write_text("ONLY_IN_DOTENV_TOKEN=from-file\nINTEGRATION_ALLOWED_HOSTS=desk.internal\nBOTH=file\n")
    monkeypatch.setattr(worker_config, "_env_files", lambda: (str(dotenv),))
    monkeypatch.setenv("BOTH", "process")
    env = environment()
    assert env["ONLY_IN_DOTENV_TOKEN"] == "from-file" and env["BOTH"] == "process"
    cfg = ConnectionConfig(name="desk", connector="helpdesk@1", base_url="https://desk.internal/h",
                           auth={"type": "bearer", "token_env": "ONLY_IN_DOTENV_TOKEN"})
    from worker.integrations.config import allowed_hosts, check_egress, resolve_secret

    assert resolve_secret(cfg) == "from-file"
    check_egress(cfg, allowed_hosts())  # allowed by the .env value
