"""Connection configuration: which external systems this deployment may call.

Connections are operator configuration (a JSON file named by
``INTEGRATIONS_FILE``), never workflow or model input. A workflow can only reach
a connection through a tool named ``<connection>__<operation>``, and its tool
allowlist is fixed at save time, so model output cannot redirect a call to
another system or another customer's credentials.

Everything is validated when the worker starts; a bad file stops the worker
with the reason instead of failing runs later.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from worker.integrations.errors import IntegrationConfigError

_NAME = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")  # no "__": it separates connection and operation
DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost", "::1")


class AuthConfig(BaseModel):
    """How to authenticate. Secrets are read from the named environment variable."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["none", "bearer", "header"] = "none"
    token_env: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]*$")
    header: str = Field(default="X-Api-Key", pattern=r"^[A-Za-z0-9-]+$")


class ConnectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=32)
    # "<system>@<major version>", e.g. "helpdesk@1": the connector contract this
    # connection expects. A worker without that exact major version refuses it.
    connector: str = Field(pattern=r"^[a-z][a-z0-9_]*@[0-9]+$")
    base_url: str
    auth: AuthConfig = AuthConfig()
    timeout_ms: int = Field(default=5000, ge=100, le=60_000)
    connect_timeout_ms: int = Field(default=2000, ge=50, le=30_000)
    max_retries: int = Field(default=2, ge=0, le=5)
    description: str = Field(default="", max_length=200)
    # Accounts (user ids) whose workflows may use this connection. None: every
    # account of this deployment. Enforced by the API when a workflow is saved
    # and by the worker before every call (worker.integrations.policy).
    allowed_owners: list[uuid.UUID] | None = None
    options: dict[str, Any] = {}

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _NAME.fullmatch(v):
            raise ValueError("lowercase letters, digits and single underscores, starting with a letter")
        return v

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        parts = urlsplit(v)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http(s) URL with a host")
        if parts.query or parts.fragment or parts.username or parts.password:
            raise ValueError("must not contain credentials, a query or a fragment")
        return v.rstrip("/")

    @property
    def system(self) -> str:
        return self.connector.split("@")[0]

    @property
    def major_version(self) -> int:
        return int(self.connector.split("@")[1])


class IntegrationsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    connections: list[ConnectionConfig] = []


def environment() -> dict[str, str]:
    """The worker's .env files merged under the process environment (which wins).

    pydantic-settings reads .env into Settings without exporting it, so values
    such as connection tokens set only in .env would otherwise be invisible.
    """
    from dotenv import dotenv_values

    from worker.config import _env_files

    merged: dict[str, str] = {}
    for path in _env_files():
        if Path(path).is_file():
            merged.update({k: v for k, v in dotenv_values(path).items() if v is not None})
    merged.update(os.environ)
    return merged


def allowed_hosts(env: dict[str, str] | None = None) -> tuple[str, ...]:
    raw = (env if env is not None else environment()).get("INTEGRATION_ALLOWED_HOSTS", "")
    hosts = tuple(h.strip().lower() for h in raw.split(",") if h.strip())
    return hosts or DEFAULT_ALLOWED_HOSTS


def _is_loopback(host: str) -> bool:
    h = host.lower().rstrip(".")
    # "localhost." and "ip6-localhost" resolve here too (audit B-6).
    if h in ("localhost", "ip6-localhost", "ip6-loopback") or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_egress(conn: ConnectionConfig, hosts: tuple[str, ...]) -> None:
    """Only listed hosts; plain http only to this machine."""
    parts = urlsplit(conn.base_url)
    host = (parts.hostname or "").lower()
    if host not in hosts:
        raise IntegrationConfigError(
            f"connection {conn.name!r}: host {host!r} is not in INTEGRATION_ALLOWED_HOSTS {list(hosts)}"
        )
    if parts.scheme == "http" and not _is_loopback(host):
        raise IntegrationConfigError(f"connection {conn.name!r}: plain http is only allowed to loopback hosts")


def resolve_secret(conn: ConnectionConfig, env: dict[str, str] | None = None) -> str | None:
    if conn.auth.type == "none":
        return None
    if not conn.auth.token_env:
        raise IntegrationConfigError(f"connection {conn.name!r}: auth {conn.auth.type!r} needs token_env")
    value = (env if env is not None else environment()).get(conn.auth.token_env, "")
    if not value:
        raise IntegrationConfigError(
            f"connection {conn.name!r}: environment variable {conn.auth.token_env} is not set"
        )
    return value


def read_file(path: str | Path) -> IntegrationsFile:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise IntegrationConfigError(f"cannot read integrations file {path}: {exc}") from exc
    try:
        parsed = IntegrationsFile.model_validate(data)
    except ValidationError as exc:
        raise IntegrationConfigError(f"invalid integrations file {path}: {exc}") from exc
    names = [c.name for c in parsed.connections]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise IntegrationConfigError(f"duplicate connection names: {dupes}")
    return parsed
