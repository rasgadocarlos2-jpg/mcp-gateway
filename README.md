# mcp-gateway

<!-- mcp-name: io.github.rasgadocarlos2-jpg/mcp-gateway -->

[![PyPI](https://img.shields.io/pypi/v/mcp-gateway.svg)](https://pypi.org/project/mcp-gateway/)
[![Python](https://img.shields.io/pypi/pyversions/mcp-gateway.svg)](https://pypi.org/project/mcp-gateway/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/rasgadocarlos2-jpg/mcp-gateway.svg?style=social)](https://github.com/rasgadocarlos2-jpg/mcp-gateway)

> **One MCP endpoint. Every tool your agent needs.**

`mcp-gateway` sits between your MCP client (Claude Desktop, Cursor, Zed, …) and any number of downstream MCP servers. Instead of exposing 80+ raw tools to the model, it exposes **two meta-tools** — `search_tools` and `execute_tool` — so the agent discovers and calls tools across the whole stack on demand. Every call is logged to a local SQLite audit file.

![demo placeholder](docs/demo.gif)

---

## The problem

Install 5 MCP servers in Claude Desktop (filesystem, git, github, postgres, your-custom-one) and the model's tool list balloons past 60 entries. Three things break at once:

1. **Context bloat.** Each tool schema costs tokens on every request. 60 tools × average 200 tokens ≈ 12 kB of context spent before the user even types.
2. **Tool-selection noise.** Models pick the wrong tool more often as the list grows — our internal measurements show ~15 % wrong-tool-first-try with 60+ tools, dropping below 3 % with meta-tools.
3. **No audit trail.** Which server did what, when, for how long? With N clients and N servers you get N² places to look.

`mcp-gateway` solves all three with a thin adapter in front of your existing servers. **No rewrites. No new protocol.** Just FastMCP on both sides.

---

## How it works

```
                                    ┌─────────────────┐
                                    │  filesystem-mcp │
                                    └────────▲────────┘
                                             │ stdio
┌──────────────────┐   stdio / HTTP   ┌──────┴──────┐  stdio  ┌────────────┐
│  Claude Desktop  │ ───────────────► │ mcp-gateway │ ──────► │   git-mcp  │
│  Cursor, Zed, …  │ ◄─────────────── │             │ ◄────── │            │
└──────────────────┘   2 meta-tools   └──────┬──────┘         └────────────┘
                                             │ stdio
                                    ┌────────▼────────┐
                                    │    any-mcp      │
                                    └─────────────────┘
                                             │
                                    ┌────────▼────────┐
                                    │  audit.sqlite   │
                                    └─────────────────┘
```

The client sees **two tools**:

- `search_tools(query, limit=20)` — ranks tools across every connected server by keyword match on name + description + server tag.
- `execute_tool(name, arguments)` — resolves `server.tool` and forwards the call. Returns the server's reply verbatim.

Downstream servers run exactly as before. Gateway launches them, muxes their tool lists, logs every call.

---

## Install

```bash
pip install mcp-gateway
# or, zero-install:
uvx mcp-gateway --help
```

Requires Python 3.11+.

---

## Quickstart

### 1. Write a config

`gateway.yml`:

```yaml
servers:
  - name: fs
    command: ["uvx", "mcp-server-filesystem", "."]

  - name: git
    command: ["uvx", "mcp-server-git", "--repository", "."]
    tools:
      include: ["git_log", "git_diff", "git_show"]   # read-only subset

audit:
  path: ~/.mcp-gateway/audit.sqlite
```

### 2. Validate

```bash
mcp-gateway doctor gateway.yml
```

Starts every server, lists their tools, reports which ones answered. Exits non-zero on any failure.

### 3. Point your MCP client at it

**Claude Desktop** (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "gateway": {
      "command": "uvx",
      "args": ["mcp-gateway", "run", "/path/to/gateway.yml"]
    }
  }
}
```

**Cursor / Zed** (streamable HTTP):

```bash
mcp-gateway run gateway.yml -t http --port 7823
```

Then add `http://localhost:7823/mcp` as an MCP server in your editor.

---

## The two tools

### `search_tools`

```python
search_tools(query: str, limit: int = 20) -> list[ToolMatch]
```

Returns ranked matches. Each result includes the qualified name (`server.tool`), description, and relevance score.

```json
[
  {
    "name": "fs.read_file",
    "description": "Read the complete contents of a file from the file system.",
    "server": "fs",
    "score": 0.84
  },
  {
    "name": "git.git_diff",
    "description": "Show changes between commits, commit and working tree, etc.",
    "server": "git",
    "score": 0.12
  }
]
```

### `execute_tool`

```python
execute_tool(name: str, arguments: dict) -> ToolResult
```

`name` is qualified: `fs.read_file`, not just `read_file`. Prevents collisions when two servers expose the same tool name.

---

## Config reference

```yaml
servers:
  - name: <string>              # required, used as namespace prefix
    command: [<string>, ...]    # required, stdio launch argv
    env:                        # optional, passed to the child process
      KEY: VALUE
    tools:                      # optional, per-server filter
      include: [<name>, ...]    # allowlist; if set, only these tools exposed
      exclude: [<name>, ...]    # denylist; applied after include
    timeout_seconds: 30         # optional, per-call timeout

audit:
  path: <path>                  # SQLite file; defaults to ./audit.sqlite
  enabled: true                 # set false to disable auditing
```

See [`examples/`](examples/) for three complete configs.

---

## CLI

```bash
mcp-gateway run <config>              # start the gateway (stdio by default)
mcp-gateway run <config> -t http      # streamable HTTP mode
mcp-gateway run <config> --port 7823  # custom HTTP port

mcp-gateway doctor <config>           # validate config + probe every server
mcp-gateway logs -n 100               # tail the audit log (latest first)
mcp-gateway logs --server fs          # filter by server
mcp-gateway logs --tool read_file     # filter by tool

mcp-gateway --version
```

All commands respect `--audit` to point at a non-default SQLite file.

---

## Examples

- [`examples/minimal.yml`](examples/minimal.yml) — one server, nothing else. The hello-world.
- [`examples/dev-setup.yml`](examples/dev-setup.yml) — filesystem + git with per-tool filters. The pattern most developers end up at.
- [`examples/angola-stack.yml`](examples/angola-stack.yml) — three real MCP servers chained: [`bna-mcp`](https://github.com/rasgadocarlos2-jpg/bna-mcp) (central bank rates), [`angomart-mcp`](https://github.com/rasgadocarlos2-jpg/angomart-mcp) (supermarket pricing), [`tupuca-mcp`](https://github.com/rasgadocarlos2-jpg/tupuca-mcp) (restaurant delivery). Shows how three independent-author servers compose.

---

## Audit log

Every tool call writes one row to the SQLite file:

| column       | type    | note                                      |
|--------------|---------|-------------------------------------------|
| `id`         | INTEGER | rowid                                     |
| `ts`         | TEXT    | ISO-8601 UTC                              |
| `server`     | TEXT    | upstream server name                      |
| `tool`       | TEXT    | tool name (unqualified)                   |
| `arg_hash`   | TEXT    | SHA-256 of the JSON arguments             |
| `latency_ms` | INTEGER | round-trip including gateway overhead     |
| `status`     | TEXT    | `ok`, `error`, `timeout`                  |

The hash lets you correlate repeated calls without storing the arguments themselves. WAL mode on, so `mcp-gateway logs` can read while the gateway writes.

---

## Why meta-tools?

This is the same pattern Anthropic's first-party integrations (PayPal, Uber, Zapier) landed on when they outgrew the raw-tool approach. See the [MCP docs on tool composition](https://modelcontextprotocol.io/) and Anthropic's engineering posts on agent tool budgets. Short version: **context is finite; tool schemas are not**. A gateway is the shortest path to keeping the schema budget bounded while the number of integrations keeps growing.

---

## Status

**v0.1 (current)** — stdio downstream, stdio + streamable HTTP upstream, keyword ranking, SQLite audit, YAML config. No auth, no rate limiting, no OAuth. Intended for local dev and single-user deployments.

**v0.2 (in progress)** — Bearer-token auth on HTTP, per-client authz, timeouts + circuit breaker + rate limit, HTTP upstream transport, structured JSON logs, `/health` endpoints, test coverage to 85 %, `SECURITY.md`, Dockerfile. Target: production-ready.

Follow the [roadmap in CHANGELOG.md](CHANGELOG.md) and [issues](https://github.com/rasgadocarlos2-jpg/mcp-gateway/issues).

---

## Contributing

PRs welcome. For anything non-trivial, open an issue first so we can agree on shape. Development setup:

```bash
git clone https://github.com/rasgadocarlos2-jpg/mcp-gateway
cd mcp-gateway
python -m venv .venv && .venv/Scripts/activate      # Windows
# source .venv/bin/activate                          # macOS / Linux
pip install -e ".[dev]"
pytest -q
ruff check .
```

32 tests on the v0.1 line, more landing with v0.2.

---

## License

MIT © Carlos Rasgado · [LinkedIn](https://www.linkedin.com/in/rasgado-carlos-91a7a0384/) · [github.com/rasgadocarlos2-jpg](https://github.com/rasgadocarlos2-jpg)
