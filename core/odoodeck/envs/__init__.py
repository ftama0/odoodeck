"""Python environments for projects (spec: Environments).

A uv-managed Python in OdooDeck's own folder, a venv, and `uv pip install` on Odoo's requirements, each addon
repo's requirements and the Windows override files shipped in `windows/`.
"""

import hashlib
import json
import os
import shutil
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from odoodeck import paths, procs
from odoodeck.workspace import odoo_files, project_toml
from odoodeck.workspace.models import ProjectToml

# The Python each series was proven with (spec: Spike results). Newer series use the last one.
PYTHON_FOR_SERIES = {16: "3.10", 17: "3.11", 18: "3.12", 19: "3.12"}
DEFAULT_PYTHON = "3.12"
STAMP = "odoodeck-requirements.json"
WINDOWS = Path(__file__).parent / "windows"

EnvState = Literal["missing", "outdated", "ready"]
Progress = Callable[[float, str], None]


class EnvError(Exception):
    def __init__(self, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.title, self.detail = code, title, detail


@dataclass
class EnvPlan:
    project_file: Path
    project: ProjectToml
    odoo: Path
    venv: Path
    venv_in_toml: bool
    python: str
    min_python: tuple[int, int] | None
    requirements: list[Path] = field(default_factory=list)
    overrides: Path | None = None
    extras: list[str] = field(default_factory=list)

    @property
    def venv_python(self) -> Path:
        return self.venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

    def requirements_hash(self) -> str:
        digest = hashlib.sha256()
        for path in [*self.requirements, *([self.overrides] if self.overrides else [])]:
            digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
        digest.update("\n".join(self.extras).encode())
        return digest.hexdigest()


@dataclass
class SyncResult:
    venv: str
    python: str
    created: bool
    requirements: list[str]


def plan(project_file: Path) -> EnvPlan:
    """What a sync would do, read from project.toml and the files it points to."""
    project = project_toml.read(project_file)
    odoo = project_toml.resolve(project_file, project.paths.odoo)
    release = odoo_files.read_release(odoo / "odoo" / "release.py")
    if release is None:
        raise EnvError("ODOO_SOURCE_MISSING", "The Odoo source folder was not found", str(odoo))
    venv_value = project.paths.venv
    venv = project_toml.resolve(project_file, venv_value) if venv_value else project_file.parent / ".venv"
    series = f"{release.major}.0"

    requirements = [odoo / "requirements.txt"]
    for addon in project.paths.addons:
        requirements.append(project_toml.resolve(project_file, addon) / "requirements.txt")
    unique = list(dict.fromkeys(p for p in requirements if p.is_file()))

    overrides = WINDOWS / f"{series}-overrides.txt"
    extra = WINDOWS / f"{series}-extra.txt"
    return EnvPlan(
        project_file=project_file,
        project=project,
        odoo=odoo,
        venv=venv,
        venv_in_toml=venv_value is not None,
        python=PYTHON_FOR_SERIES.get(release.major, DEFAULT_PYTHON),
        min_python=release.min_python,
        requirements=unique,
        overrides=overrides if overrides.is_file() else None,
        extras=_lines(extra) if extra.is_file() else [],
    )


def status(project_file: Path) -> EnvState:
    """missing: no venv; outdated: requirements changed since the last sync (or never synced here); ready."""
    try:
        p = plan(project_file)
    except (EnvError, OSError, ValueError):
        return "missing"
    if not (p.venv / "pyvenv.cfg").is_file():
        return "missing"
    stamp = _read_stamp(p.venv)
    return "ready" if stamp.get("hash") == p.requirements_hash() else "outdated"


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def sync(
    project_file: Path, progress: Progress, recreate: bool = False, runner: procs.Runner = procs.run_lines
) -> SyncResult:
    """Create the venv when missing (or when `recreate`), then install every requirement into it."""
    p = plan(project_file)
    with _locks_guard:
        lock = _locks.setdefault(str(p.venv).lower(), threading.Lock())
    if not lock.acquire(blocking=False):
        raise EnvError("SYNC_RUNNING", "This environment is already being synced", str(p.venv))
    try:
        return _sync(p, progress, recreate, runner)
    finally:
        lock.release()


def _sync(p: EnvPlan, progress: Progress, recreate: bool, runner: procs.Runner) -> SyncResult:
    uv = uv_exe()
    env = uv_env()
    log: list[str] = []

    def run(args: list[str], step: float) -> None:
        def on_line(line: str) -> None:
            if line.strip():
                log.append(line.strip())
                progress(step, line.strip())

        code = runner([uv, *args], on_line, env=env)
        if code != 0:
            raise EnvError("UV_FAILED", f"uv {args[0]} {args[1]} failed", "\n".join(log[-8:]) or f"exit code {code}")

    exists = (p.venv / "pyvenv.cfg").is_file()
    if exists:
        current = odoo_files.read_venv_python(p.venv / "pyvenv.cfg")
        version = odoo_files.python_tuple(current)
        too_old = bool(version and p.min_python and version < p.min_python)
        if too_old and not recreate:
            raise EnvError(
                "VENV_PYTHON_TOO_OLD",
                f"The environment has Python {current}; Odoo {p.project.odoo_version} needs a newer one",
                "Recreate the environment to replace it.",
            )
        if recreate:
            progress(0.05, f"Removing {p.venv}")
            shutil.rmtree(p.venv)
            exists = False
    elif p.venv.exists() and any(p.venv.iterdir()):
        raise EnvError("VENV_NOT_EMPTY", "The environment folder exists but is not a Python environment", str(p.venv))

    created = not exists
    if created:
        progress(0.1, f"Installing Python {p.python}")
        run(["python", "install", p.python], 0.1)
        progress(0.25, f"Creating {p.venv}")
        run(["venv", "--python", p.python, str(p.venv)], 0.25)

    install = ["pip", "install", "--python", str(p.venv_python)]
    for req in p.requirements:
        install += ["-r", str(req)]
    if p.overrides:
        install += ["--overrides", str(p.overrides)]
    install += p.extras
    progress(0.4, "Installing requirements")
    run(install, 0.6)

    _write_stamp(p)
    if not p.venv_in_toml:
        p.project.paths.venv = ".venv"
        project_toml.write(p.project, p.project_file)
    return SyncResult(
        venv=str(p.venv),
        python=odoo_files.read_venv_python(p.venv / "pyvenv.cfg") or p.python,
        created=created,
        requirements=[str(r) for r in p.requirements],
    )


def uv_exe() -> str:
    uv = paths.uv_exe()
    if not uv:
        raise EnvError("UV_MISSING", "uv was not found", "It should ship with OdooDeck; reinstall OdooDeck.")
    return uv


def uv_env() -> dict[str, str]:
    """uv with its Pythons kept in OdooDeck's folder, never a system Python."""
    env = dict(os.environ)
    env["UV_PYTHON_INSTALL_DIR"] = str(paths.app_home() / "python")
    env["UV_PYTHON_PREFERENCE"] = "only-managed"
    env["UV_NO_PROGRESS"] = "1"
    return env


def _lines(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]


def adopt(project_file: Path) -> bool:
    """Take an imported venv as it is: record its requirements as synced, so the first start doesn't reinstall
    pinned versions into an environment that already runs Odoo. Later requirement changes still mark it
    outdated. False when there is no venv yet or OdooDeck has synced it before."""
    try:
        p = plan(project_file)
    except (EnvError, OSError, ValueError):
        return False
    if not (p.venv / "pyvenv.cfg").is_file() or (p.venv / STAMP).is_file():
        return False
    _write_stamp(p, adopted=True)
    return True


def _write_stamp(p: EnvPlan, adopted: bool = False) -> None:
    stamp: dict[str, object] = {"hash": p.requirements_hash(), "requirements": [str(r) for r in p.requirements]}
    if adopted:
        stamp["adopted"] = True
    (p.venv / STAMP).write_text(json.dumps(stamp, indent=2), encoding="utf-8")


def _read_stamp(venv: Path) -> dict[str, object]:
    try:
        data = json.loads((venv / STAMP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
