"""Backups and restores in Odoo's own format (spec: Databases, Backup and Restore).

A backup is the zip Odoo's database manager makes: dump.sql (`pg_dump --no-owner`), filestore/ and
manifest.json. A restore takes that zip, or a `.dump` from `pg_dump -Fc`, the same way Odoo's restore_db does.
"""

import json
import os
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from psycopg import sql
from pydantic import BaseModel

from odoodeck import health, procs, settings
from odoodeck.db import (
    SNAP_MARK,
    DbError,
    Server,
    _drop,
    check_name,
    connect,
    exists,
    link_project,
    series,
    snapshots,
    terminate,
)
from odoodeck.runner import prepare
from odoodeck.workspace import odoo_conf, project_toml

Progress = Callable[[float, str], None]


class BackupOut(BaseModel):
    path: str
    size: int


def pg_tool(tool: str) -> str:
    folder = health.find_pg_bin(health.Probe(), settings.get(settings.PG_BIN))
    if not folder:
        raise DbError(
            "PG_TOOLS_MISSING",
            f"{tool} was not found",
            "Install the PostgreSQL client tools, or point OdooDeck to their bin folder in Settings.",
        )
    return str(Path(folder, tool))


def pg_env(srv: Server) -> dict[str, str]:
    env = dict(os.environ, PGHOST=srv.host, PGPORT=str(srv.port), PGUSER=srv.user)
    if srv.password:
        env["PGPASSWORD"] = srv.password
    return env


def _run(args: list[str], srv: Server, what: str, runner: procs.Runner) -> None:
    tail: list[str] = []

    def on_line(line: str) -> None:
        if line.strip():
            tail.append(line)
            del tail[:-20]

    code = runner(args, on_line, env=pg_env(srv))
    if code != 0:
        raise DbError("PG_TOOL_FAILED", f"{what} failed (exit code {code})", "\n".join(tail[-8:]))


def manifest(srv: Server, name: str) -> dict[str, object]:
    """The manifest.json Odoo writes, so Odoo's own database manager takes the zip back."""
    with connect(srv, name) as pg:
        modules: dict[str, str | None] = dict(
            pg.execute("SELECT name, latest_version FROM ir_module_module WHERE state = 'installed'").fetchall()
        )
        major, minor = divmod(pg.info.server_version // 100, 100)
    version = series(modules.get("base"))
    return {
        "odoo_dump": "1",
        "db_name": name,
        "version": version,
        "major_version": version,
        "pg_version": f"{major}.{minor}",
        "modules": modules,
    }


def backup(
    srv: Server,
    name: str,
    store: Path,
    out_dir: Path,
    progress: Progress,
    runner: procs.Runner = procs.run_lines,
) -> BackupOut:
    """Write `<out_dir>/<name>_<time>.zip`. The zip appears only when complete."""
    with connect(srv) as pg:
        if not exists(pg, name):
            raise DbError("DB_NOT_FOUND", f"No database {name}")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{name}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.zip"
    part = target.with_suffix(".zip.part")
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".backup-") as work:
        dump = Path(work, "dump.sql")
        progress(0.1, "Dumping the database")
        _run([pg_tool("pg_dump"), "--no-owner", f"--file={dump}", name], srv, "pg_dump", runner)
        info = manifest(srv, name)
        progress(0.6, "Packing the filestore")
        try:
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
                z.write(dump, "dump.sql")
                if store.is_dir():
                    for file in sorted(store.rglob("*")):
                        if file.is_file():
                            z.write(file, f"filestore/{file.relative_to(store).as_posix()}")
                z.writestr("manifest.json", json.dumps(info, indent=4))
            part.replace(target)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    progress(1.0, f"Backed up to {target.name}")
    return BackupOut(path=str(target), size=target.stat().st_size)


def _head(file: Path) -> bytes:
    with open(file, "rb") as fh:
        return fh.read(5)


def default_name(file: Path) -> str:
    """Database name from a file name: `itr_2026-12-07_10-00-00.zip` -> `itr_2026-12-07_10-00-00`."""
    return file.stem


def _extract_filestore(z: zipfile.ZipFile, store: Path) -> None:
    root = store.resolve()
    for member in z.infolist():
        if not member.filename.startswith("filestore/") or member.is_dir():
            continue
        dest = (store / member.filename.removeprefix("filestore/")).resolve()
        if not dest.is_relative_to(root):
            raise DbError("BACKUP_INVALID", "The backup has a file outside its filestore", member.filename)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with z.open(member) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)


def restore(
    srv: Server,
    file: Path,
    name: str,
    store: Path,
    progress: Progress,
    neutralize: list[str] | None = None,
    cwd: Path | None = None,
    runner: procs.Runner = procs.run_lines,
) -> None:
    """Create `name` from a backup and unpack its filestore into `store`. With `neutralize` (an odoo-bin
    command), the copy is neutralized before anything can run on it. A failure leaves nothing behind."""
    check_name(name)
    if not file.is_file():
        raise DbError("BACKUP_NOT_FOUND", f"No file {file}")
    is_zip = zipfile.is_zipfile(file)
    if is_zip:
        with zipfile.ZipFile(file) as z:
            if "dump.sql" not in z.namelist():
                raise DbError("BACKUP_INVALID", f"{file.name} has no dump.sql", "Is it an Odoo backup?")
    elif _head(file) != b"PGDMP":
        raise DbError("BACKUP_INVALID", f"{file.name} is neither an Odoo zip nor a pg_dump custom-format file")
    with connect(srv) as pg:
        if exists(pg, name):
            raise DbError("DB_EXISTS", f"A database named {name} already exists")
        if store.exists():
            raise DbError("FILESTORE_EXISTS", f"A filestore for {name} already exists", str(store))
        # Odoo's _create_empty_database also sets LC_COLLATE 'C', but on Windows PostgreSQL then refuses every
        # connection ("collations with different collate and ctype values are not supported on this platform").
        pg.execute(sql.SQL("CREATE DATABASE {} ENCODING 'unicode' TEMPLATE template0").format(sql.Identifier(name)))
    try:
        with tempfile.TemporaryDirectory(prefix="odoodeck-restore-") as work:
            if is_zip:
                progress(0.1, "Unpacking the dump")
                with zipfile.ZipFile(file) as z:
                    z.extract("dump.sql", work)
                progress(0.2, "Loading the database")
                # psql carries on past errors such as a missing role, the same as Odoo's restore.
                _run(
                    [pg_tool("psql"), "-q", f"--dbname={name}", "-f", str(Path(work, "dump.sql"))], srv, "psql", runner
                )
                progress(0.7, "Unpacking the filestore")
                with zipfile.ZipFile(file) as z:
                    _extract_filestore(z, store)
            else:
                progress(0.2, "Loading the database")
                _run([pg_tool("pg_restore"), "--no-owner", f"--dbname={name}", str(file)], srv, "pg_restore", runner)
        if neutralize:
            progress(0.85, "Neutralizing (no mail, crons or payments)")
            neutralize_db(neutralize, name, cwd, runner)
    except BaseException:
        with connect(srv) as pg:
            if exists(pg, name):
                _drop(pg, name)
        shutil.rmtree(store, ignore_errors=True)
        raise
    progress(1.0, f"Restored {name}")


def _aside(name: str) -> str:
    return f"{name[: snapshots.PREFIX]}{SNAP_MARK}replaced"


def _restore_over(
    srv: Server,
    file: Path,
    name: str,
    store: Path,
    progress: Progress,
    neutralize: list[str] | None,
    cwd: Path | None,
) -> None:
    """Restore into `name` although it exists: the old database and filestore are moved aside first, put back
    if the restore fails, and dropped once it succeeds. The caller has had the user confirm the name."""
    aside, aside_store = _aside(name), store.with_name(f"{name}{SNAP_MARK}replaced")
    with connect(srv) as pg:
        moved = exists(pg, name)
        if moved:
            progress(0.0, f"Moving the current {name} aside")
            if exists(pg, aside):
                _drop(pg, aside)
            terminate(pg, name)
            pg.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(name), sql.Identifier(aside)))
    moved_store = store.exists()
    if moved_store:
        shutil.rmtree(aside_store, ignore_errors=True)
        store.rename(aside_store)
    try:
        restore(srv, file, name, store, progress, neutralize, cwd)
    except BaseException:
        if moved_store and not store.exists():
            aside_store.rename(store)
        if moved:
            with connect(srv) as pg:
                if not exists(pg, name) and exists(pg, aside):
                    pg.execute(
                        sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(aside), sql.Identifier(name))
                    )
        raise
    with connect(srv) as pg:
        if exists(pg, aside):
            _drop(pg, aside)
    shutil.rmtree(aside_store, ignore_errors=True)


def neutralize_command(command: list[str], name: str) -> list[str]:
    """`python odoo-bin neutralize -c conf -d <db>`: the subcommand goes right after odoo-bin."""
    return [*command[:2], "neutralize", *command[2:], "-d", name]


def neutralize_db(
    command: list[str], name: str, cwd: Path | None = None, runner: procs.Runner = procs.run_lines
) -> None:
    tail: list[str] = []

    def on_line(line: str) -> None:
        if line.strip():
            tail.append(line)
            del tail[:-20]

    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    code = runner(neutralize_command(command, name), on_line, env=env, cwd=str(cwd) if cwd else None)
    if code != 0:
        raise DbError("NEUTRALIZE_FAILED", f"Odoo could not neutralize {name} (exit code {code})", "\n".join(tail[-8:]))


class RestoreOut(BaseModel):
    name: str
    neutralized: bool
    snapshot_id: int | None
    linked: bool
    replaced: bool = False


def restore_flow(
    srv: Server,
    file: Path,
    name: str,
    progress: Progress,
    project: tuple[int, Path] | None = None,
    neutralize: bool = True,
    snapshot: bool = True,
    link: bool = True,
    replace: bool = False,
) -> RestoreOut:
    """Spec flow E: restore, neutralize with the project's Odoo, snapshot "After restore", link the project.

    The filestore goes where OdooDeck will look for it: the project's data_dir when the database ends up linked
    to it, Odoo's default otherwise."""
    command: list[str] | None = None
    cwd: Path | None = None
    folder = odoo_conf.default_data_dir()
    linked = False
    if project:
        project_id, project_file = project
        toml = project_toml.read(project_file)
        linked = link and toml.database.name in (None, name)
        if linked:
            folder = odoo_conf.data_dir(project_file, toml)
        if neutralize:
            cmd = prepare(project_id, project_file, lambda f, m: progress(f * 0.1, m), check_free=False)
            command, cwd = cmd.args, cmd.cwd
    elif neutralize:
        raise DbError(
            "NEUTRALIZE_NEEDS_PROJECT",
            "Neutralize runs the project's Odoo",
            "Pick the project the database is for, or restore without neutralizing.",
        )
    store = folder / "filestore" / name

    def step(f: float, m: str) -> None:
        progress(0.1 + f * 0.75, m)

    if replace:
        _restore_over(srv, file, name, store, step, command, cwd)
    else:
        restore(srv, file, name, store, step, command, cwd)
    snapshot_id = None
    if snapshot:
        snap = snapshots.take(srv, name, folder, lambda f, m: progress(0.85 + f * 0.1, m), "After restore", "automatic")
        snapshot_id = snap.id
    if linked and project:
        link_project(project[1], name)
    progress(1.0, f"Restored {name}")
    return RestoreOut(name=name, neutralized=bool(command), snapshot_id=snapshot_id, linked=linked, replaced=replace)
