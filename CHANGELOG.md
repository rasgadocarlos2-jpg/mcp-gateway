# Changelog

All notable changes to `mcp-gateway` are tracked here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
