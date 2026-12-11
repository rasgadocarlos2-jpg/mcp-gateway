"""Tests for the SQLite audit log."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from mcp_gateway.audit import AuditLog, hash_args, normalize_error_code


def test_hash_args_stable() -> None:
    a = hash_args({"b": 2, "a": 1})
    b = hash_args({"a": 1, "b": 2})
    assert a == b
    assert len(a) == 16


def test_hash_args_empty_short_circuits() -> None:
    assert hash_args(None) == ""
    assert hash_args({}) == ""
    assert hash_args([]) == ""


def test_hash_args_differs_for_different_payloads() -> None:
    assert hash_args({"a": 1}) != hash_args({"a": 2})


def test_record_and_tail(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    audit = AuditLog(db)
    audit.record(
        kind="search_tools",
        server=None,
        tool=None,
        args={"query": "hello"},
        ok=True,
        error=None,
        latency_ms=12,
    )
    audit.record(
        kind="execute_tool",
        server="fs",
        tool="read_file",
        args={"path": "/x"},
        ok=False,
        error="DownstreamError: boom",
        latency_ms=250,
    )
    rows = audit.tail(limit=10)
    assert len(rows) == 2
    assert rows[0]["kind"] == "search_tools"
    assert rows[0]["ok"] == 1
    assert rows[1]["kind"] == "execute_tool"
    assert rows[1]["server"] == "fs"
    assert rows[1]["ok"] == 0
    assert rows[1]["latency_ms"] == 250


def test_wal_mode_enabled(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "audit.db"
    AuditLog(db)
    with sqlite3.connect(db) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert mode.lower() == "wal"


def test_normalize_error_code_known() -> None:
    assert normalize_error_code(TimeoutError()) == "timeout"
    assert normalize_error_code(None) is None
    assert normalize_error_code(ValueError("x")) == "downstream_error"


def test_tail_filters_by_server_and_client(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.db")
    audit.record(
        kind="execute_tool", server="fs", tool="read", args=None, ok=True,
        error=None, latency_ms=1, client_id="alice", request_id="r1",
    )
    audit.record(
        kind="execute_tool", server="fs", tool="read", args=None, ok=True,
        error=None, latency_ms=1, client_id="bob", request_id="r2",
    )
    audit.record(
        kind="execute_tool", server="git", tool="commit", args=None, ok=False,
        error="boom", latency_ms=1, error_code="downstream_error",
        client_id="alice", request_id="r3",
    )
    by_server = audit.tail(server="fs")
    assert len(by_server) == 2
    by_client = audit.tail(client_id="alice")
    assert len(by_client) == 2
    by_request = audit.tail(request_id="r3")
    assert len(by_request) == 1
    errors = audit.tail(status="error")
    assert len(errors) == 1 and errors[0]["error_code"] == "downstream_error"


def test_tail_since_filter(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.db")
    audit.record(
        kind="search_tools", server=None, tool=None, args=None, ok=True,
        error=None, latency_ms=1,
    )
    future = datetime.now(UTC) + timedelta(hours=1)
    assert audit.tail(since=future) == []
    past = datetime.now(UTC) - timedelta(hours=1)
    assert len(audit.tail(since=past)) == 1


def test_record_redacts_error_messages(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.db")
    audit.record(
        kind="execute_tool", server="fs", tool="read", args=None, ok=False,
        error="Authorization: Bearer secrettoken1234567890abcdef",
        latency_ms=1,
    )
    (row,) = audit.tail()
    assert "secrettoken1234567890abcdef" not in (row["error"] or "")
    assert "REDACTED" in (row["error"] or "")


def test_vacuum_drops_old_rows(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.db", retention_days=1)
    audit.record(
        kind="search_tools", server=None, tool=None, args=None, ok=True,
        error=None, latency_ms=1,
    )
    # Manually age the row to 5 days ago.
    import sqlite3
    old_ts = (datetime.now(UTC) - timedelta(days=5)).isoformat(timespec="milliseconds")
    with sqlite3.connect(audit.path) as conn:
        conn.execute("UPDATE calls SET ts = ?", (old_ts,))
        conn.commit()
    deleted = audit.vacuum()
    assert deleted == 1
    assert audit.tail() == []


def test_audit_write_failure_does_not_raise(tmp_path: Path, monkeypatch) -> None:
    audit = AuditLog(tmp_path / "audit.db")

    def _boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(audit, "_connect", _boom)
    # Must not propagate.
    audit.record(
        kind="search_tools", server=None, tool=None, args=None, ok=True,
        error=None, latency_ms=1,
    )


def test_tail_respects_limit(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.db")
    for i in range(5):
        audit.record(
            kind="search_tools",
            server=None,
            tool=None,
            args={"i": i},
            ok=True,
            error=None,
            latency_ms=i,
        )
    assert len(audit.tail(limit=3)) == 3
