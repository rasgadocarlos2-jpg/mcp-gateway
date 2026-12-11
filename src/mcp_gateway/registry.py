"""Downstream server registry.

The registry holds live connections to every enabled downstream MCP server,
keeps a flat index of their tools, and routes `execute_tool` calls to the
right connection with resilience applied (timeout, concurrency, rate limit,
circuit breaker).

Scope for v0.2: stdio downstream. HTTP downstream is tracked separately.
"""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .config import GatewayConfig, ServerConfig
from .resilience import ServerResilience

log = logging.getLogger("mcp_gateway.registry")

_WORD_RE = re.compile(r"[A-Za-z0-9]+")


def _normalize(text: str) -> str:
    """Unicode-normalize and casefold a search token."""
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).casefold()


def _tokenize(text: str) -> list[str]:
    """Split on non-alphanumerics; underscores, hyphens, dots all count as separators."""
    return _WORD_RE.findall(_normalize(text or ""))


@dataclass
class ToolEntry:
    """One downstream tool, exposed to the upstream client."""

    server: str
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)

    @property
    def qualified_name(self) -> str:
        return f"{self.server}.{self.name}"

    def to_summary(self) -> dict[str, Any]:
        return {
            "server": self.server,
            "name": self.name,
            "qualified_name": self.qualified_name,
            "description": self.description,
        }


@dataclass
class _ServerHandle:
    cfg: ServerConfig
    session: ClientSession
    resilience: ServerResilience
    tools: list[ToolEntry] = field(default_factory=list)


class DownstreamError(RuntimeError):
    """A downstream server call failed or the server is not registered."""


class Registry:
    """Async-lifecycle registry: open with `connect_all`, close with `aclose`."""

    def __init__(self, config: GatewayConfig):
        self.config = config
        self._stack = AsyncExitStack()
        self._servers: dict[str, _ServerHandle] = {}
        self._tools: list[ToolEntry] = []
        self._connect_errors: dict[str, str] = {}

    @property
    def tools(self) -> list[ToolEntry]:
        return list(self._tools)

    @property
    def servers(self) -> list[str]:
        return list(self._servers.keys())

    @property
    def connect_errors(self) -> dict[str, str]:
        return dict(self._connect_errors)

    async def connect_all(self) -> None:
        for cfg in self.config.enabled_servers():
            try:
                await self._connect_one(cfg)
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                self._connect_errors[cfg.name] = msg
                log.warning("failed to connect downstream %r: %s", cfg.name, msg)

    async def _connect_one(self, cfg: ServerConfig) -> None:
        if cfg.transport != "stdio":
            log.warning(
                "server %r: transport %r downstream not supported, skipping",
                cfg.name,
                cfg.transport,
            )
            self._connect_errors[cfg.name] = f"unsupported transport: {cfg.transport}"
            return
        assert cfg.command is not None
        params = StdioServerParameters(
            command=cfg.command[0],
            args=list(cfg.command[1:]),
            env={**os.environ, **cfg.env} if cfg.env else None,
            cwd=cfg.cwd,
        )
        transport = await self._stack.enter_async_context(stdio_client(params))
        read, write = transport
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        listed = await session.list_tools()
        entries: list[ToolEntry] = []
        for t in listed.tools:
            if not cfg.tools.allows(t.name):
                continue
            entries.append(
                ToolEntry(
                    server=cfg.name,
                    name=t.name,
                    description=t.description or "",
                    input_schema=t.inputSchema or {},
                )
            )
        self._servers[cfg.name] = _ServerHandle(
            cfg=cfg,
            session=session,
            tools=entries,
            resilience=ServerResilience(cfg.resilience),
        )
        self._tools.extend(entries)
        log.info("connected %r, %d tool(s) exposed", cfg.name, len(entries))

    async def aclose(self) -> None:
        await self._stack.aclose()
        self._servers.clear()
        self._tools.clear()

    def search(
        self,
        query: str,
        limit: int = 20,
        *,
        server: str | None = None,
        offset: int = 0,
    ) -> list[tuple[ToolEntry, float]]:
        """Rank tools by keyword overlap with name + description.

        - Score: 2 pts per token matching tool name/server, 1 pt per token in
          the description. Server-name tokens score the same as the tool name.
        - Unicode normalized (`café` matches `cafe`).
        - Deterministic tie-breaker: higher score first, then qualified name.
        - `server`: restrict to one downstream.
        - `offset`: skip N results (for pagination).
        - Empty query returns the first `limit` tools in registration order.
        """
        tokens = _tokenize(query)
        pool = [t for t in self._tools if server is None or t.server == server]
        scored: list[tuple[ToolEntry, float]] = []
        for tool in pool:
            if not tokens:
                scored.append((tool, 0.0))
                continue
            name_tokens = set(_tokenize(f"{tool.server} {tool.name}"))
            desc_tokens = set(_tokenize(tool.description))
            score = 0.0
            for tok in tokens:
                if tok in name_tokens:
                    score += 2.0
                elif tok in desc_tokens:
                    score += 1.0
            if score > 0:
                scored.append((tool, score))
        scored.sort(key=lambda x: (-x[1], x[0].qualified_name))
        offset = max(0, int(offset))
        return scored[offset : offset + limit]

    def resolve(self, name: str) -> tuple[_ServerHandle, ToolEntry]:
        """Find the server handle and tool entry for a tool name."""
        if "." in name:
            server, tool_name = name.split(".", 1)
            handle = self._servers.get(server)
            if not handle:
                raise DownstreamError(f"unknown server: '{server}'")
            for tool in handle.tools:
                if tool.name == tool_name:
                    return handle, tool
            raise DownstreamError(f"unknown tool '{tool_name}' on server '{server}'")

        matches: list[tuple[_ServerHandle, ToolEntry]] = []
        for handle in self._servers.values():
            for tool in handle.tools:
                if tool.name == name:
                    matches.append((handle, tool))
        if not matches:
            raise DownstreamError(f"unknown tool: '{name}'")
        if len(matches) > 1:
            servers = ", ".join(sorted(h.cfg.name for h, _ in matches))
            raise DownstreamError(
                f"ambiguous tool '{name}': present on {servers}. "
                f"Use a qualified name like 'server.{name}'."
            )
        return matches[0]

    async def call_tool(self, name: str, args: dict[str, Any] | None) -> Any:
        """Call a downstream tool via the server's resilience bundle."""
        handle, tool = self.resolve(name)

        async def _do() -> Any:
            return await handle.session.call_tool(tool.name, arguments=args or {})

        return await handle.resilience.run(_do)
