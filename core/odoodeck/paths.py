"""Where OdooDeck keeps its own files."""

import os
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
