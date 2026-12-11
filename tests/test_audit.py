"""Tests for the SQLite audit log."""
from __future__ import annotations

from pathlib import Path

from mcp_gateway.audit import AuditLog, hash_args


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
