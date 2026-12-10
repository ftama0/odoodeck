"""The project's Configuration tab (spec: project workspace, T-34): read and change project.toml with validation,
and preview the odoo.conf and command line a start would use, secrets masked.

A change rewrites project.toml (comments in it are not kept). It applies on the next start; a running
instance keeps its settings until it restarts.
"""

import re
import sqlite3
from pathlib import Path

from pydantic import BaseModel, Field

from odoodeck.runner import demo_flag
from odoodeck.workspace import odoo_conf, project_toml
from odoodeck.workspace.models import Port, ProjectToml, TomlDatabase, TomlServer

DEV_FLAGS = ("all", "reload", "qweb", "xml", "werkzeug", "assets", "pdb", "ipdb", "pudb", "wdb")
# Keys project.toml sets in its own fields, and keys OdooDeck writes itself.
OWN_FIELDS = {
    "addons_path": "the addons paths",
    "http_port": "the HTTP port",
    "gevent_port": "the gevent port",
    "workers": "workers",
    "db_name": "the database",
    "dbfilter": "the database filter",
    "data_dir": "paths.data_dir",
    "dev_mode": "the dev flags",
}
OPTION_KEY = re.compile(r"^[a-z][a-z0-9_]*$")
DB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
AUTO_PORT = "auto (assigned at start)"


class ConfigPatch(BaseModel):
    """Only the parts sent change."""

    database: TomlDatabase | None = None
    server: TomlServer | None = None
    addons: list[str] | None = Field(default=None, description="The project's addons folders, in order")
    options: dict[str, str] | None = Field(default=None, description="Replaces every extra odoo.conf option")


class ConfigOut(BaseModel):
    project: ProjectToml
    toml_path: str
    addons_resolved: list[str] = Field(description="The addons entries as absolute paths, in the same order")
    conf_preview: str = Field(description="The odoo.conf a start would write, secrets masked")
    command_flags: list[str] = Field(description="Flags the start adds after -c odoo.conf")
    running: bool = Field(description="An instance runs; changes apply after a restart")


class ConfigError(Exception):
    def __init__(self, field: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.field, self.title, self.detail = "CONFIG_INVALID", field, title, detail


def _check_port(field: str, value: Port) -> None:
    if value != "auto" and not 1024 <= value <= 65535:
        raise ConfigError(field, f"{value} is not a usable port", 'Use a port from 1024 to 65535, or "auto".')


def _one_line(field: str, value: str) -> None:
    if "\n" in value or "\r" in value:
        raise ConfigError(field, "Values must fit on one line")


def apply(project_file: Path, current: ProjectToml, patch: ConfigPatch) -> ProjectToml:
    """The project with the patch applied, or a ConfigError naming the first problem."""
    data = current.model_copy(deep=True)
    if patch.database is not None:
        db = patch.database
        name = (db.name or "").strip() or None
        if name and not DB_NAME.match(name):
            raise ConfigError(
                "database.name", f"{name!r} is not a valid database name", "Use letters, digits, '_', '.' and '-'."
            )
        db_filter = (db.filter or "").strip() or None
        if db_filter:
            _one_line("database.filter", db_filter)
            try:
                re.compile(db_filter.replace("%d", "x").replace("%h", "x"))
            except re.error as exc:
                raise ConfigError("database.filter", "The database filter is not a valid pattern", str(exc)) from exc
        data.database = TomlDatabase(name=name, filter=db_filter)
    if patch.server is not None:
        srv = patch.server
        _check_port("server.http_port", srv.http_port)
        _check_port("server.gevent_port", srv.gevent_port)
        if srv.http_port != "auto" and srv.http_port == srv.gevent_port:
            raise ConfigError("server.gevent_port", "The HTTP and gevent ports must differ")
        if not 0 <= srv.workers <= 64:
            raise ConfigError("server.workers", "Workers must be from 0 to 64", "0 runs Odoo in one process.")
        unknown = [f for f in srv.dev if f not in DEV_FLAGS]
        if unknown:
            raise ConfigError(
                "server.dev", f"Unknown dev flag: {', '.join(unknown)}", f"Known: {', '.join(DEV_FLAGS)}."
            )
        dev = list(dict.fromkeys(srv.dev))
        data.server = TomlServer(http_port=srv.http_port, gevent_port=srv.gevent_port, workers=srv.workers, dev=dev)
    if patch.addons is not None:
        entries: list[str] = []
        for raw in patch.addons:
            value = raw.strip()
            if not value:
                continue
            folder = project_toml.resolve(project_file, value)
            if not folder.is_dir():
                raise ConfigError(
                    "addons", f"Folder not found: {folder}", "Odoo refuses an addons path that is missing."
                )
            entry = project_toml.rel_or_abs(folder, project_file.parent)
            if entry not in entries:
                entries.append(entry)
        data.paths.addons = entries
    if patch.options is not None:
        options: dict[str, str] = {}
        for key, value in patch.options.items():
            key = key.strip()
            if not OPTION_KEY.match(key):
                raise ConfigError("options", f"{key!r} is not an odoo.conf option name")
            if key in odoo_conf.SECRETS:
                raise ConfigError(
                    "options",
                    f"{key} is a secret",
                    "Secrets never go in project.toml; save them with odoodeck credentials.",
                )
            if key in odoo_conf.DROPPED:
                raise ConfigError("options", f"OdooDeck sets {key} itself", "The log is read from Odoo's output.")
            if key in OWN_FIELDS:
                raise ConfigError("options", f"{key} has its own field", f"Set {OWN_FIELDS[key]} instead.")
            _one_line("options", value)
            options[key] = value.strip()
        data.options = options
    return ProjectToml.model_validate(data.model_dump(by_alias=True))


def _stored_ports(conn: sqlite3.Connection, project_id: int) -> tuple[int | None, int | None]:
    row = conn.execute("SELECT http_port, gevent_port FROM projects WHERE id = ?", (project_id,)).fetchone()
    return (row["http_port"], row["gevent_port"]) if row else (None, None)


def describe(
    conn: sqlite3.Connection, project_id: int, project_file: Path, project: ProjectToml, running: bool
) -> ConfigOut:
    """The configuration and its preview. Ports: a fixed one as set, an auto one as last assigned."""
    stored_http, stored_gevent = _stored_ports(conn, project_id)
    http = project.server.http_port if project.server.http_port != "auto" else stored_http
    gevent = project.server.gevent_port if project.server.gevent_port != "auto" else stored_gevent
    conf = odoo_conf.build(project_file, project, http or 0, gevent or 0)
    if not http:
        conf.options["http_port"] = AUTO_PORT
    if not gevent:
        conf.options["gevent_port"] = AUTO_PORT
    major = int(project.odoo_version.split(".")[0]) if project.odoo_version[:2].isdigit() else 0
    flags = [demo_flag(major)]
    if project.server.dev:
        flags.append(f"--dev={','.join(project.server.dev)}")
    return ConfigOut(
        project=project,
        toml_path=str(project_file),
        addons_resolved=[str(project_toml.resolve(project_file, a)) for a in project.paths.addons],
        conf_preview=conf.text(masked=True),
        command_flags=flags,
        running=running,
    )


def save(project_file: Path, project: ProjectToml) -> None:
    project_toml.write(project, project_file)
