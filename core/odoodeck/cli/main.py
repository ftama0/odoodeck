"""`odoodeck` command line (spec: CLI). Exit codes: 0 ok, 1 failed, 2 bad usage, 3 confirmation needed."""

import json
import secrets
import sqlite3
import time
import webbrowser
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.table import Table

from odoodeck import (
    __version__,
    client,
    credentials,
    db,
    diagnostics,
    envs,
    git,
    health,
    paths,
    ports,
    preferences,
    project_config,
    projects,
    settings,
    state,
    upgrade,
    versions,
    workspace,
)
from odoodeck.db import backups, snapshots
from odoodeck.git import repos
from odoodeck.runner import RunnerError, prepare
from odoodeck.upgrade import modules as project_modules
from odoodeck.workspace import new_project, odoo_conf, project_toml
from odoodeck.workspace.models import Port, TomlDatabase, TomlServer

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Manage Odoo on Windows.")
console = Console()

STATUS_STYLE = {"ok": "green", "warning": "yellow", "error": "red"}


@app.command()
def version() -> None:
    """Print the OdooDeck version."""
    console.print(f"OdooDeck {__version__}")


def _print_health(results: list[health.CheckResult]) -> None:
    table = Table(show_header=True, header_style="bold")
    for col in ("Check", "Status", "Detail", "Fix"):
        table.add_column(col)
    for r in results:
        fix = (r.fix.command or r.fix.label) if r.fix else ""
        table.add_row(r.label, f"[{STATUS_STYLE[r.status]}]{r.status}[/]", r.detail, fix)
    console.print(table)


def _run_fix(result: health.CheckResult, probe: health.Probe) -> None:
    fix = result.fix
    assert fix is not None
    if fix.action == "pick_folder":
        folder = typer.prompt(f"{result.label}: PostgreSQL bin folder (empty to skip)", default="", show_default=False)
        if folder:
            settings.put(settings.PG_BIN, health.validate_pg_bin(folder))
            console.print(f"Saved {folder}")
        return
    what = f"run {fix.command}" if fix.action == "winget" else fix.label.lower()
    if not typer.confirm(f"{result.label}: {what}?", default=False):
        return
    if fix.action == "open_services":
        probe.open("services.msc")
    else:
        console.print(health.install_package(probe, fix.package or "", lambda _f, line: console.print(f"  {line}")))


@app.command("health")
def health_cmd(
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
    fix: Annotated[bool, typer.Option("--fix", help="Offer to run each fix, then check again")] = False,
) -> None:
    """Check PostgreSQL, git, wkhtmltopdf, uv, long paths and disk space."""
    probe = health.Probe()
    results = health.run_all(probe, pg_bin=settings.get(settings.PG_BIN))
    if as_json and not fix:
        typer.echo(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        _print_health(results)
    if fix:
        todo = [r for r in results if r.status != health.Status.OK and r.fix and r.fix.action in health.RUNNABLE]
        if not todo:
            console.print("Nothing OdooDeck can fix here.")
        for r in todo:
            try:
                _run_fix(r, probe)
            except health.FixError as exc:
                console.print(f"[red]{exc.title}[/] {exc.detail or ''}")
        if todo:
            results = health.run_all(probe, pg_bin=settings.get(settings.PG_BIN))
            _print_health(results)
    if any(r.status == health.Status.ERROR for r in results):
        raise typer.Exit(1)


env_app = typer.Typer(no_args_is_help=True, help="Python environments of projects.")
app.add_typer(env_app, name="env")


@env_app.command("sync")
def env_sync(
    project: Annotated[str, typer.Argument(help="Project id, name or project.toml path")],
    recreate: Annotated[bool, typer.Option("--recreate", help="Delete the venv and build it again")] = False,
) -> None:
    """Create or sync a project's venv with uv."""
    with closing(state.connect()) as conn:
        try:
            path = projects.find(conn, project)
        except projects.ProjectNotFound as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(2) from exc
    try:
        result = envs.sync(path, lambda _f, line: console.print(f"  [dim]{line}[/]"), recreate)
    except envs.EnvError as exc:
        console.print(f"[red]{exc.title}[/] {exc.detail or ''}")
        raise typer.Exit(1) from exc
    verb = "Created" if result.created else "Synced"
    console.print(f"{verb} {result.venv} (Python {result.python}, {len(result.requirements)} requirement files)")


@app.command("credentials")
def credentials_cmd(
    pg_user: Annotated[str | None, typer.Option("--pg-user", help="Database user projects use by default")] = None,
) -> None:
    """Save the PostgreSQL and Odoo master passwords in Windows Credential Manager."""
    if pg_user:
        settings.put(credentials.PG_USER, pg_user)
    user = credentials.default_pg_user()
    pg = typer.prompt(
        f"PostgreSQL password for {user} (empty keeps it)", default="", hide_input=True, show_default=False
    )
    master = typer.prompt("Odoo master password (empty keeps it)", default="", hide_input=True, show_default=False)
    try:
        if pg:
            credentials.set_pg_password(user, pg)
        if master:
            credentials.set_master_password(master)
    except credentials.CredentialsError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1) from exc
    saved = {"PostgreSQL": credentials.pg_password(user), "master": credentials.master_password()}
    console.print(", ".join(f"{k} password {'saved' if v else 'not set'}" for k, v in saved.items()))


settings_app = typer.Typer(no_args_is_help=True, help="OdooDeck settings: PostgreSQL login, pg_bin, ports, remotes.")
app.add_typer(settings_app, name="settings")


def _print_settings(out: preferences.SettingsOut) -> None:
    rows = [
        ("PostgreSQL", f"{out.pg_user}@{out.pg_host}:{out.pg_port}"),
        ("PostgreSQL password", "saved" if out.pg_password_saved else "not saved"),
        ("Odoo master password", "saved" if out.master_password_saved else "not saved"),
        ("pg_bin", out.pg_bin or "(found on PATH)"),
        ("HTTP ports", out.http_pool),
        ("gevent ports", out.gevent_pool),
        ("Odoo remote", out.odoo_remote),
        ("Enterprise remote", out.enterprise_remote),
    ]
    table = Table(show_header=False, box=None)
    for key, value in rows:
        table.add_row(f"[bold]{key}[/]", value)
    console.print(table)


@settings_app.command("show")
def settings_show(as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False) -> None:
    """Current settings. Passwords only show whether one is saved."""
    with closing(state.connect()) as conn:
        out = preferences.read(conn)
    if as_json:
        typer.echo(out.model_dump_json(indent=2))
    else:
        _print_settings(out)


@settings_app.command("set")
def settings_set(
    pg_host: Annotated[str | None, typer.Option("--pg-host", help="PostgreSQL host; '' resets")] = None,
    pg_port: Annotated[int | None, typer.Option("--pg-port", help="PostgreSQL port")] = None,
    pg_user: Annotated[str | None, typer.Option("--pg-user", help="Database user projects use by default")] = None,
    pg_bin: Annotated[str | None, typer.Option("--pg-bin", help="PostgreSQL bin folder; '' uses PATH")] = None,
    http_pool: Annotated[str | None, typer.Option("--http-pool", help="e.g. 8069-8199; '' resets")] = None,
    gevent_pool: Annotated[str | None, typer.Option("--gevent-pool", help="e.g. 8269-8399; '' resets")] = None,
    odoo_remote: Annotated[str | None, typer.Option("--odoo-remote", help="Git remote for Odoo; '' resets")] = None,
    enterprise_remote: Annotated[
        str | None, typer.Option("--enterprise-remote", help="Git remote for Enterprise; '' resets")
    ] = None,
) -> None:
    """Change settings. Passwords: odoodeck credentials."""
    body = preferences.SettingsIn(
        pg_host=pg_host,
        pg_port=pg_port,
        pg_user=pg_user,
        pg_bin=pg_bin,
        http_pool=http_pool,
        gevent_pool=gevent_pool,
        odoo_remote=odoo_remote,
        enterprise_remote=enterprise_remote,
    )
    with closing(state.connect()) as conn:
        try:
            out = preferences.save(conn, body)
        except preferences.SettingsError as exc:
            console.print(f"[red]{exc.title}[/]" + (f" {exc.detail}" if exc.detail else ""))
            raise typer.Exit(1) from exc
    _print_settings(out)


@settings_app.command("test-pg")
def settings_test_pg() -> None:
    """Log in to PostgreSQL with the saved settings."""
    with closing(state.connect()) as conn:
        try:
            out = preferences.test_pg(conn, preferences.PgTestIn())
        except db.DbError as exc:
            console.print(f"[red]{exc.title}[/]" + (f" {exc.detail}" if exc.detail else ""))
            raise typer.Exit(1) from exc
    console.print(f"[green]Connected[/] as {out.user} to {out.host}:{out.port}, PostgreSQL {out.server_version}")


@app.command("diagnostics")
def diagnostics_cmd(
    out: Annotated[str | None, typer.Option("--out", "-o", help="Zip to write (default: in this folder)")] = None,
) -> None:
    """Zip versions, health results, settings and the last 500 log lines, passwords and tokens redacted."""
    path = str(Path(out or diagnostics.default_name()).expanduser().absolute())
    try:
        saved = client.Core().call("POST", "/diagnostics", {"path": path})
    except client.CoreNotRunning:
        try:
            saved = diagnostics.build(path).model_dump()
        except diagnostics.DiagnosticsError as exc:
            console.print(f"[red]{exc.title}[/]" + (f" {exc.detail}" if exc.detail else ""))
            raise typer.Exit(1) from exc
    except client.ApiError as exc:
        raise _fail(exc) from exc
    console.print(f"Saved {saved['path']} ({_size(saved['size_bytes'])}). Look through it before you share it.")


@app.command("conf")
def conf_cmd(project: Annotated[str, typer.Argument(help="Project id, name or project.toml path")]) -> None:
    """Print the odoo.conf a start would generate, secrets masked."""
    with closing(state.connect()) as conn:
        try:
            path = projects.find(conn, project)
        except projects.ProjectNotFound as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(2) from exc
        row = conn.execute("SELECT id FROM projects WHERE toml_path = ?", (str(path),)).fetchone()
        toml = project_toml.read(path)
        http, gevent = ports.resolve(conn, row["id"], toml.server.http_port, toml.server.gevent_port, check_free=False)
    typer.echo(odoo_conf.build(path, toml, http, gevent).text(masked=True), nl=False)


ProjectArg = Annotated[str, typer.Argument(help="Project id, name or project.toml path")]

config_app = typer.Typer(no_args_is_help=True, help="A project's settings in project.toml.")
app.add_typer(config_app, name="config")


def _config_target(project: str) -> tuple[int, Path]:
    with closing(state.connect()) as conn:
        try:
            path = projects.find(conn, project)
        except projects.ProjectNotFound as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(2) from exc
        rows = conn.execute("SELECT id, toml_path FROM projects").fetchall()
    return next(int(r["id"]) for r in rows if Path(r["toml_path"]) == path), path


def _print_config(out: project_config.ConfigOut) -> None:
    p = out.project
    srv = p.server
    rows = [
        ("Database", p.database.name or "(not set: Odoo asks)"),
        ("Database filter", p.database.filter or ""),
        ("HTTP port", str(srv.http_port)),
        ("gevent port", str(srv.gevent_port)),
        ("Workers", str(srv.workers)),
        ("Dev flags", ",".join(srv.dev) or "(none)"),
        ("Addons", "\n".join(p.paths.addons) or "(none)"),
        ("Options", "\n".join(f"{k} = {v}" for k, v in p.options.items()) or "(none)"),
    ]
    table = Table(show_header=False, box=None)
    for key, value in rows:
        table.add_row(f"[bold]{key}[/]", value)
    console.print(table)
    console.print(f"[dim]{out.toml_path}[/]")


@config_app.command("show")
def config_show(
    project: ProjectArg,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable, with the odoo.conf preview")] = False,
) -> None:
    """The project's settings from project.toml."""
    pid, path = _config_target(project)
    with closing(state.connect()) as conn:
        out = project_config.describe(conn, pid, path, project_toml.read(path), running=False)
    if as_json:
        typer.echo(out.model_dump_json(indent=2, by_alias=True))
    else:
        _print_config(out)


@config_app.command("set")
def config_set(
    project: ProjectArg,
    db_name: Annotated[str | None, typer.Option("--db", help="Database name; '' clears it")] = None,
    db_filter: Annotated[str | None, typer.Option("--db-filter", help="dbfilter; '' clears it")] = None,
    http_port: Annotated[str | None, typer.Option("--http-port", help="A port, or auto")] = None,
    gevent_port: Annotated[str | None, typer.Option("--gevent-port", help="A port, or auto")] = None,
    workers: Annotated[int | None, typer.Option("--workers", help="0 runs one process")] = None,
    dev: Annotated[
        str | None, typer.Option("--dev", help="Comma-separated dev flags, e.g. xml,reload; '' clears")
    ] = None,
    addons: Annotated[
        list[str] | None, typer.Option("--addons", help="Addons folder; repeat in order, replaces all")
    ] = None,
    option: Annotated[list[str] | None, typer.Option("--option", help="key=value for odoo.conf; repeatable")] = None,
    unset: Annotated[list[str] | None, typer.Option("--unset-option", help="Remove an odoo.conf option")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Check and show the result without saving")] = False,
) -> None:
    """Change settings in project.toml. They apply on the next start."""
    pid, path = _config_target(project)
    current = project_toml.read(path)
    patch = project_config.ConfigPatch()
    if db_name is not None or db_filter is not None:
        patch.database = TomlDatabase(
            name=current.database.name if db_name is None else db_name,
            filter=current.database.filter if db_filter is None else db_filter,
        )

    def port(value: str | None, now: Port) -> Port:
        if value is None:
            return now
        if value == "auto":
            return "auto"
        if not value.isdigit():
            console.print(f"[red]{value!r} is not a port.[/] Use a number or auto.")
            raise typer.Exit(2)
        return int(value)

    if any(v is not None for v in (http_port, gevent_port, workers, dev)):
        srv = current.server
        patch.server = TomlServer(
            http_port=port(http_port, srv.http_port),
            gevent_port=port(gevent_port, srv.gevent_port),
            workers=srv.workers if workers is None else workers,
            dev=srv.dev if dev is None else [f.strip() for f in dev.split(",") if f.strip()],
        )
    if addons is not None:
        patch.addons = addons
    if option or unset:
        options = dict(current.options)
        for item in option or []:
            key, sep, value = item.partition("=")
            if not sep:
                console.print(f"[red]{item!r} needs the form key=value.[/]")
                raise typer.Exit(2)
            options[key.strip()] = value
        for key in unset or []:
            options.pop(key, None)
        patch.options = options
    try:
        changed = project_config.apply(path, current, patch)
    except project_config.ConfigError as exc:
        console.print(f"[red]{exc.title}[/]" + (f" {exc.detail}" if exc.detail else ""))
        raise typer.Exit(1) from exc
    if not dry_run:
        project_config.save(path, changed)
    with closing(state.connect()) as conn:
        out = project_config.describe(conn, pid, path, changed, running=False)
    _print_config(out)
    console.print(
        "[yellow]Dry run: nothing saved.[/]"
        if dry_run
        else "[green]Saved.[/] A running instance picks it up after a restart."
    )


def _core() -> client.Core:
    try:
        return client.Core()
    except client.CoreNotRunning as exc:
        console.print("[red]OdooDeck is not running.[/] Open the app first; instances run inside it.")
        raise typer.Exit(1) from exc


def _project_id(ref: str) -> int:
    with closing(state.connect()) as conn:
        try:
            path = projects.find(conn, ref)
        except projects.ProjectNotFound as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(2) from exc
        return int(conn.execute("SELECT id FROM projects WHERE toml_path = ?", (str(path),)).fetchone()["id"])


def _fail(exc: client.ApiError) -> typer.Exit:
    detail = exc.body.get("detail")
    console.print(f"[red]{exc}[/]" + (f" {detail}" if detail else ""))
    return typer.Exit(1)


def _start(project: str, action: str) -> None:
    core, pid = _core(), _project_id(project)
    while True:
        try:
            job = core.call("POST", f"/projects/{pid}/{action}")
            break
        except client.ApiError as exc:
            if exc.code != "GITIGNORE_DECISION":
                raise _fail(exc) from exc
            console.print(exc.body.get("detail", ""))
            add = typer.confirm("Add .odoodeck/ to that repo's .gitignore?", default=True)
            core.call("POST", f"/projects/{pid}/gitignore", {"decision": "add" if add else "skip"})
    message = None
    while job["state"] not in ("done", "failed", "cancelled"):
        if job.get("message") and job["message"] != message:
            message = job["message"]
            console.print(f"  [dim]{message}[/]")
        time.sleep(0.3)
        job = core.call("GET", f"/jobs/{job['id']}")
    if job["state"] != "done":
        console.print(f"[red]{job.get('error') or 'The start failed'}[/]")
        raise typer.Exit(1)
    deadline = time.monotonic() + 125
    while time.monotonic() < deadline:
        inst = core.call("GET", f"/projects/{pid}/instance")
        if inst["state"] == "running":
            console.print(f"[green]Running[/] on http://localhost:{inst['http_port']} (PID {inst['pid']})")
            return
        if inst["state"] in ("failed", "stopped"):
            console.print(f"[red]{inst.get('error') or 'Odoo stopped'}[/] See: odoodeck logs {project}")
            raise typer.Exit(1)
        time.sleep(0.5)


@app.command("start")
def start_cmd(project: ProjectArg) -> None:
    """Start a project's Odoo (syncs its environment first when needed)."""
    _start(project, "start")


@app.command("restart")
def restart_cmd(project: ProjectArg) -> None:
    """Stop, then start a project's Odoo."""
    _start(project, "restart")


@app.command("stop")
def stop_cmd(project: ProjectArg) -> None:
    """Stop a project's Odoo: CTRL_BREAK, then the whole process tree after 10 s."""
    core, pid = _core(), _project_id(project)
    try:
        core.call("POST", f"/projects/{pid}/stop")
    except client.ApiError as exc:
        raise _fail(exc) from exc
    for _ in range(40):
        if core.call("GET", f"/projects/{pid}/instance")["state"] in ("stopped", "failed"):
            console.print("Stopped")
            return
        time.sleep(0.5)
    console.print("[yellow]Still stopping[/]")


LEVEL_STYLE = {"DEBUG": "dim", "INFO": "", "WARNING": "yellow", "ERROR": "red", "CRITICAL": "bold red"}


@app.command("logs")
def logs_cmd(
    project: ProjectArg,
    follow: Annotated[bool, typer.Option("-f", "--follow", help="Keep printing new entries")] = False,
    level: Annotated[str | None, typer.Option("--level", help="Only this level and above")] = None,
) -> None:
    """Show (or follow) a project's log."""
    core, pid = _core(), _project_id(project)
    since = 0
    query = f"&level={level}" if level else ""
    while True:
        for e in core.call("GET", f"/projects/{pid}/logs?since={since}{query}"):
            since = max(since, e["seq"])
            style = LEVEL_STYLE.get(e["level"], "")
            text = f"{e['time'] or ''} {e['level']} {e['logger'] or ''}: {e['message']}".strip()
            console.print(f"[{style}]{text}[/]" if style else text, markup=bool(style), highlight=False)
        if not follow:
            return
        time.sleep(0.5)


@app.command("open")
def open_cmd(project: ProjectArg) -> None:
    """Open the running instance in the browser."""
    core, pid = _core(), _project_id(project)
    inst = core.call("GET", f"/projects/{pid}/instance")
    if inst["state"] != "running":
        console.print(f"[red]Not running[/] ({inst['state']})")
        raise typer.Exit(1)
    webbrowser.open(f"http://localhost:{inst['http_port']}")


project_app = typer.Typer(no_args_is_help=True, help="Projects.")
app.add_typer(project_app, name="project")


@project_app.command("list")
def project_list(as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False) -> None:
    """Projects, state, ports."""
    try:
        rows = client.Core().call("GET", "/projects")
    except client.CoreNotRunning:
        with closing(state.connect()) as conn:
            rows = [p.model_dump() for p in projects.list_projects(conn)]
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    table = Table(header_style="bold")
    for col in ("Id", "Project", "Version", "State", "Port", "Env"):
        table.add_column(col)
    for p in rows:
        port = p.get("port") or p.get("http_port") or ""
        table.add_row(str(p["id"]), p["name"], f"{p['odoo_version']} {p['edition']}", p["state"], str(port), p["env"])
    console.print(table)


@project_app.command("new")
def project_new(
    name: Annotated[str, typer.Argument(help="Folder name of the new project")],
    version: Annotated[str, typer.Option("--version", "-v", help="Odoo version id or series, e.g. 18.0")],
    enterprise: Annotated[bool, typer.Option("--enterprise", help="Add the version's Enterprise addons")] = False,
    parent: Annotated[str | None, typer.Option("--parent", help="Folder to create it in")] = None,
    addons: Annotated[
        list[str] | None, typer.Option("--addons", help="Addons folder; repeat in order (default: the project folder)")
    ] = None,
    venv: Annotated[str | None, typer.Option("--venv", help="Use an existing Python environment")] = None,
    shared_venv: Annotated[
        bool, typer.Option("--shared-venv", help="Use the environment the version's other projects use")
    ] = False,
    database: Annotated[str | None, typer.Option("--db", help="Database to use")] = None,
    create_db: Annotated[bool, typer.Option("--create-db", help="Create --db now with this project's Odoo")] = False,
    demo: Annotated[bool, typer.Option("--demo", help="With --create-db: load demo data")] = False,
) -> None:
    """Make a project folder, write its project.toml and register it."""
    if create_db and not database:
        console.print("[red]--create-db needs --db NAME.[/]")
        raise typer.Exit(2)
    with closing(state.connect()) as conn:
        vid = _version_id(conn, version)
        if shared_venv and not venv:
            found = next(v for v in versions.list_versions(conn) if v.id == vid).venvs
            if not found:
                console.print("[red]No other project of this version has an environment to share.[/]")
                raise typer.Exit(2)
            venv = found[0]
        body = new_project.NewProjectIn(
            name=name,
            version_id=vid,
            edition="enterprise" if enterprise else "community",
            parent=parent,
            addons=addons if addons is not None else ["."],
            venv=venv,
            database=None if create_db else database,
        )
        try:
            out = new_project.create(conn, body)
        except new_project.NewProjectError as exc:
            console.print(f"[red]{exc.title}[/]" + (f" {exc.detail}" if exc.detail else ""))
            raise typer.Exit(1) from exc
    console.print(f"[green]Created {out.name}[/] (id {out.id}) [dim]{out.toml_path}[/]")
    if create_db and database:
        db_create(database, str(out.id), demo=demo, link=True)
    else:
        console.print(f"Start it with [bold]odoodeck start {out.name}[/].")


db_app = typer.Typer(no_args_is_help=True, help="PostgreSQL databases.")
app.add_typer(db_app, name="db")


def _size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _db_fail(exc: db.DbError | RunnerError | envs.EnvError) -> typer.Exit:
    console.print(f"[red]{exc.title}[/]" + (f" {exc.detail}" if exc.detail else ""))
    return typer.Exit(1)


@db_app.command("list")
def db_list(as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False) -> None:
    """Databases with size, Odoo version, filestore and project."""
    with closing(state.connect()) as conn:
        try:
            rows = db.list_databases(db.server(conn), conn)
        except db.DbError as exc:
            raise _db_fail(exc) from exc
    if as_json:
        typer.echo(json.dumps([r.model_dump() for r in rows], indent=2))
        return
    table = Table(header_style="bold")
    for col in ("Database", "Size", "Odoo", "Filestore", "Project"):
        table.add_column(col)
    for r in rows:
        project = r.project_name or ""
        if r.mismatch:
            project += f" [yellow](project is {r.project_version})[/]"
        if r.in_use:
            project += " [green]running[/]"
        table.add_row(r.name, _size(r.size), r.odoo_version or "-", _size(r.filestore_size), project)
    console.print(table)


@db_app.command("create")
def db_create(
    name: Annotated[str, typer.Argument(help="New database name")],
    project: Annotated[str, typer.Option("--project", "-p", help="Project whose Odoo creates it")],
    demo: Annotated[bool, typer.Option("--demo", help="Load demo data")] = False,
    link: Annotated[bool, typer.Option("--link/--no-link", help="Name it in project.toml if unset")] = True,
) -> None:
    """Create a database with a project's Odoo (installs base)."""
    pid = _project_id(project)
    with closing(state.connect()) as conn:
        path = projects.toml_of(conn, pid)
    assert path is not None

    def show(_f: float, message: str) -> None:
        console.print(f"  [dim]{message}[/]", highlight=False)

    try:
        cmd = prepare(pid, path, show, check_free=False)
        db.create(db.server(), name, cmd.args, cmd.cwd, cmd.major, show, demo)
    except (db.DbError, RunnerError, envs.EnvError) as exc:
        raise _db_fail(exc) from exc
    linked = link and db.link_project(path, name)
    console.print(f"[green]Created {name}[/]" + (f", linked to {project}" if linked else ""))


@db_app.command("drop")
def db_drop(
    name: Annotated[str, typer.Argument(help="Database to drop")],
    yes: Annotated[bool, typer.Option("--yes", help="Skip typing the name to confirm")] = False,
) -> None:
    """Drop a database and its filestore. This cannot be undone."""
    with closing(state.connect()) as conn:
        busy = db.in_use_by(conn, name)
        if busy:
            console.print(f"[red]{busy.name} is running on {name}.[/] Stop it first: odoodeck stop {busy.name}")
            raise typer.Exit(1)
        link = db.links(conn).get(name)
        if not yes and typer.prompt(f"Type {name} to drop it and its filestore") != name:
            console.print("Not dropped")
            raise typer.Exit(1)
        try:
            srv = db.server(conn)
            snapshots.delete_all(srv, name, db.data_dir(link))
            db.drop(srv, name, db.filestore(name, link))
        except db.DbError as exc:
            raise _db_fail(exc) from exc
    console.print(f"Dropped {name}")


def _show(_f: float, message: str) -> None:
    console.print(f"  [dim]{message}[/]", highlight=False)


@db_app.command("backup")
def db_backup(
    name: Annotated[str, typer.Argument(help="Database to back up")],
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Folder for the zip")] = None,
) -> None:
    """Back up a database and its filestore as an Odoo-compatible zip."""
    with closing(state.connect()) as conn:
        link = db.links(conn).get(name)
        toml = projects.toml_of(conn, link.project_id) if link else None
    out_dir = out or (toml.parent if toml else paths.app_home()) / "backups"
    try:
        result = backups.backup(db.server(), name, db.filestore(name, link), out_dir, _show)
    except db.DbError as exc:
        raise _db_fail(exc) from exc
    console.print(f"[green]Backed up {name}[/] to {result.path} ({_size(result.size)})", highlight=False)


@db_app.command("restore")
def db_restore(
    file: Annotated[Path, typer.Argument(help="Odoo backup .zip, or a pg_dump -Fc .dump")],
    name: Annotated[str | None, typer.Option("--name", "-n", help="New database (default: the file name)")] = None,
    project: Annotated[str | None, typer.Option("--project", "-p", help="Project the database is for")] = None,
    neutralize: Annotated[
        bool, typer.Option("--neutralize/--no-neutralize", help="Stop mail, crons and payments (needs --project)")
    ] = True,
    snapshot: Annotated[bool, typer.Option("--snapshot/--no-snapshot", help="Snapshot it after restore")] = True,
    link: Annotated[bool, typer.Option("--link/--no-link", help="Name it in project.toml if unset")] = True,
    replace: Annotated[
        bool, typer.Option("--replace", help="Restore over a database that exists (asks you to type its name)")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="With --replace: skip typing the name")] = False,
) -> None:
    """Restore a backup into a new database, or over an existing one with --replace."""
    if neutralize and project is None:
        console.print("[red]Neutralize runs the project's Odoo.[/] Add --project, or --no-neutralize.")
        raise typer.Exit(2)
    name = name or backups.default_name(file)
    try:
        db.check_name(name)
        with db.connect(db.server()) as pg:
            over = db.exists(pg, name)
    except db.DbError as exc:
        raise _db_fail(exc) from exc
    if over:
        if not replace:
            console.print(f"[red]A database named {name} already exists.[/] Add --replace to restore over it.")
            raise typer.Exit(1)
        with closing(state.connect()) as conn:
            busy = db.in_use_by(conn, name)
        if busy:
            console.print(f"[red]{busy.name} is running on {name}.[/] Stop it first: odoodeck stop {busy.name}")
            raise typer.Exit(1)
        if not yes and typer.prompt(f"Type {name} to replace it and its filestore") != name:
            console.print("Not restored")
            raise typer.Exit(1)
    target = None
    if project:
        pid = _project_id(project)
        with closing(state.connect()) as conn:
            path = projects.toml_of(conn, pid)
        assert path is not None
        target = (pid, path)
    try:
        out = backups.restore_flow(db.server(), file, name, _show, target, neutralize, snapshot, link, over)
    except (db.DbError, RunnerError, envs.EnvError) as exc:
        raise _db_fail(exc) from exc
    notes = [
        n for n, on in (("replaced", out.replaced), ("neutralized", out.neutralized), ("linked", out.linked)) if on
    ]
    if out.snapshot_id:
        notes.append(f"snapshot {out.snapshot_id}")
    console.print(f"[green]Restored {out.name}[/]" + (f" ({', '.join(notes)})" if notes else ""))


@db_app.command("snapshot")
def db_snapshot(
    name: Annotated[str, typer.Argument(help="Database to snapshot")],
    label: Annotated[str | None, typer.Option("--label", "-m", help="What the snapshot is for")] = None,
    force: Annotated[bool, typer.Option("--force", help="End a running instance's connections")] = False,
) -> None:
    """Snapshot a database and its filestore."""
    with closing(state.connect()) as conn:
        busy = db.in_use_by(conn, name)
        if busy and not force:
            console.print(
                f"[red]{busy.name} is running on {name}.[/] A snapshot ends its connections; add --force to go on."
            )
            raise typer.Exit(3)
        folder = db.data_dir(db.links(conn).get(name))
    try:
        snap = snapshots.take(db.server(), name, folder, _show, label)
    except db.DbError as exc:
        raise _db_fail(exc) from exc
    console.print(f"[green]Snapshot {snap.id} of {name}[/] ({_size(snap.size)})")


@db_app.command("snapshots")
def db_snapshots(
    name: Annotated[str, typer.Argument(help="Database")],
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Snapshots of a database, newest first."""
    with closing(state.connect()) as conn:
        rows = snapshots.list_snapshots(conn, name, db.data_dir(db.links(conn).get(name)))
    if as_json:
        typer.echo(json.dumps([r.model_dump() for r in rows], indent=2))
        return
    table = Table(header_style="bold")
    for col in ("Id", "Taken", "Label", "Source", "Size"):
        table.add_column(col)
    for r in rows:
        table.add_row(str(r.id), r.created_at, r.label or "", r.source, _size(r.size))
    console.print(table)


@db_app.command("rollback")
def db_rollback(
    name: Annotated[str, typer.Argument(help="Database to roll back")],
    snapshot_id: Annotated[int, typer.Argument(help="Snapshot id (see db snapshots)")],
    yes: Annotated[bool, typer.Option("--yes", help="Skip typing the name to confirm")] = False,
    snapshot: Annotated[
        bool, typer.Option("--snapshot/--no-snapshot", help="Keep the current state as a snapshot first")
    ] = True,
) -> None:
    """Put a database and its filestore back as they were at a snapshot. Changes since are lost, unless the
    current state is kept as a "Before rollback" snapshot (the default)."""
    with closing(state.connect()) as conn:
        busy = db.in_use_by(conn, name)
        if busy:
            console.print(f"[red]{busy.name} is running on {name}.[/] Stop it first: odoodeck stop {busy.name}")
            raise typer.Exit(1)
        folder = db.data_dir(db.links(conn).get(name))
        if snapshot_id not in {s.id for s in snapshots.list_snapshots(conn, name, folder)}:
            console.print(f"[red]No snapshot {snapshot_id} of {name}.[/] See: odoodeck db snapshots {name}")
            raise typer.Exit(1)
    lost = "kept as a snapshot first" if snapshot else "lost"
    if (
        not yes
        and typer.prompt(f"Type {name} to roll it back to snapshot {snapshot_id} (changes since are {lost})") != name
    ):
        console.print("Not rolled back")
        raise typer.Exit(1)
    try:
        srv = db.server()
        before = snapshots.take(srv, name, folder, _show, "Before rollback", "automatic") if snapshot else None
        snapshots.rollback(srv, name, snapshot_id, folder, _show)
    except db.DbError as exc:
        raise _db_fail(exc) from exc
    kept = f" (the state before is snapshot {before.id})" if before else ""
    console.print(f"[green]Rolled {name} back to snapshot {snapshot_id}[/]{kept}")


@db_app.command("snapshot-drop")
def db_snapshot_drop(
    name: Annotated[str, typer.Argument(help="Database")],
    snapshot_id: Annotated[int, typer.Argument(help="Snapshot id")],
) -> None:
    """Delete one snapshot."""
    with closing(state.connect()) as conn:
        folder = db.data_dir(db.links(conn).get(name))
    try:
        snapshots.delete(db.server(), name, snapshot_id, folder)
    except db.DbError as exc:
        raise _db_fail(exc) from exc
    console.print(f"Deleted snapshot {snapshot_id}")


PROJECT_STATUS = {"ready": "green", "needs_setup": "yellow", "unsupported": "red"}
SEVERITY_STYLE = {"warning": "yellow", "error": "red"}


versions_app = typer.Typer(no_args_is_help=True, help="Odoo source versions.")
app.add_typer(versions_app, name="versions")


def _git_fail(exc: git.GitError | versions.VersionError) -> typer.Exit:
    console.print(f"[red]{exc.title}[/]" + (f"\n{exc.detail}" if exc.detail else ""), highlight=False)
    if exc.code == "GIT_AUTH_REQUIRED":
        console.print("Run [bold]odoodeck versions connect[/] to sign in to GitHub.")
    return typer.Exit(1)


def _steps() -> Callable[[float, str], None]:
    """Progress for git transfers: a line per phase and per 10%, not per percent."""
    last: dict[str, int] = {}

    def show(_f: float, message: str) -> None:
        phase, _, pct = message.rpartition(" ")
        if pct.endswith("%") and pct[:-1].isdigit():
            step = int(pct[:-1]) // 10
            if last.get(phase) == step:
                return
            last[phase] = step
        console.print(f"  [dim]{message}[/]", highlight=False)

    return show


def _version_id(conn: sqlite3.Connection, ref: str) -> int:
    rows = [v for v in versions.list_versions(conn) if str(v.id) == ref or v.version == ref]
    if len(rows) != 1:
        why = f"{ref} matches {len(rows)} versions; use the id" if rows else f"No version {ref}"
        console.print(f"[red]{why}[/]")
        raise typer.Exit(2)
    return rows[0].id


def _behind(t: versions.TreeOut) -> str:
    if not t.exists:
        return "[red]missing[/]"
    if not t.is_git:
        return "[dim]not a git checkout[/]"
    if t.error:
        return f"[red]{t.error}[/]"
    if t.behind is None:
        return "[dim]not checked[/]"
    return "[green]up to date[/]" if t.behind == 0 else f"[yellow]{t.behind} behind[/]"


def _print_versions(rows: list[versions.VersionOut]) -> None:
    table = Table(header_style="bold")
    for col in ("Id", "Version", "Edition", "Python", "Projects", "Location", "Status"):
        table.add_column(col)
    for v in rows:
        for i, t in enumerate(v.trees):
            first = i == 0
            table.add_row(
                str(v.id) if first else "",
                v.version if first else "",
                v.edition if first else "",
                v.python if first else "",
                str(v.projects) if first else "",
                t.path,
                _behind(t),
            )
    console.print(table)


@versions_app.command("list")
def versions_list(as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False) -> None:
    """Installed versions with the commits-behind count from the last check."""
    with closing(state.connect()) as conn:
        rows = versions.list_versions(conn)
    if as_json:
        typer.echo(json.dumps([r.model_dump() for r in rows], indent=2))
        return
    if not rows:
        console.print("No versions yet. Import a workspace or run [bold]odoodeck versions download 18.0[/].")
        return
    _print_versions(rows)


@versions_app.command("check")
def versions_check() -> None:
    """Fetch each version's branch and count the commits it is behind."""
    with closing(state.connect()) as conn:
        _print_versions(versions.check(conn, _show))


@versions_app.command("remote")
def versions_remote(as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False) -> None:
    """Series available on GitHub, 16.0 and later."""
    with closing(state.connect()) as conn:
        try:
            out = versions.remote(conn)
        except git.GitError as exc:
            raise _git_fail(exc) from exc
    if as_json:
        typer.echo(out.model_dump_json(indent=2))
        return
    table = Table(header_style="bold")
    for col in ("Version", "Installed", "Enterprise"):
        table.add_column(col)
    for v in out.versions:
        ent = "available" if v.enterprise_available else ("no access" if out.enterprise_access != "ok" else "-")
        table.add_row(v.version, v.installed or "", ent)
    console.print(table)
    if out.enterprise_access == "auth_required":
        console.print("Enterprise needs GitHub access: run [bold]odoodeck versions connect[/].")
    elif out.enterprise_access == "error":
        console.print(f"[yellow]Enterprise could not be checked:[/] {out.enterprise_error}", highlight=False)


@versions_app.command("download")
def versions_download(
    version: Annotated[str, typer.Argument(help="Series, such as 18.0")],
    enterprise: Annotated[bool, typer.Option("--enterprise", help="Also clone Enterprise")] = False,
    root: Annotated[Path | None, typer.Option("--root", help="Folder for odoo\\<v> and enterprise\\<v>")] = None,
) -> None:
    """Shallow-clone an Odoo series from GitHub and register it."""
    with closing(state.connect()) as conn:
        folder = str(root.resolve()) if root else versions.default_root(conn)
        if not folder:
            console.print("[red]No workspace yet.[/] Pass --root <folder>.")
            raise typer.Exit(2)
        try:
            out = versions.download(conn, version, "enterprise" if enterprise else "community", Path(folder), _steps())
        except (git.GitError, versions.VersionError) as exc:
            raise _git_fail(exc) from exc
    console.print(f"[green]Downloaded {out.version}[/] to {out.source_path}", highlight=False)
    if out.enterprise_path:
        console.print(f"Enterprise in {out.enterprise_path}", highlight=False)


@versions_app.command("update")
def versions_update(version: Annotated[str, typer.Argument(help="Version id or series")]) -> None:
    """Fast-forward a version's sources. Local changes stop it."""
    with closing(state.connect()) as conn:
        try:
            out = versions.update(conn, _version_id(conn, version), _steps())
        except (git.GitError, versions.VersionError) as exc:
            raise _git_fail(exc) from exc
    console.print("\n".join(out.updated) if out.updated else f"{out.version} was already up to date")


@versions_app.command("connect")
def versions_connect() -> None:
    """Sign in to GitHub for Enterprise through Git Credential Manager."""
    with closing(state.connect()) as conn:
        try:
            versions.connect_enterprise(conn)
        except git.GitError as exc:
            raise _git_fail(exc) from exc
    console.print("[green]Enterprise is reachable[/]")


git_app = typer.Typer(no_args_is_help=True, help="Addon repositories of a project.")
app.add_typer(git_app, name="git")


def _project_file(ref: str) -> Path:
    with closing(state.connect()) as conn:
        try:
            return projects.find(conn, ref)
        except projects.ProjectNotFound as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(2) from exc


def _repo_line(r: git.RepoStatus) -> list[str]:
    sync = []
    if r.ahead:
        sync.append(f"[cyan]{r.ahead} ahead[/]")
    if r.behind:
        sync.append(f"[yellow]{r.behind} behind[/]")
    local = []
    if r.changed:
        local.append(f"{r.changed} changed")
    if r.untracked:
        local.append(f"{r.untracked} untracked")
    if r.conflicts:
        local.append(f"[red]{r.conflicts} conflicts[/]")
    branch = r.branch or f"[yellow]detached at {(r.head or '')[:8]}[/]"
    upstream = r.upstream or "[dim]no upstream[/]"
    return [r.name, branch, upstream, ", ".join(sync) or "[green]in sync[/]", ", ".join(local) or "clean"]


def _print_repos(rows: list[git.RepoStatus]) -> None:
    table = Table(header_style="bold")
    for col in ("Repository", "Branch", "Tracks", "Remote", "Local"):
        table.add_column(col)
    for r in rows:
        table.add_row(*_repo_line(r))
    console.print(table)


@git_app.command("status")
def git_status(
    project: ProjectArg, as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False
) -> None:
    """Branch, ahead/behind (as of the last fetch) and local changes of each addon repository."""
    try:
        out = repos.project_status(_project_file(project))
    except git.GitError as exc:
        raise _git_fail(exc) from exc
    if as_json:
        typer.echo(out.model_dump_json(indent=2))
        return
    if out.repos:
        _print_repos(out.repos)
    else:
        console.print("No addon folder of this project is in a git repository.")
    for folder in out.not_git:
        console.print(f"[dim]Not in git: {folder}[/]", highlight=False)


def _each(project: str, repo: str | None, action: Callable[[Path, str], git.RepoStatus]) -> None:
    path = _project_file(project)
    try:
        names = [repo] if repo else [name for name, _, _ in repos.repos(path)]
        done = [action(path, name) for name in names]
    except git.GitError as exc:
        raise _git_fail(exc) from exc
    _print_repos(done)


RepoArg = Annotated[str | None, typer.Argument(help="Repository name; all when left out")]


@git_app.command("fetch")
def git_fetch(project: ProjectArg, repo: RepoArg = None) -> None:
    """Fetch the project's addon repositories."""
    _each(project, repo, repos.fetch)


@git_app.command("pull")
def git_pull(project: ProjectArg, repo: RepoArg = None) -> None:
    """Fast-forward the project's addon repositories (never merges or rebases)."""
    _each(project, repo, repos.pull)


@git_app.command("switch")
def git_switch(
    project: ProjectArg,
    repo: Annotated[str, typer.Argument(help="Repository name")],
    branch: Annotated[str, typer.Argument(help="Local branch, or a remote branch to track")],
) -> None:
    """Check out another branch in one addon repository."""
    _each(project, repo, lambda path, name: repos.switch(path, name, branch))


ACTION_STYLE = {"upgrade": "bold yellow", "restart": "cyan", "refresh": "blue", "nothing": "dim"}


def _upgrade_plan(project: str) -> tuple[int, Path, upgrade.UpgradePlan]:
    path = _project_file(project)
    with closing(state.connect()) as conn:
        pid = next(r["id"] for r in conn.execute("SELECT id, toml_path FROM projects") if Path(r["toml_path"]) == path)
        name = project_toml.read(path).database.name
        try:
            installed = upgrade.installed_modules(db.server(conn), name) if name else None
            return pid, path, upgrade.plan(conn, pid, path, installed)
        except upgrade.UpgradeError as exc:
            console.print(f"[red]{exc.title}[/]" + (f" {exc.detail}" if exc.detail else ""))
            raise typer.Exit(1) from exc
        except git.GitError as exc:
            raise _git_fail(exc) from exc


def _print_upgrade_plan(p: upgrade.UpgradePlan) -> None:
    for r in p.repos:
        if r.started_now:
            console.print(f"[dim]{r.name}: no baseline yet for {p.database}; tracking changes from now[/]")
        elif r.baseline_missing:
            console.print(f"[yellow]{r.name}: the baseline commit is gone; compared with HEAD[/]")
    if not p.modules:
        console.print(f"No module changed since the last upgrade of {p.database}.")
        return
    table = Table(header_style="bold")
    for col in ("Module", "Action", "Why"):
        table.add_column(col)
    for m in p.modules:
        top = max(m.files, key=lambda f: upgrade.RANK[f.action])
        why = (f"{top.path}: {top.reason}" if top.path else top.reason) + (
            f" (+{len(m.files) - 1} more)" if len(m.files) > 1 else ""
        )
        if m.installed is False:
            why = f"not installed in {p.database}"
        table.add_row(m.name, f"[{ACTION_STYLE[m.action]}]{m.action}[/]", why)
    console.print(table)


def _wait_job(core: client.Core, job: dict[str, Any]) -> dict[str, Any]:
    """Poll a core job to its end, printing each new progress message."""
    message = None
    while job["state"] not in ("done", "failed", "cancelled"):
        if job.get("message") and job["message"] != message:
            message = job["message"]
            console.print(f"  [dim]{message}[/]")
        time.sleep(0.3)
        job = core.call("GET", f"/jobs/{job['id']}")
    return job


@app.command("upgrade")
def upgrade_cmd(
    project: ProjectArg,
    plan_only: Annotated[bool, typer.Option("--plan", help="Show the plan without running it")] = False,
    no_snapshot: Annotated[bool, typer.Option("--no-snapshot", help="Skip the snapshot taken first")] = False,
    test: Annotated[bool, typer.Option("--test", help="Run the upgraded modules' tests (--test-enable)")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable plan")] = False,
) -> None:
    """Upgrade only the changed modules that need it (-u), restart once, or say which need a browser refresh.
    With --plan, only show what would run."""
    pid, _path, p = _upgrade_plan(project)
    if as_json:
        typer.echo(p.model_dump_json(indent=2))
        return
    _print_upgrade_plan(p)
    if plan_only or not p.modules:
        return
    core = _core()
    try:
        job = core.call("POST", f"/projects/{pid}/upgrade", {"snapshot": not no_snapshot, "test": test})
    except client.ApiError as exc:
        raise _fail(exc) from exc
    job = _wait_job(core, job)
    if job["state"] != "done":
        data = job.get("error_data") or {}
        console.print(f"[red]{job.get('error') or 'The upgrade failed'}[/]")
        for line in data.get("tail", [])[-15:]:
            console.print(f"  {line}", markup=False, highlight=False)
        if data.get("log_path"):
            console.print(f"Full log: {data['log_path']}")
        if data.get("snapshot_id") is not None:
            console.print(f"Roll back: odoodeck db rollback {data['database']} {data['snapshot_id']}")
        raise typer.Exit(1)
    out = core.call("GET", f"/jobs/{job['id']}/upgrade")
    if out["upgraded"]:
        console.print(
            f"[green]Upgraded[/] {', '.join(out['upgraded'])}" + ("" if out["started"] else " (Odoo stays stopped)")
        )
    elif out["restarted"]:
        console.print("[green]Restarted[/] Odoo")
    if out["refresh"]:
        console.print(f"Hard-refresh the browser for {', '.join(out['refresh'])} (web assets changed).")
    if out["snapshot_id"] is not None:
        console.print(f"[dim]Snapshot {out['snapshot_id']} of {out['database']} taken first.[/]")


modules_app = typer.Typer(no_args_is_help=True, help="Modules on a project's addons path.")
app.add_typer(modules_app, name="modules")
STATE_STYLE = {"installed": "green", "to upgrade": "yellow", "to install": "yellow", "to remove": "red"}


@modules_app.command("list")
def modules_list(
    project: ProjectArg,
    show_all: Annotated[bool, typer.Option("--all", help="Include core and Enterprise modules")] = False,
    installed_only: Annotated[bool, typer.Option("--installed", help="Only modules installed in the database")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable list")] = False,
) -> None:
    """The project's modules and their state in its database (project addons only, unless --all)."""
    path = _project_file(project)
    project_conf = project_toml.read(path)
    name = project_conf.database.name
    with closing(state.connect()) as conn:
        srv = db.server(conn, str(project_conf.options.get("db_user") or "") or None)
    out = project_modules.listing(path, project_modules.db_states(srv, name) if name else None)
    rows = [
        m for m in out.modules if (show_all or m.kind == "project") and (not installed_only or m.state == "installed")
    ]
    if as_json:
        typer.echo(project_modules.ModulesOut(**{**out.model_dump(), "modules": rows}).model_dump_json(indent=2))
        return
    if not out.database:
        console.print("[yellow]project.toml names no database; states are unknown.[/]")
    elif not out.database_reachable:
        console.print(f"[yellow]Could not ask {out.database}; states are unknown.[/]")
    table = Table(header_style="bold")
    for col in ("Module", "Title", "Version", "State", "From"):
        table.add_column(col)
    for m in rows:
        st = m.state or "-"
        table.add_row(m.name, m.title, m.version or "", f"[{STATE_STYLE.get(st, 'dim')}]{st}[/]", m.kind)
    console.print(table)


def _modules_run(project: str, action: str, names: list[str], no_snapshot: bool) -> None:
    path = _project_file(project)
    with closing(state.connect()) as conn:
        pid = next(r["id"] for r in conn.execute("SELECT id, toml_path FROM projects") if Path(r["toml_path"]) == path)
    core = _core()
    try:
        job = core.call("POST", f"/projects/{pid}/modules/{action}", {"modules": names, "snapshot": not no_snapshot})
    except client.ApiError as exc:
        raise _fail(exc) from exc
    job = _wait_job(core, job)
    if job["state"] != "done":
        data = job.get("error_data") or {}
        console.print(f"[red]{job.get('error') or f'The {action} failed'}[/]")
        for line in data.get("tail", [])[-15:]:
            console.print(f"  {line}", markup=False, highlight=False)
        if data.get("log_path"):
            console.print(f"Full log: {data['log_path']}")
        if data.get("snapshot_id") is not None:
            console.print(f"Roll back: odoodeck db rollback {data['database']} {data['snapshot_id']}")
        raise typer.Exit(1)
    out = core.call("GET", f"/jobs/{job['id']}/modules")
    verb = "Installed" if action == "install" else "Upgraded"
    console.print(f"[green]{verb}[/] {', '.join(out['modules'])}" + ("" if out["started"] else " (Odoo stays stopped)"))
    if out["snapshot_id"] is not None:
        console.print(f"[dim]Snapshot {out['snapshot_id']} of {out['database']} taken first.[/]")


ModulesArg = Annotated[list[str], typer.Argument(help="Technical module names")]
NoSnapshot = Annotated[bool, typer.Option("--no-snapshot", help="Skip the snapshot taken first")]


@modules_app.command("install")
def modules_install(project: ProjectArg, modules: ModulesArg, no_snapshot: NoSnapshot = False) -> None:
    """Install modules (-i) in the project's database: snapshot, stop, install, start again."""
    _modules_run(project, "install", modules, no_snapshot)


@modules_app.command("upgrade")
def modules_upgrade(project: ProjectArg, modules: ModulesArg, no_snapshot: NoSnapshot = False) -> None:
    """Upgrade modules (-u) in the project's database: snapshot, stop, upgrade, start again."""
    _modules_run(project, "upgrade", modules, no_snapshot)


def _print_plan(plan: workspace.ImportPlan) -> None:
    versions = Table(title="Odoo versions", title_justify="left", header_style="bold")
    for col in ("Id", "Source", "Min Python"):
        versions.add_column(col)
    for v in plan.versions:
        versions.add_row(v.id if v.supported else f"[red]{v.id}[/]", v.source_path, v.min_python or "")
    console.print(versions)

    projects = Table(title="Projects", title_justify="left", header_style="bold")
    for col in ("Project", "Edition", "Config", "Venv", "Port", "Status"):
        projects.add_column(col)
    for p in plan.projects:
        status = f"[{PROJECT_STATUS[p.status]}]{p.status.replace('_', ' ')}[/]"
        if p.already_imported:
            status += " (imported)"
        projects.add_row(
            p.id,
            p.edition,
            p.conf_link if p.conf_path else "none",
            "yes" if p.venv_path else "no",
            str(p.project.server.http_port),
            status,
        )
    console.print(projects)

    for issue in plan.issues:
        fix = f" [dim]Fix: {issue.fix.label}[/]" if issue.fix else ""
        console.print(f"[{SEVERITY_STYLE[issue.severity]}]{issue.severity}[/] {issue.message}{fix}")


@app.command()
def scan(
    path: Annotated[Path, typer.Argument(help="Folder to scan, e.g. D:\\Applications\\odoo")],
    apply: Annotated[bool, typer.Option("--apply", help="Write project.toml files and register them")] = False,
    project: Annotated[
        list[str] | None, typer.Option("--project", help="Only these project ids (repeatable); default all")
    ] = None,
    overwrite: Annotated[bool, typer.Option(help="Replace existing project.toml files")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Show the import plan for a folder; apply it with --apply."""
    if not path.is_dir():
        console.print(f"[red]Not a folder: {path}[/]")
        raise typer.Exit(2)
    plan = workspace.scan(path)
    if not apply:
        if as_json:
            typer.echo(plan.model_dump_json(indent=2, by_alias=True))
        else:
            _print_plan(plan)
            todo = sum(1 for p in plan.projects if p.status != "unsupported" and not p.already_imported)
            console.print(f"\nRun again with [bold]--apply[/] to write {todo} project.toml file(s).")
        return
    with closing(state.connect()) as conn:
        try:
            result = workspace.apply(plan, conn, project, overwrite)
        except workspace.UnknownProjects as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(2) from exc
    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return
    for written in result.written:
        console.print(f"[green]wrote[/] {written}")
    for skipped in result.skipped:
        console.print(f"[yellow]skipped[/] {skipped}")
    console.print(f"Registered {result.registered_projects} project(s) on {result.registered_versions} version(s).")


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
