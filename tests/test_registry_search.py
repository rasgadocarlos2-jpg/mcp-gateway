"""Tests for the registry's in-memory search + resolve.

These exercise the pure-Python ranking and routing, without opening any
real downstream processes.
"""
from __future__ import annotations

from mcp_gateway.config import GatewayConfig, ResilienceConfig
from mcp_gateway.registry import DownstreamError, Registry, ToolEntry, _ServerHandle
from mcp_gateway.resilience import ServerResilience


def _make_registry_with_tools(tools: list[ToolEntry]) -> Registry:
    r = Registry(GatewayConfig())
    # Group tools by server, build dummy server handles without live sessions.
    by_server: dict[str, list[ToolEntry]] = {}
    for t in tools:
        by_server.setdefault(t.server, []).append(t)
    from mcp_gateway.config import ServerConfig

    for name, entries in by_server.items():
        cfg = ServerConfig(name=name, command=["x"])
        handle = _ServerHandle(
            cfg=cfg,
            session=None,  # type: ignore[arg-type]
            tools=entries,
            resilience=ServerResilience(ResilienceConfig()),
        )
        r._servers[name] = handle
    r._tools = list(tools)
    return r


def test_search_ranks_name_matches_first() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description="open a file and return bytes"),
        ToolEntry(server="fs", name="write_file", description="save bytes to a file"),
        ToolEntry(server="git", name="commit", description="create a commit on the file tree"),
    ])
    out = r.search("file")
    names = [t.qualified_name for t, _ in out]
    assert names[0] in {"fs.read_file", "fs.write_file"}
    assert "git.commit" in names
    # Tools with 'file' in the name must outrank the one that only has it in the description.
    name_score = next(s for t, s in out if t.name == "read_file")
    desc_score = next(s for t, s in out if t.name == "commit")
    assert name_score > desc_score


def test_search_limit() -> None:
    tools = [ToolEntry(server="s", name=f"t{i}", description="query match") for i in range(10)]
    r = _make_registry_with_tools(tools)
    assert len(r.search("query", limit=3)) == 3


def test_search_empty_query_returns_all_zero_scored() -> None:
    tools = [ToolEntry(server="s", name=f"t{i}", description="") for i in range(3)]
    r = _make_registry_with_tools(tools)
    out = r.search("", limit=10)
    assert len(out) == 3
    assert all(score == 0.0 for _, score in out)


def test_search_no_match_returns_empty() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description="file bytes"),
    ])
    assert r.search("kubernetes") == []


def test_resolve_qualified() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description=""),
        ToolEntry(server="git", name="read_file", description=""),
    ])
    handle, tool = r.resolve("fs.read_file")
    assert handle.cfg.name == "fs"
    assert tool.name == "read_file"


def test_resolve_bare_unambiguous() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description=""),
        ToolEntry(server="git", name="commit", description=""),
    ])
    handle, tool = r.resolve("commit")
    assert handle.cfg.name == "git"


def test_resolve_bare_ambiguous_raises() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description=""),
        ToolEntry(server="git", name="read_file", description=""),
    ])
    import pytest

    with pytest.raises(DownstreamError, match="ambiguous"):
        r.resolve("read_file")


def test_resolve_unknown_raises() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description=""),
    ])
    import pytest

    with pytest.raises(DownstreamError, match="unknown"):
        r.resolve("nope")


def test_search_server_filter() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description="open a file"),
        ToolEntry(server="git", name="read_commit", description="open a commit"),
    ])
    out = r.search("read", server="fs")
    assert len(out) == 1
    assert out[0][0].server == "fs"


def test_search_pagination_offset() -> None:
    tools = [ToolEntry(server="s", name=f"match_{i}", description="query match") for i in range(5)]
    r = _make_registry_with_tools(tools)
    page1 = r.search("match", limit=2, offset=0)
    page2 = r.search("match", limit=2, offset=2)
    page3 = r.search("match", limit=2, offset=4)
    assert len(page1) == 2
    assert len(page2) == 2
    assert len(page3) == 1
    # No duplicates between pages.
    seen = {t.qualified_name for t, _ in page1 + page2 + page3}
    assert len(seen) == 5


def test_search_unicode_normalization() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="s", name="busca", description="procurar café quente"),
    ])
    assert len(r.search("cafe")) == 1
    assert len(r.search("CAFÉ")) == 1


def test_resolve_unknown_server_raises() -> None:
    r = _make_registry_with_tools([
        ToolEntry(server="fs", name="read_file", description=""),
    ])
    import pytest

    with pytest.raises(DownstreamError, match="unknown server"):
        r.resolve("missing.read_file")
