"""Tests for auth and secret redaction."""
from __future__ import annotations

import pytest

from mcp_gateway.config import AuthConfig, ClientConfig, GatewayConfig, PolicyRule
from mcp_gateway.security import (
    ANONYMOUS,
    AuthError,
    Authenticator,
    ForbiddenError,
    PolicyEngine,
    redact,
    redact_mapping,
)


# ----- redact ------------------------------------------------------------


def test_redact_bearer_header() -> None:
    out = redact("GET /x\nAuthorization: Bearer abcd1234secret\n")
    assert out is not None
    assert "abcd1234secret" not in out
    assert "REDACTED" in out


def test_redact_api_key_assignment() -> None:
    out = redact('api_key="sk-live-abc123def456xyz"')
    assert out is not None
    assert "sk-live-abc123def456xyz" not in out


def test_redact_password_kv() -> None:
    out = redact("password=HunterTwo-9000")
    assert out is not None
    assert "HunterTwo-9000" not in out


def test_redact_hex_token() -> None:
    out = redact("token=deadbeef" + "ab" * 15)
    assert out is not None
    assert "deadbeef" not in out or "REDACTED" in out


def test_redact_short_value_untouched() -> None:
    # Common words that look like key=value but aren't secrets should survive.
    out = redact("key=1")
    assert out == "key=1"


def test_redact_none_and_empty() -> None:
    assert redact(None) is None
    assert redact("") == ""


def test_redact_idempotent() -> None:
    once = redact("Authorization: Bearer supersecrettoken123456")
    twice = redact(once)
    assert once == twice


def test_redact_mapping_recursive() -> None:
    data = {
        "ok": True,
        "user": "alice",
        "api_key": "sk-abc1234567890",
        "nested": {"password": "hunter2"},
        "list": [{"token": "x"}, {"safe": "value"}],
    }
    out = redact_mapping(data)
    assert out["user"] == "alice"
    assert out["api_key"] == "***REDACTED***"
    assert out["nested"]["password"] == "***REDACTED***"
    assert out["list"][0]["token"] == "***REDACTED***"
    assert out["list"][1]["safe"] == "value"


# ----- authenticator -----------------------------------------------------


def test_authenticator_disabled_when_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_GATEWAY_TOKEN", raising=False)
    auth = Authenticator(AuthConfig(), required=True)
    assert auth.enabled is False
    assert auth.required is False
    assert auth.verify_header(None) is ANONYMOUS


def test_authenticator_rejects_missing_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_GATEWAY_TOKEN", "sekret")
    auth = Authenticator(AuthConfig(), required=True)
    assert auth.required is True
    with pytest.raises(AuthError, match="missing"):
        auth.verify_header(None)


def test_authenticator_rejects_bad_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_GATEWAY_TOKEN", "sekret")
    auth = Authenticator(AuthConfig(), required=True)
    with pytest.raises(AuthError, match="Bearer"):
        auth.verify_header("Basic abc")


def test_authenticator_rejects_bad_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_GATEWAY_TOKEN", "sekret")
    auth = Authenticator(AuthConfig(), required=True)
    with pytest.raises(AuthError, match="invalid"):
        auth.verify_header("Bearer not-the-token")


def test_authenticator_accepts_good_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_GATEWAY_TOKEN", "sekret-abcd-1234")
    auth = Authenticator(AuthConfig(), required=True)
    p = auth.verify_header("Bearer sekret-abcd-1234")
    assert p.client_id == "default"
    assert p.anonymous is False


def test_authenticator_named_client_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_GATEWAY_TOKEN", raising=False)
    monkeypatch.setenv("ALICE_TOKEN", "alice-secret-xyz")
    auth = Authenticator(
        AuthConfig(clients=[ClientConfig(name="alice", token="env:ALICE_TOKEN")]),
        required=True,
    )
    p = auth.verify_header("Bearer alice-secret-xyz")
    assert p.client_id == "alice"


def test_authenticator_optional_mode_lets_header_identify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MCP_GATEWAY_TOKEN", "sekret")
    auth = Authenticator(AuthConfig(require_for_http=False), required=False)
    assert auth.required is False
    # With a valid token the client is identified.
    p = auth.verify_header("Bearer sekret")
    assert p.client_id == "default"
    # Without it, anonymous.
    assert auth.verify_header(None) is ANONYMOUS


# ----- policy engine -----------------------------------------------------


def test_policy_engine_no_rules_allows_everything() -> None:
    p = PolicyEngine(GatewayConfig())
    p.authorize(ANONYMOUS, action="execute", server="fs", tool="read_file")


def test_policy_engine_default_deny_when_rules_present() -> None:
    cfg = GatewayConfig(
        auth=AuthConfig(
            policies=[PolicyRule(effect="allow", client="alice", action="*", server="fs", tool="*")],
        ),
    )
    p = PolicyEngine(cfg)
    # alice can use fs.
    from mcp_gateway.security import Principal
    p.authorize(Principal(client_id="alice"), action="execute", server="fs", tool="read")
    # bob cannot (no matching allow).
    with pytest.raises(ForbiddenError):
        p.authorize(Principal(client_id="bob"), action="execute", server="fs", tool="read")
    # alice cannot use git (no matching allow).
    with pytest.raises(ForbiddenError):
        p.authorize(Principal(client_id="alice"), action="execute", server="git", tool="commit")


def test_policy_engine_explicit_deny_wins() -> None:
    cfg = GatewayConfig(
        auth=AuthConfig(
            policies=[
                PolicyRule(effect="deny", client="*", action="execute", server="fs", tool="rm_rf"),
                PolicyRule(effect="allow", client="*", action="*"),
            ],
        ),
    )
    p = PolicyEngine(cfg)
    from mcp_gateway.security import Principal
    p.authorize(Principal(client_id="x"), action="execute", server="fs", tool="read")
    with pytest.raises(ForbiddenError):
        p.authorize(Principal(client_id="x"), action="execute", server="fs", tool="rm_rf")


def test_policy_engine_glob_match() -> None:
    cfg = GatewayConfig(
        auth=AuthConfig(
            policies=[PolicyRule(effect="allow", server="fs", tool="read_*")],
        ),
    )
    p = PolicyEngine(cfg)
    from mcp_gateway.security import Principal
    p.authorize(Principal(client_id="x"), action="execute", server="fs", tool="read_file")
    with pytest.raises(ForbiddenError):
        p.authorize(Principal(client_id="x"), action="execute", server="fs", tool="write_file")
