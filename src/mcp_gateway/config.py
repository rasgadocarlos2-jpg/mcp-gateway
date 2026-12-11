"""Config schema for mcp-gateway.

A config is a YAML file with downstream MCP servers and optional sections for
auth, resilience, and logging. All new sections in v0.2 default to safe
backwards-compatible values so v0.1 configs still load unchanged.
"""
from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# ---------- tool filter ----------


class ToolFilter(BaseModel):
    """Per-server tool allow/deny list.

    If `include` is non-empty, only tools whose names match are exposed.
    Names in `exclude` are always dropped. `exclude` wins over `include`.
    """

    model_config = ConfigDict(extra="forbid")

    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)

    def allows(self, tool_name: str) -> bool:
        if tool_name in self.exclude:
            return False
        return not (self.include and tool_name not in self.include)


# ---------- resilience ----------


class ResilienceConfig(BaseModel):
    """Per-server resilience knobs.

    Defaults are conservative: a 30s timeout, 8-way concurrency, 20 req/s burst,
    and a circuit breaker that trips after 5 consecutive failures and tries one
    probe every 30 seconds.
    """

    model_config = ConfigDict(extra="forbid")

    timeout_s: float = Field(default=30.0, gt=0.0, le=600.0)
    max_concurrency: int = Field(default=8, ge=1, le=256)
    rate_limit_per_s: float = Field(default=20.0, gt=0.0, le=10_000.0)
    rate_burst: int = Field(default=40, ge=1, le=10_000)
    circuit_failure_threshold: int = Field(default=5, ge=1, le=1000)
    circuit_reset_s: float = Field(default=30.0, gt=0.0, le=3600.0)
    max_response_bytes: int = Field(default=2_000_000, ge=1024)


# ---------- auth ----------


class ClientConfig(BaseModel):
    """A named client. `token` may be a literal or `env:ENV_VAR_NAME`."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("client name must contain only letters, digits, '-' or '_'")
        return v


class PolicyRule(BaseModel):
    """One authz rule. Matching is glob-style; the first matching rule wins.

    Defaults to allowing everything. Any non-empty `policies` list switches the
    engine to default-deny: a request must match an `allow` rule to pass.
    """

    model_config = ConfigDict(extra="forbid")

    effect: Literal["allow", "deny"] = "allow"
    client: str = "*"
    action: str = "*"
    server: str = "*"
    tool: str = "*"

    def matches(
        self, *, client_id: str, action: str, server: str | None, tool: str | None
    ) -> bool:
        return (
            fnmatch.fnmatchcase(client_id, self.client)
            and fnmatch.fnmatchcase(action, self.action)
            and fnmatch.fnmatchcase(server or "", self.server)
            and fnmatch.fnmatchcase(tool or "", self.tool)
        )


class AuthConfig(BaseModel):
    """Bearer-token auth config.

    - `token_env`: name of the env var holding the shared token.
      Defaults to `MCP_GATEWAY_TOKEN`.
    - `require_for_http`: if true (default), the HTTP transport refuses
      connections without a valid bearer token.
    - `clients`: additional named tokens (so each caller has an identity).
    - `policies`: authz rules.
    """

    model_config = ConfigDict(extra="forbid")

    token_env: str = "MCP_GATEWAY_TOKEN"
    require_for_http: bool = True
    clients: list[ClientConfig] = Field(default_factory=list)
    policies: list[PolicyRule] = Field(default_factory=list)


# ---------- logging ----------


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_output: bool = Field(default=False, alias="json")


# ---------- audit ----------


class AuditConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = "mcp-gateway.db"
    retention_days: int = Field(default=30, ge=0, le=3650)


# ---------- server ----------


class ServerConfig(BaseModel):
    """A single downstream MCP server."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    transport: Literal["stdio", "http"] = "stdio"
    enabled: bool = True
    command: list[str] | None = None
    url: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    tools: ToolFilter = Field(default_factory=ToolFilter)
    resilience: ResilienceConfig = Field(default_factory=ResilienceConfig)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("server name must contain only letters, digits, '-' or '_'")
        return v

    @model_validator(mode="after")
    def _transport_requirements(self) -> ServerConfig:
        if self.transport == "stdio":
            if not self.command:
                raise ValueError(f"server '{self.name}': stdio transport requires 'command'")
            if self.url:
                raise ValueError(f"server '{self.name}': stdio transport cannot set 'url'")
        else:
            if not self.url:
                raise ValueError(f"server '{self.name}': http transport requires 'url'")
            if self.command:
                raise ValueError(f"server '{self.name}': http transport cannot set 'command'")
        return self


# ---------- top level ----------


class GatewayConfig(BaseModel):
    """Top-level gateway config."""

    model_config = ConfigDict(extra="forbid")

    name: str = "mcp-gateway"
    # v0.1 compat: a bare top-level `audit_db:` still works.
    audit_db: str | None = None
    servers: list[ServerConfig] = Field(default_factory=list)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)

    @model_validator(mode="after")
    def _unique_server_names(self) -> GatewayConfig:
        seen: set[str] = set()
        for s in self.servers:
            if s.name in seen:
                raise ValueError(f"duplicate server name: '{s.name}'")
            seen.add(s.name)
        return self

    @model_validator(mode="after")
    def _merge_legacy_audit_db(self) -> GatewayConfig:
        if self.audit_db:
            # Legacy top-level `audit_db` wins over default path only.
            if self.audit.path == "mcp-gateway.db":
                object.__setattr__(self.audit, "path", self.audit_db)
        return self

    @property
    def audit_db_path(self) -> str:
        """Resolved audit DB path, preferring the new section."""
        return self.audit.path

    def enabled_servers(self) -> list[ServerConfig]:
        return [s for s in self.servers if s.enabled]


def load_config(path: str | Path) -> GatewayConfig:
    """Parse and validate a YAML config file."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"config not found: {p}")
    with p.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"config must be a YAML mapping, got {type(raw).__name__}")
    return GatewayConfig.model_validate(raw)
