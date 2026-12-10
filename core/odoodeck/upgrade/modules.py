"""The project's Modules tab (spec: project workspace, T-32): every module on the addons path with its state in
the project's database, and installing or upgrading chosen ones.

Install and upgrade share the smart upgrade's run: snapshot (on by default) -> stop -> `odoo-bin -i|-u <modules>
--stop-after-init` -> start again if it was running. Uninstall is left for later. Neither touches the smart
upgrade baseline: upgrading one module by hand doesn't mean every change since the baseline is in the database.
"""

import ast
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from odoodeck import db
from odoodeck.upgrade.run import Hooks, Progress, odoo_args, odoo_pass
from odoodeck.workspace import odoo_conf, project_toml
from odoodeck.workspace.odoo_conf import FolderKind

ModuleAction = Literal["install", "upgrade"]
FLAG: dict[ModuleAction, str] = {"install": "-i", "upgrade": "-u"}


class ModuleOut(BaseModel):
    name: str = Field(description="Technical name (the folder)")
    title: str = Field(description="The manifest's name")
    version: str | None = Field(description="The manifest's version")
    summary: str | None
    application: bool
    kind: FolderKind = Field(description="Which addons_path folder it comes from")
    path: str
    state: str | None = Field(
        description="ir_module_module.state (installed, uninstalled, to upgrade...); null when the database "
        "doesn't list it yet or can't be asked"
    )
    installed_version: str | None = Field(description="ir_module_module.latest_version")


class ModulesOut(BaseModel):
    database: str | None
    database_reachable: bool = Field(description="The module states come from the database")
    modules: list[ModuleOut]


class ModulesIn(BaseModel):
    modules: list[str] = Field(min_length=1, description="Technical names")
    snapshot: bool = True


class ModulesRunOut(BaseModel):
    database: str
    action: ModuleAction
    modules: list[str]
    snapshot_id: int | None
    log_path: str
    started: bool = Field(description="The instance was started again afterwards")


class ModulesError(Exception):
    def __init__(self, status: int, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.status, self.code, self.title, self.detail = status, code, title, detail


def _manifest(folder: Path) -> dict[str, object]:
    try:
        value = ast.literal_eval((folder / "__manifest__.py").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, SyntaxError, MemoryError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def on_path(project_file: Path) -> list[tuple[str, Path, FolderKind]]:
    """Every module on the project's addons path, the first folder winning like in Odoo."""
    project = project_toml.read(project_file)
    seen: set[str] = set()
    out: list[tuple[str, Path, FolderKind]] = []
    for root, kind in odoo_conf.addons_folders(project_file, project):
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.name not in seen and (child / "__manifest__.py").is_file():
                seen.add(child.name)
                out.append((child.name, child, kind))
    return out


def db_states(srv: db.Server, db_name: str) -> dict[str, tuple[str, str | None]] | None:
    """name -> (state, latest_version) from the database, or None when it cannot be asked."""
    try:
        with db.connect(srv, db_name) as pg:
            rows = pg.execute("SELECT name, state, latest_version FROM ir_module_module")
            return {r[0]: (r[1], r[2]) for r in rows}
    except Exception:  # noqa: BLE001 - any failure only means "unknown"
        return None


def listing(project_file: Path, states: dict[str, tuple[str, str | None]] | None) -> ModulesOut:
    out: list[ModuleOut] = []
    for name, folder, kind in on_path(project_file):
        m = _manifest(folder)
        state, installed = (states or {}).get(name, (None, None))
        out.append(
            ModuleOut(
                name=name,
                title=_text(m.get("name")) or name,
                version=_text(m.get("version")),
                summary=_text(m.get("summary")),
                application=m.get("application") is True,
                kind=kind,
                path=str(folder),
                state=state,
                installed_version=installed,
            )
        )
    return ModulesOut(
        database=project_toml.read(project_file).database.name,
        database_reachable=states is not None,
        modules=out,
    )


def check(project_file: Path, body: ModulesIn) -> tuple[str, dict[str, str]]:
    """(database, folder per module) for a run, or a ModulesError naming what is wrong."""
    database = project_toml.read(project_file).database.name
    if not database:
        raise ModulesError(409, "NO_DATABASE", "project.toml names no database", "Set one on the Database tab first.")
    folders = {name: str(folder) for name, folder, _ in on_path(project_file)}
    unknown = sorted(set(body.modules) - folders.keys())
    if unknown:
        raise ModulesError(
            422,
            "MODULE_NOT_FOUND",
            f"Not on the addons path: {', '.join(unknown)}",
            "Check the module name, or add its folder to the project's addons paths.",
        )
    return database, folders


def execute(
    project_file: Path, action: ModuleAction, body: ModulesIn, hooks: Hooks, progress: Progress
) -> ModulesRunOut:
    database, folders = check(project_file, body)
    names = sorted(set(body.modules))
    snapshot_id, log_path, started = odoo_pass(
        project_file,
        database,
        names,
        odoo_args(database, names, False, FLAG[action]),
        hooks,
        body.snapshot,
        progress,
        folders,
        action.capitalize(),
    )
    progress(1.0, f"{action.capitalize()} done")
    return ModulesRunOut(
        database=database,
        action=action,
        modules=names,
        snapshot_id=snapshot_id,
        log_path=str(log_path),
        started=started,
    )
