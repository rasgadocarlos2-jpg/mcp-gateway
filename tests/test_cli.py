"""Smoke tests for the typer CLI (no real downstream processes)."""
from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from mcp_gateway.audit import AuditLog
from mcp_gateway.cli import _parse_since, app

runner = CliRunner()


def _config(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "config.yml"
    p.write_text(body, encoding="utf-8")
    return p


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "mcp-gateway" in result.stdout


def test_doctor_invalid_config(tmp_path: Path) -> None:
    bad = tmp_path / "config.yml"
    bad.write_text("servers:\n  - name: 'with space'\n    command: ['x']\n", encoding="utf-8")
    result = runner.invoke(app, ["doctor", str(bad)])
    assert result.exit_code == 2


def test_doctor_lists_servers(tmp_path: Path) -> None:
    cfg = _config(
        tmp_path,
        """
servers: []
""",
    )
    result = runner.invoke(app, ["doctor", str(cfg)])
    assert result.exit_code == 0
    assert "config ok" in result.stdout


def test_logs_empty_db(tmp_path: Path) -> None:
    result = runner.invoke(app, ["logs", "--db", str(tmp_path / "missing.db")])
    assert result.exit_code == 1


def test_logs_json_output(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    audit = AuditLog(db)
    audit.record(
        kind="search_tools", server=None, tool=None, args=None, ok=True,
        error=None, latency_ms=1, request_id="r1", client_id="alice",
    )
    result = runner.invoke(app, ["logs", "--db", str(db), "--json"])
    assert result.exit_code == 0
    assert '"client_id": "alice"' in result.stdout


def test_logs_filters_by_server_and_status(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    audit = AuditLog(db)
    audit.record(
        kind="execute_tool", server="fs", tool="read", args=None, ok=True,
        error=None, latency_ms=1,
    )
    audit.record(
        kind="execute_tool", server="git", tool="commit", args=None, ok=False,
        error="boom", latency_ms=1, error_code="downstream_error",
    )
    result = runner.invoke(
        app, ["logs", "--db", str(db), "--server", "git", "--status", "error", "--json"]
    )
    assert result.exit_code == 0
    # Only the git/error row should appear.
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert '"server": "git"' in lines[0]


def test_run_http_rejects_public_without_flag(tmp_path: Path) -> None:
    cfg = _config(
        tmp_path,
        """
servers: []
auth:
  require_for_http: true
""",
    )
    result = runner.invoke(
        app, ["run", str(cfg), "-t", "http", "--host", "0.0.0.0"]
    )
    assert result.exit_code == 2


def test_run_http_rejects_missing_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("MCP_GATEWAY_TOKEN", raising=False)
    cfg = _config(
        tmp_path,
        """
servers: []
auth:
  require_for_http: true
""",
    )
    result = runner.invoke(app, ["run", str(cfg), "-t", "http"])
    assert result.exit_code == 2
    assert "MCP_GATEWAY_TOKEN" in result.stdout or "token" in result.stdout.lower()


def test_parse_since_formats() -> None:
    from datetime import UTC, datetime
    now = datetime.now(UTC)
    assert _parse_since(None) is None
    assert _parse_since("10m") < now
    assert _parse_since("2h") < now
    assert _parse_since("1d") < now
    iso = _parse_since("2026-01-01T00:00:00")
    assert iso is not None and iso.tzinfo is not None
