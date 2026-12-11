"""Observability tests: JSON formatter + request-id propagation."""
from __future__ import annotations

import json
import logging

from mcp_gateway.observability import (
    JsonFormatter,
    new_request_id,
    request_id_var,
    set_client_id,
    set_request_id,
    setup_logging,
)


def _record(msg: str, **extras) -> logging.LogRecord:
    r = logging.LogRecord(
        name="t", level=logging.INFO, pathname="", lineno=0,
        msg=msg, args=(), exc_info=None,
    )
    for k, v in extras.items():
        setattr(r, k, v)
    return r


def test_json_formatter_redacts_message() -> None:
    f = JsonFormatter()
    out = f.format(_record("Authorization: Bearer supersecret1234567890abcdef"))
    obj = json.loads(out)
    assert "supersecret1234567890abcdef" not in obj["msg"]
    assert "REDACTED" in obj["msg"]


def test_json_formatter_includes_request_id_and_client_id() -> None:
    set_request_id("req-abc")
    set_client_id("alice")
    try:
        obj = json.loads(JsonFormatter().format(_record("hello")))
        assert obj["request_id"] == "req-abc"
        assert obj["client_id"] == "alice"
    finally:
        request_id_var.set(None)


def test_new_request_id_unique() -> None:
    ids = {new_request_id() for _ in range(100)}
    assert len(ids) == 100


def test_setup_logging_is_idempotent() -> None:
    setup_logging("INFO", json_output=False)
    setup_logging("INFO", json_output=True)
    root = logging.getLogger()
    # Only one handler installed.
    assert len(root.handlers) == 1
