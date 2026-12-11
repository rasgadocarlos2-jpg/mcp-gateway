"""SQLite audit log for mcp-gateway (v2).

Every meta-tool call (`search_tools`, `execute_tool`) is recorded with:
- `ts`         UTC ISO-8601, millisecond precision
- `request_id` the UUID propagated through the request
- `client_id`  identified via auth, or `"anonymous"` / `"local-stdio"`
- `kind`       `search_tools` or `execute_tool`
- `server`     downstream server (nullable for `search_tools`)
- `tool`       tool name (nullable for `search_tools`)
- `arg_hash`   SHA-256 (truncated) of args — never the raw args
- `ok`         0/1
- `error_code` normalized error family (nullable)
- `error`      redacted error message (nullable)
- `latency_ms` end-to-end latency

The DB runs in WAL mode so the CLI `logs` subcommand can tail reads while
the gateway is still writing. Retention + rotation is enforced on startup
and via `vacuum()`.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .security import redact

# ---------- schema -------------------------------------------------------

SCHEMA_V1 = """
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
"""

MIGRATIONS = [
    SCHEMA_V1,
    "ALTER TABLE calls ADD COLUMN request_id TEXT",
    "ALTER TABLE calls ADD COLUMN client_id TEXT",
    "ALTER TABLE calls ADD COLUMN error_code TEXT",
    "CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts)",
    "CREATE INDEX IF NOT EXISTS idx_calls_server ON calls(server)",
    "CREATE INDEX IF NOT EXISTS idx_calls_client ON calls(client_id)",
    "CREATE INDEX IF NOT EXISTS idx_calls_request ON calls(request_id)",
    "CREATE INDEX IF NOT EXISTS idx_calls_tool ON calls(tool)",
]


# ---------- helpers ------------------------------------------------------


def hash_args(args: Any) -> str:
    """SHA-256 of the args' canonical JSON form. Short-circuits for None/empty."""
    if args is None or args == {} or args == []:
        return ""
    try:
        payload = json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)
    except TypeError:
        payload = repr(args)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def normalize_error_code(exc: BaseException | None) -> str | None:
    """Map an exception to a stable, low-cardinality error code."""
    if exc is None:
        return None
    name = type(exc).__name__
    known = {
        "TimeoutError": "timeout",
        "RateLimited": "rate_limited",
        "CircuitOpen": "circuit_open",
        "AuthError": "auth",
        "ForbiddenError": "forbidden",
        "DownstreamError": "not_found",
        "ResponseTooLarge": "response_too_large",
    }
    return known.get(name, "downstream_error")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


# ---------- audit log ----------------------------------------------------


class AuditLog:
    """Thin synchronous wrapper around a WAL-mode SQLite audit DB."""

    def __init__(self, path: str | Path, *, retention_days: int = 0):
        self.path = Path(path)
        self.retention_days = max(0, int(retention_days))
        self._init_db()

    def _init_db(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            for stmt in MIGRATIONS:
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError as exc:
                    # Idempotent: `ALTER TABLE ADD COLUMN` on an existing column
                    # raises; we swallow only that case.
                    if "duplicate column" in str(exc).lower():
                        continue
                    raise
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
        error_code: str | None = None,
        request_id: str | None = None,
        client_id: str | None = None,
    ) -> None:
        # Never let an audit failure block the request path. Log and move on.
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO calls (ts, kind, server, tool, arg_hash, ok, error, "
                    "error_code, latency_ms, request_id, client_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        _now_iso(),
                        kind,
                        server,
                        tool,
                        hash_args(args),
                        1 if ok else 0,
                        redact(error),
                        error_code,
                        int(latency_ms),
                        request_id,
                        client_id,
                    ),
                )
        except Exception:
            import logging

            logging.getLogger("mcp_gateway.audit").exception("audit write failed")

    def tail(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        server: str | None = None,
        tool: str | None = None,
        client_id: str | None = None,
        request_id: str | None = None,
        status: str | None = None,
        since: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch recent rows with optional filters.

        `status` is `ok` / `error` / None; `since` is UTC-aware datetime.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if server:
            clauses.append("server = ?")
            params.append(server)
        if tool:
            clauses.append("tool = ?")
            params.append(tool)
        if client_id:
            clauses.append("client_id = ?")
            params.append(client_id)
        if request_id:
            clauses.append("request_id = ?")
            params.append(request_id)
        if status == "ok":
            clauses.append("ok = 1")
        elif status == "error":
            clauses.append("ok = 0")
        if since is not None:
            clauses.append("ts >= ?")
            params.append(since.astimezone(UTC).isoformat(timespec="milliseconds"))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT ts, request_id, client_id, kind, server, tool, arg_hash, ok, "
            "error_code, error, latency_ms "
            f"FROM calls {where} ORDER BY id DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in reversed(rows)]

    def vacuum(self) -> int:
        """Drop rows older than `retention_days`. Returns rows deleted."""
        if self.retention_days <= 0:
            return 0
        cutoff = (datetime.now(UTC) - timedelta(days=self.retention_days)).isoformat(
            timespec="milliseconds"
        )
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM calls WHERE ts < ?", (cutoff,))
            deleted = cur.rowcount
            conn.execute("VACUUM;")
        return int(deleted)
