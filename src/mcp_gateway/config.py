"""Config schema for mcp-gateway.

A config is a YAML file with a list of downstream MCP servers and a few
gateway-level settings. Only stdio downstream transport is supported in v0.1;
HTTP downstream is scheduled for v0.2.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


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

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError(
                "server name must contain only letters, digits, '-' or '_'"
            )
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


class GatewayConfig(BaseModel):
    """Top-level gateway config."""

    model_config = ConfigDict(extra="forbid")

    name: str = "mcp-gateway"
    audit_db: str = "mcp-gateway.db"
    servers: list[ServerConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_server_names(self) -> GatewayConfig:
        seen: set[str] = set()
        for s in self.servers:
            if s.name in seen:
                raise ValueError(f"duplicate server name: '{s.name}'")
            seen.add(s.name)
        return self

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
