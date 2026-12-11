# Contributing to mcp-gateway

Thanks for considering a contribution.

## Setup

```bash
git clone https://github.com/rasgadocarlos2-jpg/mcp-gateway.git
cd mcp-gateway
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Before you open a PR

Run the three checks:

```bash
ruff check .
mypy src
pytest -q
```

They must all be green. If you add a feature, add a test.

## Commit style

Conventional commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`,
`chore:`, `style:`). Small, focused commits are better than one giant one.

## What to work on

Good first issues are labelled on GitHub. Things that are always welcome:

- new recipes in `examples/`
- adapters for popular MCP servers
- test coverage, especially around resilience and HTTP auth
- clearer error messages
- doc fixes

Things to discuss in an issue first (because they change the public
contract):

- new meta-tools or CLI subcommands
- changes to the config schema
- new transports

## Security

Do **not** open a public issue for a security bug. See
[`SECURITY.md`](SECURITY.md).

## License

By contributing you agree your contribution is licensed under the MIT
license, same as the rest of the project.
