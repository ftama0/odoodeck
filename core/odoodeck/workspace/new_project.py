"""New project wizard (spec: T-35): make the folder, write project.toml and register the project.

The project folder is `<parent>/<name>`; it may already exist (an addons repository you cloned) as long as it
has no project.toml. Its own folder is the first addons folder unless the caller says otherwise. The database
is optional: an existing one is linked here, a new one is created afterwards with POST /databases.
"""

import re
import sqlite3
from pathlib import Path

from pydantic import BaseModel, Field

from odoodeck import envs, versions
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import Edition, ProjectToml, TomlDatabase, TomlPaths

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
DB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class NewProjectIn(BaseModel):
    name: str = Field(description="Folder name of the project")
    version_id: int
    edition: Edition = "community"
    parent: str | None = Field(default=None, description="Folder to create it in; the version's usual one if left out")
    addons: list[str] = Field(
        default_factory=lambda: ["."], description="Addons folders, relative to the project folder or absolute"
    )
    venv: str | None = Field(default=None, description="An existing Python environment; a new .venv when left out")
    database: str | None = Field(default=None, description="An existing database to use")


class NewProjectOut(BaseModel):
    id: int
    name: str
    toml_path: str
    created_folder: bool = Field(description="The folder was (or, in a dry run, will be) made new")


class NewProjectError(Exception):
    def __init__(self, status: int, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.status, self.code, self.title, self.detail = status, code, title, detail


def _version(conn: sqlite3.Connection, version_id: int) -> versions.VersionOut:
    found = next((v for v in versions.list_versions(conn) if v.id == version_id), None)
    if found is None:
        raise NewProjectError(404, "VERSION_NOT_FOUND", f"No Odoo version {version_id}")
    return found


def plan(conn: sqlite3.Connection, body: NewProjectIn) -> tuple[Path, ProjectToml]:
    """The project.toml path and content, or a NewProjectError naming the first problem. Writes nothing."""
    name = body.name.strip()
    if not NAME.match(name):
        raise NewProjectError(
            422, "NAME_INVALID", f"{name!r} can't be a folder name", "Use letters, digits, '_', '.', '-'."
        )
    version = _version(conn, body.version_id)
    community = next(t for t in version.trees if t.kind == "community")
    enterprise = next((t for t in version.trees if t.kind == "enterprise"), None)
    if not community.exists:
        raise NewProjectError(422, "ODOO_SOURCE_MISSING", "The Odoo source folder was not found", community.path)
    if body.edition == "enterprise" and not (enterprise and enterprise.exists):
        raise NewProjectError(
            422, "ENTERPRISE_MISSING", f"Odoo {version.version} has no Enterprise addons here", "Download them first."
        )

    folder = Path(body.parent or version.projects_root) / name
    if not folder.is_absolute():
        raise NewProjectError(422, "FOLDER_INVALID", "Choose a full folder path", str(folder))
    toml = folder / "project.toml"
    if toml.exists():
        raise NewProjectError(409, "PROJECT_EXISTS", f"{folder} already has a project.toml", "Import it instead.")

    addons: list[str] = []
    for raw in body.addons:
        value = raw.strip()
        if not value:
            continue
        target = Path(value) if Path(value).is_absolute() else folder / value
        if target.resolve() != folder.resolve() and not target.is_dir():
            raise NewProjectError(422, "ADDONS_MISSING", f"Folder not found: {target}")
        entry = project_toml.rel_or_abs(target.resolve(), folder.resolve())
        if entry not in addons:
            addons.append(entry)

    venv: str | None = None
    if body.venv:
        venv_path = Path(body.venv)
        if not (venv_path / "pyvenv.cfg").is_file():
            raise NewProjectError(
                422, "VENV_INVALID", f"{venv_path} is not a Python environment", "It has no pyvenv.cfg."
            )
        venv = project_toml.rel_or_abs(venv_path.resolve(), folder.resolve())

    database = (body.database or "").strip() or None
    if database and not DB_NAME.match(database):
        raise NewProjectError(422, "DB_NAME_INVALID", f"{database!r} is not a valid database name")

    def rel(path: str) -> str:
        return project_toml.rel_or_abs(Path(path).resolve(), folder.resolve())

    project = ProjectToml(
        name=name,
        odoo_version=version.version,
        edition=body.edition,
        paths=TomlPaths(
            odoo=rel(community.path),
            enterprise=rel(enterprise.path) if body.edition == "enterprise" and enterprise else None,
            addons=addons,
            venv=venv,
        ),
        database=TomlDatabase(name=database),
    )
    return toml, project


def check(conn: sqlite3.Connection, body: NewProjectIn) -> NewProjectOut:
    toml, project = plan(conn, body)
    return NewProjectOut(id=0, name=project.name, toml_path=str(toml), created_folder=not toml.parent.exists())


def create(conn: sqlite3.Connection, body: NewProjectIn) -> NewProjectOut:
    toml, project = plan(conn, body)
    created = not toml.parent.exists()
    toml.parent.mkdir(parents=True, exist_ok=True)
    project_toml.write(project, toml)
    with conn:
        pid = conn.execute("INSERT INTO projects (toml_path) VALUES (?)", (str(toml),)).lastrowid
    if project.paths.venv:
        envs.adopt(toml)  # a shared environment stays as it is; the first start doesn't reinstall it
    return NewProjectOut(id=int(pid or 0), name=project.name, toml_path=str(toml), created_folder=created)
