"""Apply a reviewed import plan: write project.toml files and register paths in state.db."""

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from odoodeck import credentials, envs, settings
from odoodeck.workspace import odoo_files, project_toml
from odoodeck.workspace.models import ApplyResult, ImportPlan


class UnknownProjects(ValueError):
    def __init__(self, ids: list[str]) -> None:
        super().__init__(f"Not in the plan: {', '.join(ids)}")
        self.ids = ids


def apply(
    plan: ImportPlan, conn: sqlite3.Connection, project_ids: Iterable[str] | None = None, overwrite: bool = False
) -> ApplyResult:
    """Write the selected projects (all when `project_ids` is None). Existing project.toml files are kept
    unless `overwrite`; unsupported projects are never written."""
    by_id = {p.id: p for p in plan.projects}
    wanted = list(by_id) if project_ids is None else list(dict.fromkeys(project_ids))
    unknown = [i for i in wanted if i not in by_id]
    if unknown:
        raise UnknownProjects(unknown)

    written: list[str] = []
    skipped: list[str] = []
    selected = []
    for pid in wanted:
        p = by_id[pid]
        if p.status == "unsupported":
            skipped.append(f"{pid}: unsupported Odoo version")
            continue
        selected.append(p)
        if p.already_imported and not overwrite:
            skipped.append(f"{pid}: project.toml already exists")
            continue
        project_toml.write(p.project, Path(p.toml_path))
        written.append(p.toml_path)

    for p in selected:
        if p.venv_path:
            envs.adopt(Path(p.toml_path))

    now = datetime.now(UTC).isoformat(timespec="seconds")
    versions = {v.id: v for v in plan.versions}
    used_versions = {p.version_id for p in selected if p.version_id}
    with conn:
        conn.execute(
            "INSERT INTO workspaces (root, last_opened) VALUES (?, ?) "
            "ON CONFLICT(root) DO UPDATE SET last_opened = excluded.last_opened",
            (plan.root, now),
        )
        for vid in sorted(used_versions):
            v = versions[vid]
            ent = next((p.project.paths.enterprise for p in selected if p.version_id == vid), None)
            ent_abs = None
            if ent:
                first = next(p for p in selected if p.version_id == vid and p.project.paths.enterprise)
                ent_abs = str(project_toml.resolve(Path(first.toml_path), ent))
            python = next((_python(plan, p.venv_path) for p in selected if p.version_id == vid and p.venv_path), None)
            conn.execute(
                "INSERT INTO versions (version, edition, source_path, enterprise_path, git_head, python) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(source_path) DO UPDATE SET version = excluded.version, "
                "edition = excluded.edition, enterprise_path = excluded.enterprise_path, "
                "git_head = excluded.git_head, python = excluded.python",
                (v.version, "enterprise" if ent_abs else "community", v.source_path, ent_abs, v.git_head, python),
            )
        for p in selected:
            server = p.project.server
            conn.execute(
                "INSERT INTO projects (toml_path, http_port, gevent_port) VALUES (?, ?, ?) "
                "ON CONFLICT(toml_path) DO UPDATE SET http_port = excluded.http_port, "
                "gevent_port = excluded.gevent_port",
                (
                    p.toml_path,
                    server.http_port if isinstance(server.http_port, int) else None,
                    server.gevent_port if isinstance(server.gevent_port, int) else None,
                ),
            )
    return ApplyResult(
        secrets_saved=_save_secrets(p.conf_path for p in selected if p.conf_path),
        written=written,
        skipped=skipped,
        registered_versions=len(used_versions),
        registered_projects=len(selected),
    )


def _python(plan: ImportPlan, venv_path: str | None) -> str | None:
    return next((v.python for v in plan.venvs if v.path == venv_path), None)


def _save_secrets(conf_paths: Iterable[str]) -> list[str]:
    """Copy db_password (per db_user) and admin_passwd from the imported confs into Credential Manager, when
    nothing is stored there yet. The confs themselves are left untouched."""
    saved: list[str] = []
    for conf_path in dict.fromkeys(conf_paths):
        conf = odoo_files.read_conf(Path(conf_path))
        if conf is None:
            continue
        user = conf.str_option("db_user")
        password = conf.str_option("db_password")
        if user and not settings.get(credentials.PG_USER):
            settings.put(credentials.PG_USER, user)
        user = user or credentials.default_pg_user()
        if password and credentials.pg_password(user) is None:
            credentials.set_pg_password(user, password)
            saved.append(f"postgres/{user}")
        master = conf.str_option("admin_passwd")
        if master and credentials.master_password() is None:
            credentials.set_master_password(master)
            saved.append("odoo-master")
    return saved
