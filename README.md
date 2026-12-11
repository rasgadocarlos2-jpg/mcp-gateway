# mcp-gateway

<!-- mcp-name: io.github.rasgadocarlos2-jpg/mcp-gateway -->

[![PyPI](https://img.shields.io/pypi/v/mcp-gateway.svg)](https://pypi.org/project/mcp-gateway/)
[![Python](https://img.shields.io/pypi/pyversions/mcp-gateway.svg)](https://pypi.org/project/mcp-gateway/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/rasgadocarlos2-jpg/mcp-gateway.svg?style=social)](https://github.com/rasgadocarlos2-jpg/mcp-gateway)

**One MCP endpoint. Every tool your agent needs.** `mcp-gateway` sits between your MCP client (Claude Desktop, Cursor, Zed…) and any number of downstream MCP servers. It exposes two meta-tools — `search_tools` and `execute_tool` — so your agent discovers and calls tools across the whole stack without blowing out its context window on tool schemas. Every call is logged to a local SQLite audit file.

![demo placeholder](docs/demo.gif)

## Install

```bash
pip install mcp-gateway
# or, zero-install:
uvx mcp-gateway --help
```

## Quickstart

Create `gateway.yml`:

```yaml
servers:
  - name: fs
    command: ["uvx", "mcp-server-filesystem", "."]
  - name: git
    command: ["uvx", "mcp-server-git", "--repository", "."]
```

Run it:

```bash
mcp-gateway run gateway.yml
```

Then point your MCP client at `mcp-gateway` instead of listing every server one by one.

## Features

- **Fan-out.** Any number of downstream MCP servers, one endpoint upstream.
- **Tool discovery.** `search_tools("read file")` ranks tools across every connected server.
- **Per-tool allow/deny.** `tools.include` / `tools.exclude` per server.
- **Audit log.** Every call recorded to a SQLite WAL file — timestamp, server, tool, arg hash, latency.
- **Two upstream transports.** stdio (Claude Desktop) and streamable HTTP (Cursor, Zed).
- **No central service.** Runs on your machine, reads a plain YAML.

## CLI

```bash
mcp-gateway run config.yml           # start over stdio
mcp-gateway run config.yml -t http   # start over streamable HTTP
mcp-gateway logs -n 100              # tail the audit log
mcp-gateway doctor config.yml        # validate config + probe every server
```

## Examples

- [`examples/minimal.yml`](examples/minimal.yml) — one server, nothing else.
- [`examples/dev-setup.yml`](examples/dev-setup.yml) — filesystem + git with per-tool filters.
- [`examples/angola-stack.yml`](examples/angola-stack.yml) — three real MCP servers chained together.

## Status

v0.1 — stdio downstream only, keyword search over tool names/descriptions, no OAuth, no rate limiting. See [CHANGELOG.md](CHANGELOG.md) and [issues](https://github.com/rasgadocarlos2-jpg/mcp-gateway/issues) for the roadmap.

## License

MIT © Carlos Rasgado
