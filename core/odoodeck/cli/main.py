"""`odoodeck` command line (spec: CLI). Exit codes: 0 ok, 1 failed, 2 bad usage, 3 confirmation needed."""

import json
import secrets
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from odoodeck import __version__, health

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Manage Odoo on Windows.")
console = Console()

STATUS_STYLE = {"ok": "green", "warning": "yellow", "error": "red"}


@app.command()
def version() -> None:
    """Print the OdooDeck version."""
    console.print(f"OdooDeck {__version__}")


@app.command("health")
def health_cmd(as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False) -> None:
    """Check PostgreSQL, git, wkhtmltopdf, uv, long paths and disk space."""
    results = health.run_all()
    if as_json:
        typer.echo(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        table = Table(show_header=True, header_style="bold")
        for col in ("Check", "Status", "Detail", "Fix"):
            table.add_column(col)
        for r in results:
            fix = (r.fix.command or r.fix.label) if r.fix else ""
            table.add_row(r.label, f"[{STATUS_STYLE[r.status]}]{r.status}[/]", r.detail, fix)
        console.print(table)
    if any(r.status == health.Status.ERROR for r in results):
        raise typer.Exit(1)


@app.command(hidden=True)
def openapi() -> None:
    """Print the API schema (used to generate the GUI's TypeScript client)."""
    from odoodeck.api import create_app
    from odoodeck.events import EventBus
    from odoodeck.jobs import JobManager

    bus = EventBus()
    typer.echo(json.dumps(create_app("", bus, JobManager(bus), set()).openapi(), indent=2))


@app.command()
def serve(
    port: Annotated[int, typer.Option(help="0 picks a free port")] = 0,
    token: Annotated[str | None, typer.Option(help="Session token; random when omitted")] = None,
    watch_stdin: Annotated[bool, typer.Option("--watch-stdin", help="Exit when stdin closes")] = False,
    dev_origin: Annotated[list[str] | None, typer.Option(help="Extra allowed origin (GUI dev server)")] = None,
) -> None:
    """Run the core API (started by the GUI)."""
    from odoodeck.serve import AlreadyRunning
    from odoodeck.serve import serve as run_server

    try:
        run_server(port, token or secrets.token_hex(32), watch_stdin, dev_origin or [])
    except AlreadyRunning as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1) from exc


if __name__ == "__main__":
    app()
