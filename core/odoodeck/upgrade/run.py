"""Running a smart upgrade (spec: Smart upgrade, steps 3-5).

snapshot (on by default) -> stop -> `odoo-bin -d <db> -u <modules> --stop-after-init` -> start -> new baseline.
Restart-only plans restart a running instance once; refresh-only plans only ask for a browser hard-refresh.
On failure the instance stays stopped, the baseline stays, and the error names the module, the log and the snapshot.
"""

import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from odoodeck import procs
from odoodeck.git import repos
from odoodeck.upgrade import RANK, Action, UpgradePlan, capture, set_pending, store_baseline
from odoodeck.upgrade.classify import strongest
from odoodeck.workspace import odoo_conf

Progress = Callable[[float, str], None]
TAIL = 40


class Choice(BaseModel):
    name: str
    action: Action


class UpgradeIn(BaseModel):
    modules: list[Choice] | None = Field(
        default=None, description="Modules to include with their action; leave out to follow the plan"
    )
    snapshot: bool = True
    test: bool = False


class UpgradeOut(BaseModel):
    database: str
    upgraded: list[str]
    restarted: bool
    refresh: list[str] = Field(description="Modules whose web assets changed: hard-refresh the browser")
    left_out: list[str] = Field(description="Modules kept for the next plan")
    snapshot_id: int | None
    log_path: str | None
    started: bool = Field(description="The instance was started again after the upgrade")


class UpgradeFailed(Exception):
    def __init__(self, title: str, detail: str, data: dict[str, object]) -> None:
        super().__init__(title)
        self.code, self.title, self.detail, self.data = "UPGRADE_FAILED", title, detail, data


@dataclass
class Hooks:
    """What the run needs from the rest of the core; the API wires real ones, tests fake them."""

    command: Callable[[Progress], tuple[list[str], Path]]  # odoo-bin -c odoo.conf, and its folder
    snapshot: Callable[[Progress], int]  # returns the snapshot id
    stop: Callable[[], bool]  # stops the instance and returns whether it was running
    start: Callable[[Progress], object]
    is_running: Callable[[], bool]
    runner: procs.Runner = procs.run_lines


def odoo_args(database: str, modules: list[str], test: bool, flag: str = "-u") -> list[str]:
    args = ["-d", database, flag, ",".join(modules), "--stop-after-init", "--no-http"]
    return [*args, "--test-enable"] if test else args


def choose(p: UpgradePlan, choices: list[Choice] | None) -> tuple[dict[str, Action], dict[str, Action]]:
    """(chosen action per module, modules left out with the plan's action). Only modules in the plan count."""
    planned = {m.name: m.action for m in p.modules}
    if choices is None:
        return dict(planned), {}
    chosen = {c.name: c.action for c in choices if c.name in planned}
    left: dict[str, Action] = {
        n: a for n, a in planned.items() if a != "nothing" and RANK[chosen.get(n, "nothing")] < RANK[a]
    }
    return chosen, left


WORD = re.compile(r"[\w.]+")


def failed_module(lines: list[str], modules: list[str], folders: dict[str, str]) -> str | None:
    """The upgraded module the error output names last: by its folder in a path, or by name."""
    start = next((i for i, line in enumerate(lines) if " ERROR " in line or " CRITICAL " in line), 0)
    found: str | None = None
    for line in lines[start:]:
        norm = line.replace("\\", "/")
        for name in modules:
            folder = folders.get(name, "").replace("\\", "/")
            if (folder and folder in norm) or f"/{name}/" in norm or name in WORD.findall(line):
                found = name
    return found


def odoo_pass(
    project_file: Path,
    database: str,
    modules: list[str],
    args: list[str],
    hooks: Hooks,
    snapshot: bool,
    progress: Progress,
    folders: dict[str, str],
    verb: str,
) -> tuple[int | None, Path, bool]:
    """Snapshot (optional) -> stop -> one `odoo-bin ... --stop-after-init` run -> start again if it was running.
    Returns (snapshot id, log path, started again). A failed run raises UpgradeFailed and leaves Odoo stopped."""
    snapshot_id: int | None = None
    if snapshot:
        progress(0.02, f"Snapshotting {database}")
        snapshot_id = hooks.snapshot(lambda f, m: progress(0.02 + f * 0.28, m))
    progress(0.3, "Stopping Odoo")
    was_running = hooks.stop()
    command, cwd = hooks.command(lambda f, m: progress(0.3 + f * 0.1, m))
    log_path = project_file.parent / odoo_conf.CONF_DIR / "logs" / "upgrade.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tail: list[str] = []
    progress(0.4, f"{verb.removesuffix('e')}ing {', '.join(modules)}")
    with log_path.open("w", encoding="utf-8") as log:

        def on_line(line: str) -> None:
            log.write(line + "\n")
            if not line.strip():
                return
            tail.append(line)
            del tail[:-400]
            text = line.split(": ", 1)[-1].strip()
            if text:
                progress(0.5, text[:160])

        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        code = hooks.runner([*command, *args], on_line, env=env, cwd=str(cwd))
    if code != 0:
        module = failed_module(tail, modules, folders)
        title = f"{verb} failed in {module}" if module else f"{verb} failed"
        raise UpgradeFailed(
            title,
            "\n".join(tail[-TAIL:]),
            {
                "database": database,
                "module": module,
                "modules": modules,
                "snapshot_id": snapshot_id,
                "log_path": str(log_path),
                "exit_code": code,
                "tail": tail[-TAIL:],
            },
        )
    started = False
    if was_running:
        progress(0.9, "Starting Odoo")
        hooks.start(lambda f, m: progress(0.9 + f * 0.1, m))
        started = True
    return snapshot_id, log_path, started


def execute(
    conn: sqlite3.Connection,
    project_id: int,
    project_file: Path,
    p: UpgradePlan,
    body: UpgradeIn,
    hooks: Hooks,
    progress: Progress,
) -> UpgradeOut:
    chosen, left_out = choose(p, body.modules)
    upgrade_mods = sorted(n for n, a in chosen.items() if a == "upgrade")
    restart_needed = strongest(list(chosen.values())) == "restart"
    refresh = sorted(n for n, a in chosen.items() if a == "refresh")
    # Recorded now, so edits made while Odoo runs show up in the next plan.
    captured = [c for _, top, _ in repos.repos(project_file) if (c := capture(top)) is not None]

    snapshot_id: int | None = None
    log_path: Path | None = None
    restarted = started = False
    if upgrade_mods:
        snapshot_id, log_path, started = odoo_pass(
            project_file,
            p.database,
            upgrade_mods,
            odoo_args(p.database, upgrade_mods, body.test),
            hooks,
            body.snapshot,
            progress,
            {m.name: m.path for m in p.modules},
            "Upgrade",
        )
    elif restart_needed and hooks.is_running():
        progress(0.2, "Restarting Odoo")
        hooks.stop()
        hooks.start(lambda f, m: progress(0.2 + f * 0.8, m))
        restarted = started = True

    for cap in captured:
        store_baseline(conn, project_id, p.database, cap)
    set_pending(conn, project_id, p.database, left_out)
    progress(1.0, "Upgrade done" if upgrade_mods else "Done")
    return UpgradeOut(
        database=p.database,
        upgraded=upgrade_mods,
        restarted=restarted,
        refresh=refresh,
        left_out=sorted(left_out),
        snapshot_id=snapshot_id,
        log_path=str(log_path) if log_path else None,
        started=started,
    )
