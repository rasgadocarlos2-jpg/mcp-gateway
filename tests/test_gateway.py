"""Gateway-level tests: audit wiring, policy enforcement, redaction."""
from __future__ import annotations

from pathlib import Path

import pytest

from mcp_gateway.audit import AuditLog
from mcp_gateway.config import (
    AuthConfig,
    GatewayConfig,
    PolicyRule,
    ResilienceConfig,
    ServerConfig,
)
from mcp_gateway.gateway import build_server
from mcp_gateway.registry import Registry, ToolEntry, _ServerHandle
from mcp_gateway.resilience import ServerResilience
from mcp_gateway.security import (
    LOCAL_STDIO,
    Principal,
)


class _StubSession:
    """A stand-in for an mcp.ClientSession that records call_tool invocations."""

    def __init__(self, result="ok", raises: Exception | None = None):
        self.result = result
        self.raises = raises
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.raises:
            raise self.raises
        return self.result


def _build(
    tools: list[tuple[str, str]],
    *,
    session: _StubSession | None = None,
    auth: AuthConfig | None = None,
    policies=None,
    principal: Principal = LOCAL_STDIO,
    audit_path: Path | None = None,
) -> tuple[AuditLog, Registry, build_server]:
    session = session or _StubSession()
    auth_cfg = auth or AuthConfig()
    if policies:
        auth_cfg = auth_cfg.model_copy(update={"policies": list(policies)})
    cfg = GatewayConfig(
        servers=[ServerConfig(name=s, command=["x"]) for s in {s for s, _ in tools}],
        auth=auth_cfg,
    )
    audit = AuditLog(audit_path or Path(":memory:"))  # :memory: ignored; use path
    registry = Registry(cfg)
    for server_name in {s for s, _ in tools}:
        server_cfg = next(s for s in cfg.servers if s.name == server_name)
        registry._servers[server_name] = _ServerHandle(
            cfg=server_cfg,
            session=session,  # type: ignore[arg-type]
            tools=[],
            resilience=ServerResilience(ResilienceConfig(rate_limit_per_s=1000, rate_burst=1000)),
        )
    for server_name, tool_name in tools:
        entry = ToolEntry(server=server_name, name=tool_name, description="")
        registry._servers[server_name].tools.append(entry)
        registry._tools.append(entry)
    server = build_server(
        cfg,
        registry,
        audit,
        principal_resolver=lambda: principal,
    )
    return audit, registry, server


async def _invoke(server_, tool_name, **kwargs):
    server = server_
    """Grab the FastMCP tool and call its underlying function directly."""
    tools = await server.list_tools()
    for t in tools:
        if t.name == tool_name:
            break
    else:
        raise AssertionError(f"tool {tool_name!r} not registered")
    # FastMCP stores the function on its internal manager.
    fn = server._tool_manager._tools[tool_name].fn
    return await fn(**kwargs)


async def test_search_tools_audits_success(tmp_path: Path) -> None:
    audit, _, server = _build(
        [("fs", "read_file"), ("fs", "write_file")],
        audit_path=tmp_path / "a.db",
    )
    result = await _invoke(server, "search_tools", query="read")
    assert result["count"] == 1
    rows = audit.tail()
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "search_tools"
    assert row["ok"] == 1
    assert row["client_id"] == "local-stdio"
    assert row["request_id"] is not None


async def test_execute_tool_calls_downstream_and_audits(tmp_path: Path) -> None:
    stub = _StubSession(result="downstream-result")
    audit, _, server = _build(
        [("fs", "read_file")],
        session=stub,
        audit_path=tmp_path / "a.db",
    )
    out = await _invoke(server, "execute_tool", name="fs.read_file", args={"path": "/x"})
    assert out == "downstream-result"
    assert stub.calls == [("read_file", {"path": "/x"})]
    (row,) = audit.tail()
    assert row["server"] == "fs" and row["tool"] == "read_file"
    assert row["ok"] == 1


async def test_execute_tool_forbidden_by_policy(tmp_path: Path) -> None:
    audit, _, server = _build(
        [("fs", "read_file")],
        policies=[PolicyRule(effect="allow", server="other")],
        audit_path=tmp_path / "a.db",
    )
    from mcp_gateway.security import ForbiddenError
    with pytest.raises(ForbiddenError):
        await _invoke(server, "execute_tool", name="fs.read_file")
    (row,) = audit.tail()
    assert row["ok"] == 0
    assert row["error_code"] == "forbidden"


async def test_execute_tool_unknown_tool_audit_has_not_found(tmp_path: Path) -> None:
    audit, _, server = _build(
        [("fs", "read_file")],
        audit_path=tmp_path / "a.db",
    )
    from mcp_gateway.registry import DownstreamError
    with pytest.raises(DownstreamError):
        await _invoke(server, "execute_tool", name="nope")
    (row,) = audit.tail()
    assert row["error_code"] == "not_found"


async def test_execute_tool_downstream_error_is_redacted_in_audit(tmp_path: Path) -> None:
    stub = _StubSession(raises=RuntimeError("Authorization: Bearer supersecrettok1234567890"))
    audit, _, server = _build(
        [("fs", "read_file")],
        session=stub,
        audit_path=tmp_path / "a.db",
    )
    with pytest.raises(RuntimeError):
        await _invoke(server, "execute_tool", name="fs.read_file")
    (row,) = audit.tail()
    assert "supersecrettok1234567890" not in (row["error"] or "")


async def test_search_tools_with_server_filter(tmp_path: Path) -> None:
    _, _, server = _build(
        [("fs", "read_file"), ("git", "commit")],
        audit_path=tmp_path / "a.db",
    )
    result = await _invoke(server, "search_tools", server="git", limit=50)
    assert result["count"] == 1
    assert result["matches"][0]["server"] == "git"


async def test_execute_tool_rate_limited_bubbles_error_code(tmp_path: Path) -> None:
    stub = _StubSession(result="ok")
    audit, registry, server = _build(
        [("fs", "read_file")],
        session=stub,
        audit_path=tmp_path / "a.db",
    )
    # Starve the server's bucket.
    for _ in range(1001):
        await registry._servers["fs"].resilience.bucket.try_acquire()
    from mcp_gateway.resilience import RateLimited
    with pytest.raises(RateLimited):
        await _invoke(server, "execute_tool", name="fs.read_file")
    (row,) = audit.tail()
    assert row["error_code"] == "rate_limited"
