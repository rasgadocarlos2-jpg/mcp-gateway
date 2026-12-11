"""Tests for the YAML config parser."""
from __future__ import annotations

from pathlib import Path

import pytest

from mcp_gateway.config import GatewayConfig, ServerConfig, ToolFilter, load_config


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "config.yml"
    p.write_text(body, encoding="utf-8")
    return p


def test_minimal_stdio_server_parses(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, """
servers:
  - name: fs
    command: ["uvx", "mcp-server-filesystem", "/tmp"]
"""))
    assert isinstance(cfg, GatewayConfig)
    assert len(cfg.servers) == 1
    s = cfg.servers[0]
    assert s.name == "fs"
    assert s.transport == "stdio"
    assert s.enabled is True
    assert s.command == ["uvx", "mcp-server-filesystem", "/tmp"]


def test_empty_config_is_valid(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, "servers: []\n"))
    assert cfg.servers == []
    assert cfg.name == "mcp-gateway"
    assert cfg.audit_db_path == "mcp-gateway.db"


def test_duplicate_server_names_rejected(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="duplicate"):
        load_config(_write(tmp_path, """
servers:
  - name: fs
    command: ["a"]
  - name: fs
    command: ["b"]
"""))


def test_stdio_without_command_rejected(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="stdio.*command"):
        load_config(_write(tmp_path, """
servers:
  - name: fs
    transport: stdio
"""))


def test_http_without_url_rejected(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="http.*url"):
        load_config(_write(tmp_path, """
servers:
  - name: remote
    transport: http
"""))


def test_stdio_rejects_url(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="cannot set 'url'"):
        load_config(_write(tmp_path, """
servers:
  - name: fs
    command: ["a"]
    url: "http://x"
"""))


def test_bad_server_name_rejected(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="letters, digits"):
        load_config(_write(tmp_path, """
servers:
  - name: "has space"
    command: ["a"]
"""))


def test_extra_fields_rejected(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="typo_field|extra"):
        load_config(_write(tmp_path, """
servers:
  - name: fs
    command: ["a"]
    typo_field: 1
"""))


def test_enabled_false_filtered(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, """
servers:
  - name: a
    command: ["x"]
  - name: b
    command: ["y"]
    enabled: false
"""))
    enabled = cfg.enabled_servers()
    assert [s.name for s in enabled] == ["a"]


def test_tool_filter_defaults_allow_all() -> None:
    f = ToolFilter()
    assert f.allows("anything") is True


def test_tool_filter_exclude() -> None:
    f = ToolFilter(exclude=["danger"])
    assert f.allows("safe") is True
    assert f.allows("danger") is False


def test_tool_filter_include_only() -> None:
    f = ToolFilter(include=["a", "b"])
    assert f.allows("a") is True
    assert f.allows("b") is True
    assert f.allows("c") is False


def test_tool_filter_exclude_wins_over_include() -> None:
    f = ToolFilter(include=["a", "b"], exclude=["a"])
    assert f.allows("a") is False
    assert f.allows("b") is True


def test_config_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.yml")


def test_non_mapping_top_level(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="mapping"):
        load_config(_write(tmp_path, "- just\n- a\n- list\n"))


def test_tool_filter_on_server(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, """
servers:
  - name: fs
    command: ["a"]
    tools:
      include: [read, write]
      exclude: [write]
"""))
    s: ServerConfig = cfg.servers[0]
    assert s.tools.allows("read") is True
    assert s.tools.allows("write") is False
    assert s.tools.allows("delete") is False


def test_env_and_cwd_round_trip(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, """
servers:
  - name: fs
    command: ["python", "-m", "svr"]
    env:
      LOG_LEVEL: debug
    cwd: /tmp
"""))
    s = cfg.servers[0]
    assert s.env == {"LOG_LEVEL": "debug"}
    assert s.cwd == "/tmp"
