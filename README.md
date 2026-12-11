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

- `search_tools(query, limit=20, server=None, offset=0)` — ranks tools across every connected server by unicode-normalized keyword match on name + description + server tag, with per-server filtering and offset pagination.
- `execute_tool(name, arguments)` — resolves `server.tool`, enforces the policy engine, forwards the call under per-server timeout / concurrency / rate-limit / circuit-breaker guards.

Downstream servers run exactly as before. Gateway launches them, muxes their tool lists, logs every call with a UUID request id and the authenticated client id.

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

**Cursor / Zed** (streamable HTTP, authenticated):

```bash
export MCP_GATEWAY_TOKEN="$(openssl rand -hex 32)"
mcp-gateway run gateway.yml -t http --port 7823
```

Then add `http://localhost:7823/mcp` as an MCP server in your editor, with
`Authorization: Bearer <token>` in its headers. Binding on a non-loopback
host also requires `--public`. Always put TLS in front — see
[`SECURITY.md`](SECURITY.md).

---

## The two tools

### `search_tools`

```python
search_tools(query: str, limit: int = 20, server: str | None = None, offset: int = 0) -> list[ToolMatch]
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
    resilience:                 # optional, defaults are conservative
      timeout_s: 30             # per-call timeout
      max_concurrency: 8        # in-flight calls per server
      rate_limit_per_s: 20      # token-bucket refill rate
      rate_burst: 40            # bucket size
      circuit_failure_threshold: 5
      circuit_reset_s: 30

auth:
  token_env: MCP_GATEWAY_TOKEN  # env var holding the shared token
  require_for_http: true        # refuse HTTP requests without a bearer token
  clients:                      # optional named identities
    - name: alice
      token: env:ALICE_TOKEN    # or a literal, but prefer env:
  policies:                     # glob-style allow/deny; any rule → default-deny
    - effect: allow
      client: alice
      action: "*"               # search | execute | *
      server: fs
      tool: "read_*"
    - effect: deny
      tool: "git_reset"

audit:
  path: <path>                  # SQLite file; defaults to ./mcp-gateway.db
  retention_days: 30            # vacuum older rows on startup (0 = never)

logging:
  level: INFO
  json: false                   # set true for structured JSON on stderr
```

See [`examples/`](examples/) for three complete configs.

---

## CLI

```bash
mcp-gateway run <config>              # start over stdio
mcp-gateway run <config> -t http      # streamable HTTP (127.0.0.1:8808)
mcp-gateway run <config> -t http --public --host 0.0.0.0

mcp-gateway doctor <config>           # validate config + auth + probe every server
mcp-gateway logs -n 100               # tail the audit log
mcp-gateway logs --server fs          # filter by server
mcp-gateway logs --tool read_file     # filter by tool
mcp-gateway logs --client alice       # filter by authenticated client
mcp-gateway logs --status error --since 2h
mcp-gateway logs --request-id abc123de --json

mcp-gateway --version
```

---

## Examples

- [`examples/minimal.yml`](examples/minimal.yml) — one server, nothing else. The hello-world.
- [`examples/dev-setup.yml`](examples/dev-setup.yml) — filesystem + git with per-tool filters. The pattern most developers end up at.
- [`examples/angola-stack.yml`](examples/angola-stack.yml) — three real MCP servers chained: [`bna-mcp`](https://github.com/rasgadocarlos2-jpg/bna-mcp) (central bank rates), [`angomart-mcp`](https://github.com/rasgadocarlos2-jpg/angomart-mcp) (supermarket pricing), [`tupuca-mcp`](https://github.com/rasgadocarlos2-jpg/tupuca-mcp) (restaurant delivery). Shows how three independent-author servers compose.

---

## Audit log

Every tool call writes one row to the SQLite file:

| column        | type    | note                                      |
|---------------|---------|-------------------------------------------|
| `id`          | INTEGER | rowid                                     |
| `ts`          | TEXT    | ISO-8601 UTC, millisecond precision       |
| `request_id`  | TEXT    | UUID, propagated through logs             |
| `client_id`   | TEXT    | from the bearer token, or `local-stdio`   |
| `kind`        | TEXT    | `search_tools` or `execute_tool`          |
| `server`      | TEXT    | upstream server name                      |
| `tool`        | TEXT    | tool name (unqualified)                   |
| `arg_hash`    | TEXT    | SHA-256 of the JSON arguments (never the args) |
| `ok`          | INT     | 1 / 0                                     |
| `error_code`  | TEXT    | `timeout`, `rate_limited`, `circuit_open`, `auth`, `forbidden`, `not_found`, `downstream_error` |
| `error`       | TEXT    | redacted error message                    |
| `latency_ms`  | INTEGER | round-trip including gateway overhead     |

The hash lets you correlate repeated calls without storing the arguments themselves. Error strings are scrubbed of tokens, keys and `Authorization:` headers before they hit disk. WAL mode on, so `mcp-gateway logs` can read while the gateway writes.

---

## Why meta-tools?

This is the same pattern Anthropic's first-party integrations (PayPal, Uber, Zapier) landed on when they outgrew the raw-tool approach. See the [MCP docs on tool composition](https://modelcontextprotocol.io/) and Anthropic's engineering posts on agent tool budgets. Short version: **context is finite; tool schemas are not**. A gateway is the shortest path to keeping the schema budget bounded while the number of integrations keeps growing.

---

## Status

**v0.2 (current)** — bearer-token auth on HTTP, glob-style allow/deny policies per client × action × server × tool, per-server timeout / concurrency / rate-limit / circuit-breaker, audit v2 with `request_id`/`client_id`/`error_code`/retention, unicode-normalized search with server filter and offset pagination, structured JSON logs with secret redaction, hardened Dockerfile.

**v0.3 (planned)** — HTTP downstream transport, `/health` + Prometheus endpoints, response-size enforcement past the current ceiling.

**v0.4 (planned)** — opt-in semantic search over tool descriptions (embeddings), web dashboard.

Follow the [roadmap in CHANGELOG.md](CHANGELOG.md), security notes in [SECURITY.md](SECURITY.md), and [issues](https://github.com/rasgadocarlos2-jpg/mcp-gateway/issues).

---

## Contributing

PRs welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md). Development setup:

```bash
git clone https://github.com/rasgadocarlos2-jpg/mcp-gateway
cd mcp-gateway
python -m venv .venv && .venv/Scripts/activate      # Windows
# source .venv/bin/activate                          # macOS / Linux
pip install -e ".[dev]"
pytest -q
ruff check .
mypy src
```

90+ tests covering config parsing, auth, redaction, resilience, audit v2, search ranking, CLI, and gateway control flow.

---

## License

MIT © Carlos Rasgado · [LinkedIn](https://www.linkedin.com/in/rasgado-carlos-91a7a0384/) · [github.com/rasgadocarlos2-jpg](https://github.com/rasgadocarlos2-jpg)
