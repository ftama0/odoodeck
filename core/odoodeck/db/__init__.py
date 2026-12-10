"""PostgreSQL databases of Odoo projects (spec: Core modules, Databases).

Queries go through psycopg 3; dumps and restores use pg_dump, pg_restore and psql from the local install.
Every name that reaches SQL is quoted with `sql.Identifier`.
"""

import os
import re
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql
from pydantic import BaseModel, ValidationError

from odoodeck import credentials, procs, settings
from odoodeck.workspace import odoo_conf, project_toml

PG_HOST = "pg_host"
PG_PORT = "pg_port"
# Odoo's own rule for database names (odoo.service.db.DB_NAME_RE), with a length cap PostgreSQL imposes.
NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
PROTECTED = frozenset({"postgres", "template0", "template1"})
SNAP_MARK = "__snap_"
ACTIVE = ("starting", "running", "stopping")

Progress = Callable[[float, str], None]


class DbError(Exception):
    def __init__(self, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.title, self.detail = code, title, detail


@dataclass(frozen=True)
class Server:
    host: str
    port: int
    user: str
    password: str | None


def server(conn: sqlite3.Connection | None = None, user: str | None = None) -> Server:
    """The PostgreSQL server projects use: settings, else localhost:5432 with the saved user and password.
    `user` is a project's own db_user, when project.toml names one."""
    user = user or credentials.default_pg_user()
    return Server(
        host=settings.get(PG_HOST, conn) or "localhost",
        port=int(settings.get(PG_PORT, conn) or 5432),
        user=user,
        password=credentials.pg_password(user),
    )


def connect(srv: Server, dbname: str = "postgres") -> psycopg.Connection:
    try:
        return psycopg.connect(
            host=srv.host,
            port=srv.port,
            user=srv.user,
            password=srv.password or None,
            dbname=dbname,
            connect_timeout=3,
            autocommit=True,
        )
    except psycopg.OperationalError as exc:
        # The SQLSTATE says why the server refused; no SQLSTATE means no server answered.
        if exc.sqlstate in ("28P01", "28000") or "password" in str(exc).lower():
            raise DbError(
                "PG_AUTH_FAILED",
                "PostgreSQL rejected the login",
                f"User {srv.user}. Save the password with odoodeck credentials.",
            ) from exc
        if exc.sqlstate == "3D000":
            raise DbError("DB_NOT_FOUND", f"No database {dbname}") from exc
        raise DbError("PG_UNREACHABLE", "Can't reach PostgreSQL", f"{srv.host}:{srv.port}") from exc


def check_name(name: str) -> None:
    if not NAME.match(name):
        raise DbError(
            "DB_NAME_INVALID",
            "That database name is not allowed",
            "Use letters, digits, _ . and -, starting with a letter or digit.",
        )
    if SNAP_MARK in name:
        raise DbError("DB_NAME_INVALID", "That database name is not allowed", f"{SNAP_MARK} marks snapshots.")


def exists(pg: psycopg.Connection, name: str) -> bool:
    return pg.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone() is not None


# --- projects that use a database ----------------------------------------------------------------------


@dataclass
class Link:
    project_id: int
    name: str
    version: str
    data_dir: Path


def links(conn: sqlite3.Connection) -> dict[str, Link]:
    """Database name -> the first project whose project.toml names it (spec: Databases, Link)."""
    out: dict[str, Link] = {}
    for row in conn.execute("SELECT id, toml_path FROM projects ORDER BY id"):
        path = Path(row["toml_path"])
        try:
            project = project_toml.read(path)
        except (OSError, ValueError, ValidationError):
            continue
        if project.database.name and project.database.name not in out:
            out[project.database.name] = Link(
                row["id"], project.name, project.odoo_version, odoo_conf.data_dir(path, project)
            )
    return out


def data_dir(link: Link | None) -> Path:
    return link.data_dir if link else odoo_conf.default_data_dir()


def filestore(name: str, link: Link | None) -> Path:
    return data_dir(link) / "filestore" / name


def active_projects(conn: sqlite3.Connection) -> set[int]:
    """Projects with a running instance; the runner keeps this table, so the CLI sees the app's instances too."""
    marks = ",".join("?" * len(ACTIVE))
    return {r["project_id"] for r in conn.execute(f"SELECT project_id FROM instances WHERE state IN ({marks})", ACTIVE)}


def in_use_by(conn: sqlite3.Connection, name: str) -> Link | None:
    link = links(conn).get(name)
    return link if link and link.project_id in active_projects(conn) else None


# --- list ----------------------------------------------------------------------------------------------


class DatabaseOut(BaseModel):
    name: str
    size: int
    odoo_version: str | None = None
    filestore: str
    filestore_size: int = 0
    project_id: int | None = None
    project_name: str | None = None
    project_version: str | None = None
    mismatch: bool = False
    in_use: bool = False
    snapshots: int = 0


def tree_size(path: Path) -> int:
    total = 0
    try:
        entries = list(os.scandir(path))
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                total += tree_size(Path(entry.path))
            else:
                total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def series(latest_version: str | None) -> str | None:
    """'18.0.1.3' (base's latest_version) -> '18.0'; saas versions keep their prefix ('saas~17.4')."""
    if not latest_version:
        return None
    parts = latest_version.split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else latest_version


def odoo_version(srv: Server, name: str) -> str | None:
    """The series that created the database, or None when it is not an Odoo database."""
    try:
        with connect(srv, name) as pg:
            row = pg.execute(
                "SELECT latest_version FROM ir_module_module WHERE name = 'base' AND state = 'installed'"
            ).fetchone()
    except (DbError, psycopg.Error):
        return None
    return series(row[0]) if row else None


def list_databases(srv: Server, conn: sqlite3.Connection) -> list[DatabaseOut]:
    with connect(srv) as pg:
        rows = pg.execute(
            "SELECT datname, pg_database_size(datname) FROM pg_database "
            "WHERE NOT datistemplate AND datallowconn AND has_database_privilege(datname, 'CONNECT') "
            "ORDER BY datname"
        ).fetchall()
    linked, active = links(conn), active_projects(conn)
    counts = {r[0]: r[1] for r in conn.execute("SELECT db_name, COUNT(*) FROM snapshots GROUP BY db_name")}
    out: list[DatabaseOut] = []
    for name, size in rows:
        if name in PROTECTED or SNAP_MARK in name:
            continue
        link = linked.get(name)
        store = filestore(name, link)
        version = odoo_version(srv, name)
        out.append(
            DatabaseOut(
                name=name,
                size=size,
                odoo_version=version,
                filestore=str(store),
                filestore_size=tree_size(store),
                project_id=link.project_id if link else None,
                project_name=link.name if link else None,
                project_version=link.version if link else None,
                mismatch=bool(link and version and version != link.version),
                in_use=bool(link and link.project_id in active),
                snapshots=counts.get(name, 0),
            )
        )
    return out


# --- create and drop -----------------------------------------------------------------------------------


def demo_args(major: int, demo: bool) -> list[str]:
    """16-18 load demo data unless told not to; 19 loads none unless asked (--with-demo)."""
    if major >= 19:
        return ["--with-demo"] if demo else []
    return [] if demo else ["--without-demo=all"]


def create(
    srv: Server,
    name: str,
    command: list[str],
    cwd: Path,
    major: int,
    progress: Progress,
    demo: bool = False,
    runner: procs.Runner = procs.run_lines,
) -> None:
    """`odoo-bin -d <db> -i base --stop-after-init` (spec: Databases, Create). Odoo creates the database itself."""
    check_name(name)
    with connect(srv) as pg:
        if exists(pg, name):
            raise DbError("DB_EXISTS", f"A database named {name} already exists")
    tail: list[str] = []

    def on_line(line: str) -> None:
        tail.append(line)
        del tail[:-20]
        text = line.split(": ", 1)[-1].strip()
        if text:
            progress(0.5, text[:160])

    progress(0.3, f"Installing base in {name}")
    args = [*command, "-d", name, "-i", "base", "--stop-after-init", "--no-http", *demo_args(major, demo)]
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    code = runner(args, on_line, env=env, cwd=str(cwd))
    if code != 0:
        # Leave nothing half-made behind, so the same name can be tried again.
        with connect(srv) as pg:
            if exists(pg, name):
                _drop(pg, name)
        raise DbError("CREATE_FAILED", f"Odoo could not create {name} (exit code {code})", "\n".join(tail[-8:]))
    progress(1.0, f"Created {name}")


def terminate(pg: psycopg.Connection, name: str) -> None:
    """End every other session on the database (Odoo reconnects on its next request)."""
    pg.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
        (name,),
    )


def _drop(pg: psycopg.Connection, name: str) -> None:
    terminate(pg, name)
    pg.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def drop(srv: Server, name: str, store: Path | None) -> None:
    """Drop the database (closing its connections) and its filestore, as Odoo's database manager does."""
    if name in PROTECTED:
        raise DbError("DB_PROTECTED", f"{name} belongs to PostgreSQL itself")
    with connect(srv) as pg:
        if not exists(pg, name):
            raise DbError("DB_NOT_FOUND", f"No database {name}")
        _drop(pg, name)
    if store is not None:
        shutil.rmtree(store, ignore_errors=True)


def link_project(project_file: Path, name: str) -> bool:
    """Set database.name in project.toml when it has none. Returns whether it changed."""
    project = project_toml.read(project_file)
    if project.database.name:
        return False
    project.database.name = name
    project_toml.write(project, project_file)
    return True
