"""SQLite audit log for mcp-gateway.

Every meta-tool call (`search_tools`, `execute_tool`) is recorded with a
timestamp, the downstream server, the tool name, a SHA-256 hash of the args
(never the raw args, for privacy), success/error, and latency in ms.

The DB runs in WAL mode so the CLI `logs` subcommand can tail reads while
the gateway is still writing.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT    NOT NULL,
    kind         TEXT    NOT NULL,
    server       TEXT,
    tool         TEXT,
    arg_hash     TEXT,
    ok           INTEGER NOT NULL,
    error        TEXT,
    latency_ms   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS idx_calls_server ON calls(server);
"""


def hash_args(args: Any) -> str:
    """SHA-256 of the args' canonical JSON form. Short-circuits for None/empty."""
    if args is None or args == {} or args == []:
        return ""
    try:
        payload = json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)
    except TypeError:
        payload = repr(args)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class AuditLog:
    """Thin synchronous wrapper around a WAL-mode SQLite audit DB."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._init_db()

    def _init_db(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=5.0)
        try:
            yield conn
        finally:
            conn.close()

    def record(
        self,
        *,
        kind: str,
        server: str | None,
        tool: str | None,
        args: Any,
        ok: bool,
        error: str | None,
        latency_ms: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO calls (ts, kind, server, tool, arg_hash, ok, error, latency_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now_iso(),
                    kind,
                    server,
                    tool,
                    hash_args(args),
                    1 if ok else 0,
                    error,
                    int(latency_ms),
                ),
            )

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT ts, kind, server, tool, arg_hash, ok, error, latency_ms "
                "FROM calls ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]
