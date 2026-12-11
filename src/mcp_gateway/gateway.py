"""Gateway FastMCP server.

Exposes two meta-tools to the upstream client:

- `search_tools(query)` returns a ranked list of downstream tools.
- `execute_tool(name, args)` dispatches to the right downstream server.

Both are instrumented with the audit log.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from mcp.server.fastmcp import FastMCP

from .audit import AuditLog
from .config import GatewayConfig
from .registry import DownstreamError, Registry

log = logging.getLogger("mcp_gateway.gateway")


def build_server(config: GatewayConfig, registry: Registry, audit: AuditLog) -> FastMCP:
    """Build the upstream FastMCP server, wiring meta-tools to registry + audit."""

    mcp = FastMCP(config.name)

    @mcp.tool()
    async def search_tools(query: str = "", limit: int = 20) -> dict[str, Any]:
        """Search tools across every connected downstream MCP server.

        Args:
            query: keywords to match against tool names and descriptions. Empty
                returns the first `limit` tools in registration order.
            limit: cap on results (1-100).

        Returns a dict with `matches`: list of `{server, name, qualified_name,
        description, score}`.
        """
        started = time.monotonic()
        limit = max(1, min(int(limit), 100))
        error: str | None = None
        matches: list[dict[str, Any]] = []
        try:
            ranked = registry.search(query, limit=limit)
            matches = [{**tool.to_summary(), "score": score} for tool, score in ranked]
            return {"query": query, "count": len(matches), "matches": matches}
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            audit.record(
                kind="search_tools",
                server=None,
                tool=None,
                args={"query": query, "limit": limit},
                ok=error is None,
                error=error,
                latency_ms=int((time.monotonic() - started) * 1000),
            )

    @mcp.tool()
    async def execute_tool(name: str, args: dict[str, Any] | None = None) -> Any:
        """Call a downstream tool by its name.

        Args:
            name: tool name, qualified as `server.tool` when ambiguous.
            args: arguments to pass to the downstream tool.

        Returns the downstream result.
        """
        started = time.monotonic()
        error: str | None = None
        server_name: str | None = None
        tool_name: str | None = None
        try:
            try:
                handle, tool = registry.resolve(name)
                server_name = handle.cfg.name
                tool_name = tool.name
            except DownstreamError as exc:
                error = str(exc)
                raise
            result = await handle.session.call_tool(tool.name, arguments=args or {})
            return result
        except Exception as exc:
            if error is None:
                error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            audit.record(
                kind="execute_tool",
                server=server_name,
                tool=tool_name,
                args=args,
                ok=error is None,
                error=error,
                latency_ms=int((time.monotonic() - started) * 1000),
            )

    return mcp
