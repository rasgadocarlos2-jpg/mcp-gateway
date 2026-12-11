"""Typer CLI for mcp-gateway.

Subcommands:
- `run CONFIG`      Start the gateway over stdio or streamable HTTP.
- `logs [filters]`  Query the audit log with server/tool/client/status/since filters.
- `doctor CONFIG`   Validate a config file and probe every downstream server.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import sys
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .audit import AuditLog
from .config import load_config
from .gateway import build_server
from .observability import client_id_var, request_id_var, setup_logging
from .registry import Registry
from .security import ANONYMOUS, Authenticator, AuthError, PolicyEngine

app = typer.Typer(
    name="mcp-gateway",
    help="A single MCP endpoint that fans out to many downstream servers.",
    no_args_is_help=True,
    add_completion=False,
    invoke_without_command=True,
)
console = Console()
log = logging.getLogger("mcp_gateway.cli")

# Per-request principal, set by the HTTP auth middleware and read by the
# gateway's principal_resolver.
_http_principal: ContextVar[object | None] = ContextVar("_http_principal", default=None)


@app.callback()
def _root(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", "-V", help="Show version and exit."),
) -> None:
    if version:
        typer.echo(f"mcp-gateway {__version__}")
        raise typer.Exit(0)
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


def _parse_since(value: str | None) -> datetime | None:
    if not value:
        return None
    s = value.strip().lower()
    if s.endswith("h") and s[:-1].isdigit():
        return datetime.now(UTC) - timedelta(hours=int(s[:-1]))
    if s.endswith("d") and s[:-1].isdigit():
        return datetime.now(UTC) - timedelta(days=int(s[:-1]))
    if s.endswith("m") and s[:-1].isdigit():
        return datetime.now(UTC) - timedelta(minutes=int(s[:-1]))
    # ISO-8601.
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


# ---------- run ----------


@app.command()
def run(
    config: Path = typer.Argument(..., help="Path to the YAML config file."),
    transport: str = typer.Option("stdio", "--transport", "-t", help="stdio or http."),
    host: str = typer.Option("127.0.0.1", help="HTTP bind host."),
    port: int = typer.Option(8808, help="HTTP bind port."),
    public: bool = typer.Option(
        False, "--public", help="Required to bind the HTTP transport on a non-loopback host."
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Start the gateway."""
    cfg = load_config(config)
    setup_logging(level=cfg.logging.level, json_output=cfg.logging.json_output)
    if verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    if transport not in {"stdio", "http"}:
        console.print(f"[red]unknown transport: {transport}[/red]")
        raise typer.Exit(2)

    if transport == "http" and host not in {"127.0.0.1", "::1", "localhost"} and not public:
        console.print(
            f"[red]refusing to bind HTTP transport on {host} without --public[/red]"
        )
        raise typer.Exit(2)

    audit = AuditLog(cfg.audit_db_path, retention_days=cfg.audit.retention_days)
    audit.vacuum()
    registry = Registry(cfg)
    if transport == "http" and cfg.auth.require_for_http:
        probe = Authenticator(cfg.auth, required=True)
        if not probe.enabled:
            console.print(
                "[red]HTTP transport requires a token, but MCP_GATEWAY_TOKEN is empty "
                "and no clients are configured. Set the env var or add clients in the "
                "config. Use `auth.require_for_http: false` to run without auth.[/red]"
            )
            raise typer.Exit(2)
    authenticator = Authenticator(
        cfg.auth, required=(transport == "http" and cfg.auth.require_for_http)
    )
    policy = PolicyEngine(cfg)

    def _principal() -> object:
        if transport == "stdio":
            from .security import LOCAL_STDIO
            return LOCAL_STDIO
        current = _http_principal.get()
        return current if current is not None else ANONYMOUS

    stop_event = asyncio.Event()

    def _handle_signal() -> None:
        log.info("shutdown signal received")
        stop_event.set()

    async def _serve() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, AttributeError):
                loop.add_signal_handler(sig, _handle_signal)

        await registry.connect_all()
        if registry.connect_errors:
            for name, msg in registry.connect_errors.items():
                log.warning("downstream %r unreachable: %s", name, msg)

        server = build_server(
            cfg,
            registry,
            audit,
            authenticator=authenticator,
            policy=policy,
            principal_resolver=_principal,
        )

        try:
            if transport == "stdio":
                await server.run_stdio_async()
            else:
                server.settings.host = host
                server.settings.port = port
                _install_http_auth(server, authenticator)
                await server.run_streamable_http_async()
        finally:
            await registry.aclose()

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve())


def _install_http_auth(server, authenticator: Authenticator) -> None:
    """Install a Starlette middleware that resolves the principal from the header.

    If the HTTP transport cannot be wrapped (older FastMCP, no `.custom_route`
    machinery), log a warning: the token check still happens inside the tool
    via `authenticator.verify_header(None)` → AuthError when required.
    """
    try:
        from starlette.middleware.base import BaseHTTPMiddleware
        from starlette.responses import JSONResponse
    except ImportError:  # pragma: no cover - transport optional
        log.warning("starlette not installed; HTTP auth header check disabled")
        return

    class _AuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            header = request.headers.get("authorization")
            try:
                principal = authenticator.verify_header(header)
            except AuthError as exc:
                return JSONResponse(
                    {"error": "unauthorized", "detail": str(exc)},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            token_ctx = _http_principal.set(principal)
            client_id_var.set(principal.client_id)
            try:
                return await call_next(request)
            finally:
                _http_principal.reset(token_ctx)

    # FastMCP exposes `streamable_http_app` lazily; the app has `.add_middleware`.
    try:
        app_obj = server.streamable_http_app()
        app_obj.add_middleware(_AuthMiddleware)
    except Exception:  # pragma: no cover - older FastMCP
        log.exception("could not install HTTP auth middleware")


# ---------- logs ----------


@app.command()
def logs(
    db: Path = typer.Option(Path("mcp-gateway.db"), "--db", help="Audit DB path."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max rows."),
    offset: int = typer.Option(0, "--offset", help="Rows to skip."),
    server: str | None = typer.Option(None, "--server", help="Filter by downstream."),
    tool: str | None = typer.Option(None, "--tool", help="Filter by tool name."),
    client: str | None = typer.Option(None, "--client", help="Filter by client id."),
    request_id: str | None = typer.Option(None, "--request-id", help="Fetch one request."),
    status: str | None = typer.Option(
        None, "--status", help="`ok` or `error` to filter."
    ),
    since: str | None = typer.Option(
        None, "--since", help="e.g. 10m, 2h, 7d, or an ISO-8601 timestamp."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON lines instead of a table."),
) -> None:
    """Show the tail of the audit log."""
    if not db.exists():
        console.print(f"[yellow]no audit db at {db}[/yellow]")
        raise typer.Exit(1)
    audit = AuditLog(db)
    rows = audit.tail(
        limit=limit,
        offset=offset,
        server=server,
        tool=tool,
        client_id=client,
        request_id=request_id,
        status=status,
        since=_parse_since(since),
    )
    if not rows:
        if as_json:
            return
        console.print("[dim]audit log is empty[/dim]")
        return
    if as_json:
        for r in rows:
            sys.stdout.write(json.dumps(r, ensure_ascii=False) + "\n")
        return

    table = Table(title=f"mcp-gateway audit — {len(rows)} row(s)", show_lines=False)
    table.add_column("ts", style="cyan", no_wrap=True)
    table.add_column("req", style="dim", no_wrap=True)
    table.add_column("client")
    table.add_column("kind", style="magenta")
    table.add_column("server")
    table.add_column("tool")
    table.add_column("ok", justify="center")
    table.add_column("ms", justify="right")
    table.add_column("err", style="red", overflow="fold")
    for r in rows:
        table.add_row(
            r["ts"],
            (r.get("request_id") or "")[:8],
            r.get("client_id") or "-",
            r["kind"],
            r["server"] or "-",
            r["tool"] or "-",
            "✓" if r["ok"] else "✗",
            str(r["latency_ms"]),
            r.get("error_code") or r.get("error") or "",
        )
    console.print(table)


# ---------- doctor ----------


@app.command()
def doctor(
    config: Path = typer.Argument(..., help="Path to the YAML config file."),
) -> None:
    """Validate a config, check auth setup, and probe every downstream server."""
    try:
        cfg = load_config(config)
    except Exception as exc:
        console.print(f"[red]config invalid:[/red] {exc}")
        raise typer.Exit(2) from exc
    console.print(f"[green]config ok[/green] — {len(cfg.servers)} server(s)")

    # Auth check.
    auth = Authenticator(cfg.auth, required=cfg.auth.require_for_http)
    if auth.enabled:
        console.print(f"[green]auth[/green] — {len(auth._table)} token(s) configured")
    else:
        if cfg.auth.require_for_http:
            console.print(
                "[yellow]auth required for HTTP but no tokens configured "
                "(env var empty, no clients listed)[/yellow]"
            )
        else:
            console.print("[dim]auth disabled[/dim]")

    enabled = cfg.enabled_servers()
    disabled = [s for s in cfg.servers if not s.enabled]
    if disabled:
        console.print(f"[dim]disabled: {', '.join(s.name for s in disabled)}[/dim]")

    async def _probe() -> int:
        registry = Registry(cfg)
        failures = 0
        try:
            await registry.connect_all()
            table = Table(title="downstream servers")
            table.add_column("name")
            table.add_column("transport")
            table.add_column("tools", justify="right")
            table.add_column("status")
            for s in enabled:
                connected = s.name in registry.servers
                count = sum(1 for t in registry.tools if t.server == s.name)
                if connected:
                    status = "[green]ok[/green]"
                else:
                    err = registry.connect_errors.get(s.name, "unreachable")
                    status = f"[red]{err}[/red]"
                    failures += 1
                table.add_row(s.name, s.transport, str(count), status)
            console.print(table)
        finally:
            await registry.aclose()
        return failures

    failures = asyncio.run(_probe())
    # Keep request-id contextvars clean between invocations.
    request_id_var.set(None)
    client_id_var.set(None)
    if failures:
        raise typer.Exit(1)


def main() -> None:  # pragma: no cover - entry point shim
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
