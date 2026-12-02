"""Phase 27: connector destination policy (DNS rebinding, private networks,
cloud metadata, redirects) and the trusted-plugin boundary."""

from __future__ import annotations

import http.server
import json
import sys
import threading
import types
from collections.abc import Iterator

import pytest

from worker.integrations.config import ConnectionConfig
from worker.integrations.errors import IntegrationConfigError, IntegrationEgressError, IntegrationRejectedError
from worker.integrations.http import HttpClient
from worker.integrations.loader import PluginAPI, load_connections, load_plugins
from worker.integrations.netpolicy import DestinationPolicy, check_address, parse_cidrs, resolve_checked
from worker.tools.base import ToolExecutionError, ToolTransientError

OPEN = DestinationPolicy()


# --- address rules ---------------------------------------------------------------------------

@pytest.mark.parametrize("address", [
    "169.254.169.254", "169.254.170.2", "fd00:ec2::254", "100.100.100.200",  # cloud metadata
    "169.254.1.1", "fe80::1",                                                  # link-local
    "0.0.0.0", "::", "224.0.0.1", "ff02::1", "255.255.255.255", "240.0.0.1",   # not routable
])
def test_never_allowed_addresses_are_refused_even_with_a_cidr_opt_in(address: str) -> None:
    wide = DestinationPolicy(parse_cidrs("10.0.0.0/8,192.168.0.0/16,100.64.0.0/10"))
    with pytest.raises(IntegrationEgressError):
        check_address("api.example.com", address, wide)


@pytest.mark.parametrize("address", ["127.0.0.1", "127.8.8.8", "::1", "::ffff:127.0.0.1"])
def test_a_public_name_that_rebinds_to_loopback_is_refused(address: str) -> None:
    with pytest.raises(IntegrationEgressError, match="loopback"):
        check_address("api.example.com", address, OPEN)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "[::1]"])
def test_loopback_names_may_reach_loopback(host: str) -> None:
    assert check_address(host, "127.0.0.1" if "." in host or host == "localhost" else "::1", OPEN).is_loopback


@pytest.mark.parametrize("address", ["10.1.2.3", "172.16.0.9", "192.168.1.20", "100.64.0.1", "fd12:3456::1",
                                     "::ffff:10.0.0.1"])
def test_private_addresses_need_an_explicit_cidr(address: str) -> None:
    with pytest.raises(IntegrationEgressError, match="private"):
        check_address("desk.internal", address, OPEN)


def test_an_allowed_private_cidr_opens_only_that_range() -> None:
    policy = DestinationPolicy(parse_cidrs("10.20.0.0/16"))
    assert str(check_address("desk.internal", "10.20.3.4", policy)) == "10.20.3.4"
    with pytest.raises(IntegrationEgressError):
        check_address("desk.internal", "10.21.0.1", policy)


def test_public_addresses_are_allowed() -> None:
    assert str(check_address("api.example.com", "93.184.216.34", OPEN)) == "93.184.216.34"


@pytest.mark.parametrize("raw", ["169.254.0.0/16", "169.254.169.254/32", "0.0.0.0/0", "fe80::/10", "nonsense"])
def test_cidr_settings_cannot_open_forbidden_ranges(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_cidrs(raw)


def test_every_resolved_address_must_pass() -> None:
    """A mixed answer (public + private) is refused instead of racing on connection order."""
    def resolver(_h: str, _p: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.5"]

    with pytest.raises(IntegrationEgressError):
        resolve_checked("api.example.com", 443, OPEN, resolver)


def test_resolution_failure_is_a_refusal() -> None:
    def resolver(_h: str, _p: int) -> list[str]:
        raise OSError("nxdomain")

    with pytest.raises(IntegrationEgressError, match="cannot resolve"):
        resolve_checked("nope.example.com", 443, OPEN, resolver)


# --- the HTTP client against a real local server --------------------------------------------

class _Handler(http.server.BaseHTTPRequestHandler):
    hits: list[str] = []

    def do_GET(self) -> None:  # noqa: N802
        _Handler.hits.append(self.headers.get("Host", ""))
        if self.path.endswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return
        body = json.dumps({"ok": True, "host": self.headers.get("Host")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a: object) -> None:
        pass


@pytest.fixture()
def local_server() -> Iterator[int]:
    _Handler.hits = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _conn(url: str) -> ConnectionConfig:
    return ConnectionConfig(name="probe", connector="helpdesk@1", base_url=url, auth={"type": "none"},
                            timeout_ms=2000, connect_timeout_ms=500)


def test_dns_rebinding_to_loopback_never_reaches_the_server(local_server: int) -> None:
    """An allowed public name whose DNS answer flips to 127.0.0.1 (the classic
    rebinding attack) is refused before any connection is made."""
    rebinding = HttpClient(_conn(f"https://desk.example.com:{local_server}/x"), None, policy=OPEN,
                           resolver=lambda _h, _p: ["127.0.0.1"])
    with pytest.raises(IntegrationEgressError) as info:
        rebinding.request("GET", "/ping")
    assert _Handler.hits == []
    assert info.value.connection == "probe"
    assert isinstance(info.value, ToolExecutionError) and not isinstance(info.value, ToolTransientError)


def test_the_client_connects_to_the_validated_address_not_a_second_lookup(local_server: int) -> None:
    """The resolver answers once; a later (rebinding) answer is never used."""
    answers = iter([["127.0.0.1"], ["169.254.169.254"]])
    client = HttpClient(_conn(f"http://localhost:{local_server}/x"), None, policy=OPEN,
                        resolver=lambda _h, _p: next(answers))
    data = client.request("GET", "/ping")
    assert data["ok"] is True
    assert data["host"] == f"localhost:{local_server}"  # Host header keeps the configured name
    with pytest.raises(IntegrationEgressError, match="metadata"):
        client.request("GET", "/ping")  # the second request resolves again and is refused
    assert len(_Handler.hits) == 1


def test_redirects_are_refused_not_followed(local_server: int) -> None:
    client = HttpClient(_conn(f"http://127.0.0.1:{local_server}/x"), None, policy=OPEN)
    with pytest.raises(IntegrationRejectedError, match="redirect not followed"):
        client.request("GET", "/redirect")
    assert len(_Handler.hits) == 1


def test_a_bad_private_cidr_setting_stops_start_up(tmp_path) -> None:
    path = tmp_path / "integrations.json"
    path.write_text(json.dumps({"version": 1, "connections": []}))
    with pytest.raises(IntegrationConfigError, match="never allowed"):
        load_connections(str(path), env={"INTEGRATION_ALLOWED_PRIVATE_CIDRS": "169.254.0.0/16"})


# --- trusted plugin boundary ----------------------------------------------------------------

def _plugin(name: str, register) -> str:  # type: ignore[no-untyped-def]
    module = types.ModuleType(name)
    module.register = register  # type: ignore[attr-defined]
    sys.modules[name] = module
    return name


def test_plugin_names_must_be_module_names() -> None:
    for bad in ("../evil", "/tmp/evil.py", "evil;rm", "evil plugin"):
        with pytest.raises(IntegrationConfigError, match="module name"):
            load_plugins(bad)


def test_plugin_registration_is_sealed_after_register_returns() -> None:
    kept: list[PluginAPI] = []
    name = _plugin("stagehand_test_plugin_sealed", lambda api: kept.append(api))
    try:
        load_plugins(name)
        assert kept and kept[0].sealed
        with pytest.raises(IntegrationConfigError, match="closed"):
            kept[0].provider("late_provider", lambda s: None)
    finally:
        sys.modules.pop(name, None)


def test_a_plugin_cannot_replace_a_builtin_tool_or_provider() -> None:
    from worker.tools.registry import get_tool

    calc = get_tool("calculator")
    name = _plugin("stagehand_test_plugin_shadow", lambda api: api.tool(calc))
    try:
        with pytest.raises(IntegrationConfigError, match="already registered"):
            load_plugins(name)
    finally:
        sys.modules.pop(name, None)
    name = _plugin("stagehand_test_plugin_reserved", lambda api: api.provider("ollama", lambda s: None))
    try:
        with pytest.raises(IntegrationConfigError, match="reserved"):
            load_plugins(name)
    finally:
        sys.modules.pop(name, None)


def test_a_failing_plugin_stops_start_up_with_its_name() -> None:
    def boom(_api: PluginAPI) -> None:
        raise RuntimeError("kaput")

    name = _plugin("stagehand_test_plugin_boom", boom)
    try:
        with pytest.raises(IntegrationConfigError, match="stagehand_test_plugin_boom.*kaput"):
            load_plugins(name)
    finally:
        sys.modules.pop(name, None)
