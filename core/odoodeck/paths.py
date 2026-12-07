"""Where OdooDeck keeps its own files."""

import os
import shutil
import sys
from pathlib import Path


def app_home() -> Path:
    """`%LOCALAPPDATA%\\OdooDeck`, or `ODOODECK_HOME` when set (tests, portable use)."""
    override = os.environ.get("ODOODECK_HOME")
    if override:
        home = Path(override)
    else:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        home = Path(base) / "OdooDeck"
    home.mkdir(parents=True, exist_ok=True)
    return home


def state_db() -> Path:
    return app_home() / "state.db"


def logs_dir() -> Path:
    path = app_home() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def uv_exe() -> str | None:
    """`ODOODECK_UV`, else the uv.exe shipped next to the built core (scripts/build-core.ps1), else PATH."""
    override = os.environ.get("ODOODECK_UV")
    if override:
        return override
    if getattr(sys, "frozen", False):
        shipped = Path(sys.executable).parent / "uv.exe"
        if shipped.is_file():
            return str(shipped)
    return shutil.which("uv")
