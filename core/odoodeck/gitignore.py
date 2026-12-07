"""Ask once per repo before adding `.odoodeck/` to its .gitignore (spec: Technical decisions)."""

import shutil
import subprocess
from pathlib import Path
from typing import Literal

from odoodeck import procs, settings

ENTRY = ".odoodeck/"
Decision = Literal["add", "skip"]


def repo_root(folder: Path) -> Path | None:
    for candidate in (folder, *folder.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _key(root: Path) -> str:
    return f"gitignore:{str(root.resolve()).lower()}"


def ignored(root: Path, folder: Path) -> bool:
    git = shutil.which("git")
    if not git:
        return False
    probe = (folder / ".odoodeck" / "odoo.conf").resolve()
    done = subprocess.run(
        [git, "-C", str(root), "check-ignore", "-q", str(probe)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=procs.NO_WINDOW,
    )
    return done.returncode == 0


def needs_decision(project_dir: Path) -> Path | None:
    """The repo that still needs an answer, or None (not a repo, already ignored, or already answered)."""
    root = repo_root(project_dir)
    if root is None or settings.get(_key(root)) or ignored(root, project_dir):
        return None
    return root


def decide(project_dir: Path, decision: Decision) -> None:
    root = repo_root(project_dir)
    if root is None:
        return
    if decision == "add" and not ignored(root, project_dir):
        gitignore = root / ".gitignore"
        text = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
        if ENTRY not in text.splitlines():
            prefix = "" if not text or text.endswith("\n") else "\n"
            gitignore.write_text(f"{text}{prefix}# OdooDeck: generated odoo.conf (with secrets) and logs\n{ENTRY}\n")
    settings.put(_key(root), decision)
