# Security model and reporting

## Reporting a vulnerability

Please report security issues privately. Open a GitHub Security Advisory on
the repository or email the maintainer rather than filing a public issue.
We aim to acknowledge reports within a week.

## Threat model

`mcp-gateway` sits between an MCP client (your agent) and one or more
downstream MCP servers. v0.2 is designed for **single-tenant** and **small
team** deployments. It is not yet hardened for multi-tenant or
internet-facing production without additional controls in front of it (TLS
termination, WAF, a real identity provider).

### What's in scope
- The stdio upstream is local by construction — no network, no auth.
- The streamable HTTP upstream requires a bearer token when
  `auth.require_for_http: true` (default). Tokens are compared with
  `hmac.compare_digest`.
- The gateway refuses to bind the HTTP transport to a non-loopback address
  unless the operator passes `--public` and configures a token.
- Per-tool, per-server, per-client allow/deny policies via YAML config.
- Secrets (tokens, API keys, passwords, `Authorization` headers, long hex
  tokens) are redacted from logs and from the audit log's `error` column.
- Downstream exceptions are never surfaced raw to the caller — the gateway
  substitutes a generic `"downstream error"` message after logging the
  redacted detail.
- Per-server timeouts, concurrency semaphores, rate limiting and a circuit
  breaker protect the gateway from runaway downstreams.

### What's out of scope for v0.2
- TLS termination (use nginx, Caddy, or a reverse proxy).
- mTLS, OAuth, OIDC, SAML.
- Response-body redaction (tool results are returned verbatim — if a
  downstream returns a secret in its result, the caller sees it).
- Audit integrity (the SQLite file is not signed or append-only).
- Full request-body size limits (`max_response_bytes` guards responses,
  but inbound request payloads rely on FastMCP/uvicorn defaults).

## Operational guidance

1. **Always run the HTTP transport behind TLS.** Bearer tokens over plain
   HTTP leak on the wire.
2. **Pick a token with ≥ 32 bytes of entropy.** `openssl rand -hex 32`.
3. **Never commit tokens** — use `env:ENV_VAR_NAME` references in the YAML
   and set the real value in your deployment's secret store.
4. **Enable retention.** The audit DB grows unbounded otherwise; set
   `audit.retention_days` to the value your compliance context asks for.
5. **Prefer explicit allow policies.** As soon as the `auth.policies` list
   is non-empty the engine switches to default-deny, which is what you
   want in production.
6. **Review your downstream servers first.** The gateway's trust boundary
   stops at its own HTTP surface — a hostile downstream can still return
   data that will reach your agent's context. Only chain MCP servers you
   trust or sandbox.
7. **Keep the gateway process locked down.** Run it as a non-root user
   (the bundled Dockerfile does), with read-only mounts for configs where
   possible.

## Known limitations

- The `--public` guard checks the bind address but does not inspect the
  resulting listening socket; operators binding on `0.0.0.0` behind a
  firewall still need a real firewall in front.
- The circuit breaker trips on **any** downstream exception, including
  input-validation errors. If your downstream returns `ValueError` for bad
  arguments, bursts of those bad calls can trip the breaker.
- The audit log's `error` column is redacted, but the `arg_hash` is a
  one-way SHA-256 — the raw args never leave the request path.
