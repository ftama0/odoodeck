"""Change detection for running projects (spec: Smart upgrade, step 1).

Every few seconds, for each running project, a cheap signature of its addon repositories (HEAD plus
`git status --porcelain`) is compared with the last one; a difference publishes `upgrade.changes` so the project
screen asks for a fresh plan. Polling git is enough here and needs no file-system watcher dependency.
"""

import hashlib
import threading
from collections.abc import Callable
from pathlib import Path

from odoodeck import git
from odoodeck.events import EventBus
from odoodeck.git import repos

INTERVAL = 5.0


def signature(project_file: Path) -> str:
    digest = hashlib.sha1(usedforsecurity=False)
    for name, top, _ in repos.repos(project_file):
        digest.update(name.encode())
        digest.update((git.head(top) or "").encode())
        digest.update(git.run(["status", "--porcelain=v1", "-uall"], top).encode())
    return digest.hexdigest()


class ChangeWatcher:
    def __init__(self, bus: EventBus, running: Callable[[], list[tuple[int, Path]]], interval: float = INTERVAL):
        self._bus, self._running, self._interval = bus, running, interval
        self._last: dict[int, str] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="upgrade-watch", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def tick(self) -> list[int]:
        """Check once; returns the projects that changed since the last check (not the first sighting)."""
        changed: list[int] = []
        alive = set()
        for project_id, project_file in self._running():
            alive.add(project_id)
            try:
                sig = signature(project_file)
            except (git.GitError, OSError, ValueError):
                continue
            before = self._last.get(project_id)
            self._last[project_id] = sig
            if before is not None and before != sig:
                changed.append(project_id)
                self._bus.publish("upgrade.changes", {"project_id": project_id})
        for gone in set(self._last) - alive:
            del self._last[gone]
        return changed

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self.tick()
