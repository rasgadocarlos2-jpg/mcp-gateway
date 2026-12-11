"""Gateway FastMCP server.

Exposes two meta-tools to the upstream client:

- `search_tools(query, limit, server=None, offset=0)` — ranked tool listing.
- `execute_tool(name, args)` — dispatches to the right downstream server.

Both are instrumented with request ids, the audit log, and the policy engine.
Over stdio the caller is `local-stdio`; over HTTP it is identified via the
`Authorization: Bearer <token>` header.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from mcp.server.fastmcp import FastMCP

from .audit import AuditLog, normalize_error_code
from .config import GatewayConfig
from .observability import new_request_id, set_client_id, set_request_id
from .registry import DownstreamError, Registry
from .resilience import CircuitOpen, RateLimited
from .security import (
    LOCAL_STDIO,
    Authenticator,
    AuthError,
    ForbiddenError,
    PolicyEngine,
    Principal,
    redact,
)

log = logging.getLogger("mcp_gateway.gateway")


def _principal_for_stdio() -> Principal:
    return LOCAL_STDIO


def build_server(
    config: GatewayConfig,
    registry: Registry,
    audit: AuditLog,
    *,
    authenticator: Authenticator | None = None,
    policy: PolicyEngine | None = None,
    principal_resolver=_principal_for_stdio,
) -> FastMCP:
    """Build the upstream FastMCP server.

    `principal_resolver` is called once per tool invocation to identify the
    caller. For stdio it returns `LOCAL_STDIO`. For HTTP, the caller is
    resolved from an `Authorization` header at the transport layer and set
    on the context var before this function sees it; the default resolver
    reads the current context.
    """
    authenticator = authenticator or Authenticator(config.auth, required=False)
    policy = policy or PolicyEngine(config)
    mcp = FastMCP(config.name)

    @mcp.tool()
    async def search_tools(
        query: str = "",
        limit: int = 20,
        server: str | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search tools across every connected downstream MCP server.

        Args:
            query: keywords to match against tool names and descriptions. Empty
                returns the first `limit` tools in registration order.
            limit: cap on results (1–100).
            server: restrict to one downstream server.
            offset: skip N results (for pagination).

        Returns `{query, server, count, offset, matches}`.
        """
        rid = new_request_id()
        set_request_id(rid)
        started = time.monotonic()
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        error: str | None = None
        error_code: str | None = None
        principal = principal_resolver()
        set_client_id(principal.client_id)
        try:
            policy.authorize(principal, action="search", server=server, tool=None)
            ranked = registry.search(query, limit=limit, server=server, offset=offset)
            matches = [{**tool.to_summary(), "score": score} for tool, score in ranked]
            return {
                "query": query,
                "server": server,
                "count": len(matches),
                "offset": offset,
                "matches": matches,
            }
        except Exception as exc:
            error = redact(f"{type(exc).__name__}: {exc}")
            error_code = normalize_error_code(exc)
            raise
        finally:
            audit.record(
                kind="search_tools",
                server=server,
                tool=None,
                args={"query": query, "limit": limit, "server": server, "offset": offset},
                ok=error is None,
                error=error,
                error_code=error_code,
                latency_ms=int((time.monotonic() - started) * 1000),
                request_id=rid,
                client_id=principal.client_id,
            )

    @mcp.tool()
    async def execute_tool(name: str, args: dict[str, Any] | None = None) -> Any:
        """Call a downstream tool by its name.

        Args:
            name: tool name, qualified as `server.tool` when ambiguous.
            args: arguments to pass to the downstream tool.
        """
        rid = new_request_id()
        set_request_id(rid)
        started = time.monotonic()
        error: str | None = None
        error_code: str | None = None
        server_name: str | None = None
        tool_name: str | None = None
        principal = principal_resolver()
        set_client_id(principal.client_id)
        try:
            handle, tool = registry.resolve(name)
            server_name = handle.cfg.name
            tool_name = tool.name
            policy.authorize(
                principal, action="execute", server=server_name, tool=tool_name
            )
            result = await registry.call_tool(name, args)
            return result
        except (DownstreamError, ForbiddenError, AuthError, RateLimited, CircuitOpen) as exc:
            error = redact(f"{type(exc).__name__}: {exc}")
            error_code = normalize_error_code(exc)
            raise
        except TimeoutError as exc:
            error = redact(f"timeout after {handle.cfg.resilience.timeout_s if handle else '?'}s")
            error_code = "timeout"
            raise exc
        except Exception as exc:
            # Never leak the raw downstream error message to the caller;
            # log the redacted form, surface a generic one.
            log.exception("execute_tool failed")
            error = redact(f"{type(exc).__name__}: {exc}")
            error_code = normalize_error_code(exc)
            raise RuntimeError("downstream error") from None
        finally:
            audit.record(
                kind="execute_tool",
                server=server_name,
                tool=tool_name,
                args=args,
                ok=error is None,
                error=error,
                error_code=error_code,
                latency_ms=int((time.monotonic() - started) * 1000),
                request_id=rid,
                client_id=principal.client_id,
            )

    return mcp
