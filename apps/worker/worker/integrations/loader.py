"""Load plugins and configured connections at worker start-up.

``STAGEHAND_PLUGINS`` names Python modules (comma-separated) that the operator
installed. Each must define ``register(api: PluginAPI)``.

Trust boundary (Phase 27). Plugins are **trusted, in-process operator code
and are not sandboxed**: once imported, a plugin runs with the worker's
privileges (its environment, database credentials and network). The loader
does not and cannot contain a malicious plugin. What it does guarantee:

* plugins come only from deployment configuration, never from a workflow,
  a model or an API request;
* a module name must be a dotted Python identifier (no paths or files);
* registration is only possible while ``register(api)`` runs; the API object
  is sealed afterwards, so a plugin cannot add tools or providers later;
* a plugin cannot replace a built-in or already registered tool, provider or
  connector;
* every loaded plugin is logged with the file it was imported from, so an
  operator can audit what code the worker runs.

``INTEGRATIONS_FILE`` names the JSON connection file (see ``config.py``).

Any problem raises ``IntegrationConfigError`` and the worker does not start.
"""

from __future__ import annotations

import importlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from worker.integrations import connectors as _builtin_connectors  # noqa: F401 - registers examples
from worker.integrations.config import allowed_hosts, check_egress, environment, read_file, resolve_secret
from worker.integrations.connector import Connector, register_connector
from worker.integrations.errors import IntegrationConfigError

logger = logging.getLogger(__name__)

PLUGIN_API_VERSION = 1
_MODULE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


@dataclass
class PluginAPI:
    """What a plugin may register. Versioned: plugins can check ``version``."""

    version: int = PLUGIN_API_VERSION
    registered: list[str] = field(default_factory=list)
    sealed: bool = False

    def _check_open(self) -> None:
        if self.sealed:
            raise IntegrationConfigError("plugin registration is closed (only allowed inside register(api))")

    def connector(self, cls: type[Connector]) -> None:
        self._check_open()
        register_connector(cls)
        self.registered.append(f"connector {cls.connector_id()}")

    def provider(self, name: str, factory: Callable[[Any], Any], *, pricing: Callable[[str], Any] | None = None
                 ) -> None:
        from worker.ai.model_router import register_provider

        self._check_open()
        register_provider(name, factory, pricing=pricing)
        self.registered.append(f"provider {name}")

    def tool(self, tool: Any) -> None:
        from worker.integrations.contract_testing import check_tool_contract
        from worker.tools.registry import register_tool

        self._check_open()
        check_tool_contract(tool)
        try:
            register_tool(tool)
        except ValueError as exc:
            raise IntegrationConfigError(str(exc)) from exc
        self.registered.append(f"tool {tool.name}")


_loaded_plugins: set[str] = set()


def load_plugins(spec: str) -> list[str]:
    registered: list[str] = []
    for module_name in [m.strip() for m in (spec or "").split(",") if m.strip()]:
        if not _MODULE_NAME.match(module_name):
            raise IntegrationConfigError(f"plugin {module_name!r} is not a Python module name")
        if module_name in _loaded_plugins:
            continue
        try:
            module = importlib.import_module(module_name)
        except ImportError as exc:
            raise IntegrationConfigError(f"plugin {module_name!r} cannot be imported: {exc}") from exc
        register = getattr(module, "register", None)
        if not callable(register):
            raise IntegrationConfigError(f"plugin {module_name!r} has no register(api) function")
        api = PluginAPI()
        try:
            register(api)
        except IntegrationConfigError:
            raise
        except Exception as exc:  # noqa: BLE001 - any plugin failure stops start-up, named
            raise IntegrationConfigError(f"plugin {module_name!r} failed to register: {exc}") from exc
        finally:
            api.sealed = True
        _loaded_plugins.add(module_name)
        logger.warning("trusted plugin %s loaded from %s (not sandboxed): %s",
                       module_name, getattr(module, "__file__", "?"), api.registered)
        registered.extend(api.registered)
    return registered


def load_connections(path: str, env: dict[str, str] | None = None) -> list[str]:
    """Register one tool per operation of every configured connection."""
    from worker.integrations.connector import build_connection
    from worker.tools.registry import register_tool

    from worker.integrations.netpolicy import DestinationPolicy

    env = env if env is not None else environment()
    parsed = read_file(path)
    hosts = allowed_hosts(env)
    try:
        DestinationPolicy.from_env(env)  # fail at start-up, not on the first call
    except ValueError as exc:
        raise IntegrationConfigError(str(exc)) from exc
    tools = []
    for conn in parsed.connections:
        check_egress(conn, hosts)
        tools.extend(build_connection(conn, resolve_secret(conn, env)))
    for tool in tools:  # all validated before any is registered
        try:
            register_tool(tool)
        except ValueError as exc:
            raise IntegrationConfigError(str(exc)) from exc
    return [t.name for t in tools]


def load_integrations(settings: Any) -> dict[str, list[str]]:
    plugins = load_plugins(settings.stagehand_plugins)
    tools = load_connections(settings.integrations_file) if settings.integrations_file else []
    if plugins or tools:
        logger.info("integrations loaded: plugins=%s connection_tools=%s", plugins, tools)
    return {"plugins": plugins, "connection_tools": tools}
