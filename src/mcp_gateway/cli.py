"""Typer CLI for mcp-gateway.

Subcommands:
- `run CONFIG`      Start the gateway over stdio or streamable HTTP.
- `logs [--limit]`  Dump the tail of the audit log.
- `doctor CONFIG`   Validate a config file and probe every downstream server.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .audit import AuditLog
from .config import load_config
from .gateway import build_server
from .registry import Registry

app = typer.Typer(
    name="mcp-gateway",
    help="A single MCP endpoint that fans out to many downstream servers.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.callback()
def _root(
    version: bool = typer.Option(False, "--version", "-V", help="Show version and exit."),
) -> None:
    if version:
        console.print(f"mcp-gateway {__version__}")
        raise typer.Exit(0)


@app.command()
def run(
    config: Path = typer.Argument(..., exists=False, help="Path to the YAML config file."),
    transport: str = typer.Option(
        "stdio", "--transport", "-t", help="Upstream transport: stdio or http."
    ),
    host: str = typer.Option("127.0.0.1", help="HTTP host (streamable-http only)."),
    port: int = typer.Option(8808, help="HTTP port (streamable-http only)."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Start the gateway."""
    _setup_logging(verbose)
    if transport not in {"stdio", "http"}:
        console.print(f"[red]unknown transport: {transport}[/red]")
        raise typer.Exit(2)

    cfg = load_config(config)
    audit = AuditLog(cfg.audit_db)
    registry = Registry(cfg)

    async def _serve() -> None:
        await registry.connect_all()
        server = build_server(cfg, registry, audit)
        try:
            if transport == "stdio":
                await server.run_stdio_async()
            else:
                server.settings.host = host
                server.settings.port = port
                await server.run_streamable_http_async()
        finally:
            await registry.aclose()

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve())


@app.command()
def logs(
    db: Path = typer.Option(
        Path("mcp-gateway.db"), "--db", help="Audit DB path."
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max rows to show."),
) -> None:
    """Show the tail of the audit log."""
    if not db.exists():
        console.print(f"[yellow]no audit db at {db}[/yellow]")
        raise typer.Exit(1)
    audit = AuditLog(db)
    rows = audit.tail(limit=limit)
    if not rows:
        console.print("[dim]audit log is empty[/dim]")
        return

    table = Table(title=f"mcp-gateway audit — last {len(rows)}", show_lines=False)
    table.add_column("ts", style="cyan", no_wrap=True)
    table.add_column("kind", style="magenta")
    table.add_column("server")
    table.add_column("tool")
    table.add_column("ok", justify="center")
    table.add_column("ms", justify="right")
    table.add_column("error", style="red", overflow="fold")
    for r in rows:
        table.add_row(
            r["ts"],
            r["kind"],
            r["server"] or "-",
            r["tool"] or "-",
            "✓" if r["ok"] else "✗",
            str(r["latency_ms"]),
            r["error"] or "",
        )
    console.print(table)


@app.command()
def doctor(
    config: Path = typer.Argument(..., help="Path to the YAML config file."),
) -> None:
    """Validate a config and probe every downstream server."""
    try:
        cfg = load_config(config)
    except Exception as exc:
        console.print(f"[red]config invalid:[/red] {exc}")
        raise typer.Exit(2) from exc
    console.print(f"[green]config ok[/green] — {len(cfg.servers)} server(s)")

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
                status = "[green]ok[/green]" if connected else "[red]unreachable[/red]"
                if not connected:
                    failures += 1
                table.add_row(s.name, s.transport, str(count), status)
            console.print(table)
        finally:
            await registry.aclose()
        return failures

    failures = asyncio.run(_probe())
    if failures:
        raise typer.Exit(1)


def main() -> None:  # pragma: no cover - entry point shim
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
