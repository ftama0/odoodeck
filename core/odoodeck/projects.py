"""Registered projects: the rows in state.db plus what each project.toml says (spec: Local API, GET /projects)."""

import sqlite3
from pathlib import Path

from pydantic import BaseModel, ValidationError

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
    error: str | None = None


def list_projects(conn: sqlite3.Connection) -> list[ProjectOut]:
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
        venv = project.paths.venv
        out.append(
            ProjectOut(
                id=row["id"],
                name=project.name,
                odoo_version=project.odoo_version,
                edition=project.edition,
                toml_path=str(path),
                http_port=row["http_port"],
                needs_setup=not venv or not (project_toml.resolve(path, venv) / "pyvenv.cfg").is_file(),
            )
        )
    return out
