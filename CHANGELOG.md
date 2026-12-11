# Changelog

All notable changes to `mcp-gateway` are tracked here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-11

### Added
- **Auth.** Bearer-token authentication for the HTTP transport
  (`MCP_GATEWAY_TOKEN` env var, constant-time comparison via `hmac.compare_digest`).
  Policies per client / server / tool in the config.
- **Secret redaction.** Logs, exceptions and audit `error` fields are scrubbed
  of tokens, keys, passwords and common auth headers before being written.
- **Streamable HTTP upstream** is wired end-to-end: bind host/port, auth-aware
  startup, graceful shutdown.
- **Resilience.** Per-server concurrency semaphores, per-tool timeouts,
  token-bucket rate limiting, and circuit breaker (half-open probes). All
  configurable per server.
- **Audit v2.** Each call now records `request_id`, `client_id`, UTC timestamp,
  normalized `error_code`, and SHA-256 arg hash. Retention + rotation.
- **Observability.** Opt-in JSON structured logs with request-id context.
- **Search v2.** Unicode-normalized matching, per-server filter, deterministic
  tie-breakers, pagination via `offset`.
- **CLI.** `logs` gains `--server/--tool/--client/--status/--since/--json/--request-id`
  filters. `doctor` checks auth config + streamable HTTP binding. Graceful
  shutdown on SIGINT/SIGTERM.
- **Docs.** `SECURITY.md`, `CONTRIBUTING.md`, hardened `Dockerfile`, `docker-compose.yml`.

### Changed
- Public contracts preserved: `search_tools(query, limit, server=None, offset=0)`
  and `execute_tool(name, args)` are backwards compatible — new kwargs default
  to the old behaviour.
- Audit DB schema: additive migration. Old v1 rows stay readable.

### Security
- Public exposure of the HTTP transport requires `--public` + a token.
- Logs never carry raw args, raw tokens, or raw `Authorization` headers.

## [0.1.0] - 2026-12-11

### Added
- Initial public release.
- YAML-based config with downstream MCP server entries (stdio transport).
- Per-server `tools.include` / `tools.exclude` filters.
- Meta-tools exposed to the upstream client: `search_tools` and `execute_tool`.
- Upstream transports: stdio and streamable HTTP.
- SQLite audit log (WAL mode) for every meta-tool call, with latency and arg hash.
- CLI: `mcp-gateway run`, `mcp-gateway logs`, `mcp-gateway doctor`.
- Three example configs: Angolan MCP stack, dev setup, minimal single-server.
