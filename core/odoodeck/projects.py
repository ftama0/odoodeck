"""Registered projects: the rows in state.db plus what each project.toml says (spec: Local API, GET /projects)."""

import sqlite3
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ValidationError

from odoodeck import envs
from odoodeck.runner import InstanceInfo, State
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import Edition


class ProjectOut(BaseModel):
    id: int
    name: str
    odoo_version: str
    edition: Edition
    toml_path: str
    http_port: int | None
    needs_setup: bool
    env: envs.EnvState = "missing"
    state: State = "stopped"
    port: int | None = None
    pid: int | None = None
    state_error: str | None = None
    error: str | None = None


def list_projects(conn: sqlite3.Connection, instance: Callable[[int], InstanceInfo] | None = None) -> list[ProjectOut]:
    out = _list(conn)
    if instance:
        for p in out:
            info = instance(p.id)
            p.state, p.port, p.pid, p.state_error = info.state, info.http_port, info.pid, info.error
    return out


def _list(conn: sqlite3.Connection) -> list[ProjectOut]:
    out: list[ProjectOut] = []
    for row in conn.execute("SELECT id, toml_path, http_port FROM projects ORDER BY id"):
        path = Path(row["toml_path"])
        try:
            project = project_toml.read(path)
        except (OSError, ValueError, ValidationError) as exc:
            reason = "project.toml is missing" if isinstance(exc, OSError) else "project.toml is not valid"
            out.append(
                ProjectOut(
                    id=row["id"],
                    name=path.parent.name,
                    odoo_version="unknown",
                    edition="community",
                    toml_path=str(path),
                    http_port=row["http_port"],
                    needs_setup=True,
                    error=reason,
                )
            )
            continue
        env = envs.status(path)
        out.append(
            ProjectOut(
                id=row["id"],
                name=project.name,
                odoo_version=project.odoo_version,
                edition=project.edition,
                toml_path=str(path),
                http_port=row["http_port"],
                needs_setup=env == "missing",
                env=env,
            )
        )
    return out


class ProjectNotFound(LookupError):
    pass


def find(conn: sqlite3.Connection, ref: str) -> Path:
    """The project.toml of a registered project, by id, name or path. A name used twice is an error."""
    rows = conn.execute("SELECT id, toml_path FROM projects ORDER BY id").fetchall()
    if ref.isdigit():
        hits = [r["toml_path"] for r in rows if r["id"] == int(ref)]
    else:
        target = Path(ref)
        hits = [
            r["toml_path"]
            for r in rows
            if Path(r["toml_path"]).parent.name == ref
            or (
                target.exists()
                and Path(r["toml_path"]).resolve() in (target.resolve(), (target / "project.toml").resolve())
            )
        ]
    if len(hits) != 1:
        raise ProjectNotFound(
            f"No project {ref}" if not hits else f"{ref} matches {len(hits)} projects; use the id or the path"
        )
    return Path(hits[0])


def toml_of(conn: sqlite3.Connection, project_id: int) -> Path | None:
    row = conn.execute("SELECT toml_path FROM projects WHERE id = ?", (project_id,)).fetchone()
    return Path(row["toml_path"]) if row else None
