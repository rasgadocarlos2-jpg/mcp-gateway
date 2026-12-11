"""Auth and secret redaction for mcp-gateway.

Auth model (v0.2):

- **Stdio upstream is local by construction**: no network, no auth.
- **HTTP upstream** requires a bearer token when started on a public interface,
  or when an authorized clients list is configured. Tokens are compared with
  `hmac.compare_digest`. Clients identify themselves either by a token alias
  (map `token -> client_id` in `AuthConfig.clients`) or by the shared token
  (`client_id = "default"`).
- Per-tool / per-server authorization is enforced via `policies`.

Redaction (`redact`): strip tokens, API keys, passwords and common
`Authorization` headers from any string we write to stdout, stderr, logs or
the audit `error` column. Works on arbitrary text.
"""
from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass
from typing import Any

from .config import AuthConfig, GatewayConfig, PolicyRule

# --- redaction -----------------------------------------------------------

# Patterns that look like secrets. The order matters: more specific first.
_REDACT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization headers of any scheme (Bearer, Basic, Token, ApiKey, …).
    (
        re.compile(
            r"(?i)(authorization\s*[:=]\s*)(?:bearer|basic|token|apikey)\s+[^\s\"',}]+",
        ),
        r"\1***REDACTED***",
    ),
    # Common secret-looking key=value or "key": "value" shapes.
    (
        re.compile(
            r"(?i)((?:api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|passwd|pwd|token)"
            r"\s*[:=]\s*[\"']?)"
            r"[^\s\"',}]{3,}",
        ),
        r"\1***REDACTED***",
    ),
    # Standalone bearer strings on their own line.
    (
        re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}"),
        "Bearer ***REDACTED***",
    ),
    # Long hex tokens (16+ hex chars in a row).
    (
        re.compile(r"\b[a-f0-9]{32,}\b"),
        "***REDACTED***",
    ),
]


def redact(text: str | None) -> str | None:
    """Return `text` with likely secrets replaced by a placeholder.

    Idempotent, safe to call on already-redacted strings. Short-circuits on
    None / empty.
    """
    if not text:
        return text
    out = text
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively redact a JSON-like mapping. Returns a new dict."""
    sensitive_keys = {
        "token", "password", "passwd", "pwd", "secret", "api_key", "apikey",
        "access_token", "refresh_token", "authorization", "auth", "key",
    }
    out: dict[str, Any] = {}
    for k, v in data.items():
        if k.lower() in sensitive_keys and isinstance(v, str) and v:
            out[k] = "***REDACTED***"
        elif isinstance(v, dict):
            out[k] = redact_mapping(v)
        elif isinstance(v, list):
            out[k] = [redact_mapping(x) if isinstance(x, dict) else x for x in v]
        elif isinstance(v, str):
            out[k] = redact(v)
        else:
            out[k] = v
    return out


# --- auth ----------------------------------------------------------------


@dataclass(frozen=True)
class Principal:
    """The identified caller of a meta-tool. `anonymous=True` means no HTTP auth happened."""

    client_id: str
    anonymous: bool = False


ANONYMOUS = Principal(client_id="anonymous", anonymous=True)
LOCAL_STDIO = Principal(client_id="local-stdio", anonymous=False)


class AuthError(Exception):
    """Raised when a request cannot be authenticated. Maps to HTTP 401."""


class ForbiddenError(Exception):
    """Raised when a caller is authenticated but not allowed to perform the action.

    Maps to HTTP 403. Never carries the raw token in its message.
    """


def _resolve_token_table(auth: AuthConfig) -> dict[str, str]:
    """Build a `token -> client_id` map, resolving `env:` references."""
    table: dict[str, str] = {}
    # Primary token (from env var).
    env_name = auth.token_env or "MCP_GATEWAY_TOKEN"
    primary = os.environ.get(env_name, "").strip()
    if primary:
        table[primary] = "default"
    # Named clients.
    for client in auth.clients:
        tok = client.token
        if tok.startswith("env:"):
            tok = os.environ.get(tok[4:], "").strip()
        if tok:
            table[tok] = client.name
    return table


class Authenticator:
    """Verify bearer tokens with constant-time comparison."""

    def __init__(self, auth: AuthConfig, *, required: bool):
        self._table = _resolve_token_table(auth)
        self._required = required and bool(self._table)
        self._enabled = bool(self._table)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def required(self) -> bool:
        return self._required

    def verify_header(self, header_value: str | None) -> Principal:
        """Verify an `Authorization: Bearer <token>` header. Raises AuthError on failure."""
        if not self._required:
            return ANONYMOUS if not header_value else self._verify_bearer(header_value)
        if not header_value:
            raise AuthError("missing Authorization header")
        return self._verify_bearer(header_value)

    def _verify_bearer(self, header_value: str) -> Principal:
        parts = header_value.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise AuthError("Authorization scheme must be Bearer")
        token = parts[1].strip()
        for known, client_id in self._table.items():
            if hmac.compare_digest(token.encode("utf-8"), known.encode("utf-8")):
                return Principal(client_id=client_id)
        raise AuthError("invalid token")


class PolicyEngine:
    """Decide whether a principal may call a given server+tool."""

    def __init__(self, config: GatewayConfig):
        self._rules: list[PolicyRule] = list(config.auth.policies)

    def authorize(
        self,
        principal: Principal,
        *,
        action: str,
        server: str | None = None,
        tool: str | None = None,
    ) -> None:
        """Raise ForbiddenError if the action is not allowed."""
        if not self._rules:
            return
        for rule in self._rules:
            if not rule.matches(
                client_id=principal.client_id, action=action, server=server, tool=tool
            ):
                continue
            if rule.effect == "allow":
                return
            raise ForbiddenError(
                f"client '{principal.client_id}' is not allowed to {action} "
                f"{server or '*'}.{tool or '*'}"
            )
        # No rule matched: default deny when rules exist.
        raise ForbiddenError(
            f"client '{principal.client_id}' is not allowed to {action} "
            f"{server or '*'}.{tool or '*'}"
        )
