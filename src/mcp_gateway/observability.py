"""Structured logging + request-id context for mcp-gateway.

- `setup_logging(level, json_output)` installs a JSON or human handler on the
  root logger. Secrets are redacted before formatting.
- `request_id_var` is a contextvar propagated through async code. Every log
  record carries the current request id when one is bound.
- `new_request_id()` / `set_request_id()` for the gateway to bind one at the
  edge of each call.
"""
from __future__ import annotations

import json
import logging
import sys
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from .security import redact

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
client_id_var: ContextVar[str | None] = ContextVar("client_id", default=None)


def new_request_id() -> str:
    """Generate a fresh request id."""
    return uuid.uuid4().hex


def set_request_id(request_id: str) -> None:
    request_id_var.set(request_id)


def set_client_id(client_id: str) -> None:
    client_id_var.set(client_id)


class JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON, redacting values."""

    STANDARD = {
        "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
        "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
        "created", "msecs", "relativeCreated", "thread", "threadName",
        "processName", "process", "taskName", "message", "asctime",
    }

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        rid = request_id_var.get()
        if rid:
            payload["request_id"] = rid
        cid = client_id_var.get()
        if cid:
            payload["client_id"] = cid
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        for k, v in record.__dict__.items():
            if k in self.STANDARD or k.startswith("_"):
                continue
            payload[k] = redact(v) if isinstance(v, str) else v
        return json.dumps(payload, ensure_ascii=False, default=str)


class _RedactingTextFormatter(logging.Formatter):
    """Human text formatter that still redacts the message body."""

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003
        record.msg = redact(str(record.msg))
        rid = request_id_var.get()
        if rid:
            record.msg = f"[{rid[:8]}] {record.msg}"
        return super().format(record)


def setup_logging(level: str = "INFO", *, json_output: bool = False) -> None:
    """Install the JSON or human handler on the root logger. Idempotent."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(stream=sys.stderr)
    if json_output:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(_RedactingTextFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
