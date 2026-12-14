"""CLI parity (T-23): every action the API offers the GUI has a CLI command, or is listed as plumbing with a reason.

A new route fails this test until it is mapped here, so the CLI cannot fall behind the GUI unnoticed.
"""

from typing import Any

import pytest
import typer

from odoodeck.api import create_app
from odoodeck.cli.main import app as cli
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager

# "METHOD /path" -> the CLI command (and option) that does the same thing.
PARITY: dict[str, tuple[str, ...]] = {
    "GET /health": ("health",),
    "POST /health/fix": ("health", "--fix"),
    "GET /settings": ("settings", "show", "--json"),
    "PATCH /settings": ("settings", "set", "--http-pool"),
    "POST /settings/test-pg": ("settings", "test-pg"),
    "POST /diagnostics": ("diagnostics", "--out"),
    "GET /settings/credentials": ("credentials",),
    "PUT /settings/credentials": ("credentials",),
    "POST /workspace/scan": ("scan",),
    "GET /workspace/scan/{job_id}/plan": ("scan",),
    "POST /workspace/apply": ("scan", "--apply"),
    "GET /projects": ("project", "list"),
    "POST /projects": ("project", "new"),
    "GET /projects/{project_id}": ("conf",),
    "GET /projects/{project_id}/config": ("config", "show", "--json"),
    "PATCH /projects/{project_id}": ("config", "set", "--dry-run"),
    "POST /projects/{project_id}/start": ("start",),
    "POST /projects/{project_id}/restart": ("restart",),
    "POST /projects/{project_id}/stop": ("stop",),
    "GET /projects/{project_id}/instance": ("project", "list"),
    "GET /projects/{project_id}/logs": ("logs",),
    "POST /projects/{project_id}/gitignore": ("start",),  # asked as a prompt before the start
    "POST /projects/{project_id}/env/sync": ("env", "sync"),
    "GET /databases": ("db", "list"),
    "POST /databases": ("db", "create"),
    "DELETE /databases/{name}": ("db", "drop"),
    "GET /databases/{name}/snapshots": ("db", "snapshots"),
    "POST /databases/{name}/snapshots": ("db", "snapshot"),
    "POST /databases/{name}/snapshots/{snapshot_id}/rollback": ("db", "rollback"),
    "DELETE /databases/{name}/snapshots/{snapshot_id}": ("db", "snapshot-drop"),
    "POST /databases/{name}/backup": ("db", "backup"),
    "POST /databases/restore": ("db", "restore"),
    "GET /projects/{project_id}/git": ("git", "status"),
    "POST /projects/{project_id}/git/{repo}/fetch": ("git", "fetch"),
    "POST /projects/{project_id}/git/{repo}/pull": ("git", "pull"),
    "POST /projects/{project_id}/git/{repo}/switch": ("git", "switch"),
    "GET /projects/{project_id}/upgrade/plan": ("upgrade", "--plan"),
    "POST /projects/{project_id}/upgrade": ("upgrade", "--no-snapshot"),
    "GET /projects/{project_id}/modules": ("modules", "list", "--all"),
    "POST /projects/{project_id}/modules/{action}": ("modules", "install", "--no-snapshot"),
    "GET /versions": ("versions", "list"),
    "POST /versions": ("versions", "download"),
    "GET /versions/remote": ("versions", "remote"),
    "POST /versions/check": ("versions", "check"),
    "POST /versions/{version_id}/update": ("versions", "update"),
    "POST /versions/enterprise/connect": ("versions", "connect"),
}

# Routes that carry no user action of their own.
PLUMBING = {
    "GET /state/repair": "a notice for the GUI about the repair the core made at its own start",
    "GET /jobs/{job_id}": "job progress; each CLI command waits for its own job",
    "POST /jobs/{job_id}/cancel": "Ctrl C stops a CLI command",
    "GET /jobs/{job_id}/backup": "the result of db backup, printed by the command",
    "GET /jobs/{job_id}/restore": "the result of db restore, printed by the command",
    "GET /jobs/{job_id}/upgrade": "the result of upgrade, printed by the command",
    "GET /jobs/{job_id}/modules": "the result of modules install/upgrade, printed by the command",
}


def routes() -> set[str]:
    bus = EventBus()
    schema = create_app("", bus, JobManager(bus), set()).openapi()
    return {f"{m.upper()} {p.removeprefix('/api/v1')}" for p, ops in schema["paths"].items() for m in ops}


def resolve(path: tuple[str, ...]) -> tuple[Any, list[str]]:
    """The click command named by the leading words of `path`, and the options that follow."""
    command: Any = typer.main.get_command(cli)
    words = list(path)
    while words and not words[0].startswith("-"):
        assert hasattr(command, "commands"), f"odoodeck {' '.join(path)}: {words[0]!r} is not a group"
        sub = command.commands.get(words[0])
        assert sub is not None, f"odoodeck {' '.join(path)}: no command {words[0]!r}"
        command, words = sub, words[1:]
    return command, words


def test_every_route_is_mapped():
    found = routes()
    missing = sorted(found - PARITY.keys() - PLUMBING.keys())
    stale = sorted((PARITY.keys() | PLUMBING.keys()) - found)
    assert not missing, f"Routes without a CLI command: {missing}"
    assert not stale, f"Mapped routes that no longer exist: {stale}"


@pytest.mark.parametrize("route", sorted(PARITY))
def test_cli_command_exists(route):
    command, options = resolve(PARITY[route])
    names = {opt for param in command.params for opt in getattr(param, "opts", [])}
    for option in options:
        assert option in names, f"{route}: odoodeck {' '.join(PARITY[route])} has no {option}"
