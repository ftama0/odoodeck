"""Smart upgrade plan (spec: Smart upgrade).

The baseline is, per project, database and addon repository, the commit at the last successful upgrade plus the
content hash of every file that was uncommitted then. Changed files are the baseline commit against the working
tree, untracked files included; each maps to its module (nearest parent folder with __manifest__.py, directly in
an addons folder of the project) and the strongest action among its files wins.
"""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field

from odoodeck import db, git
from odoodeck.git import repos
from odoodeck.upgrade.classify import RANK, Action, Status, classify, manifest_files, strongest

__all__ = ["RANK", "Action", "ModulePlan", "UpgradeError", "UpgradePlan", "plan", "save_baseline"]
from odoodeck.workspace import project_toml

SCHEMA = """
CREATE TABLE IF NOT EXISTS upgrade_baseline_files (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    db_name TEXT NOT NULL, repo_path TEXT NOT NULL, path TEXT NOT NULL, blob TEXT NOT NULL,
    PRIMARY KEY (project_id, db_name, repo_path, path)
);
CREATE TABLE IF NOT EXISTS upgrade_pending (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    db_name TEXT NOT NULL, module TEXT NOT NULL, action TEXT NOT NULL,
    PRIMARY KEY (project_id, db_name, module)
);
"""
DELETED = "-"


class UpgradeError(Exception):
    def __init__(self, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.title, self.detail = code, title, detail


class FileChange(BaseModel):
    path: str = Field(description="Relative to the module folder")
    status: Status
    action: Action
    reason: str


class ModulePlan(BaseModel):
    name: str
    repo: str
    path: str
    action: Action = Field(description="The strongest action among its files (or nothing when not installed)")
    installed: bool | None = Field(description="None when the database could not be asked")
    files: list[FileChange]


class RepoBaseline(BaseModel):
    name: str
    path: str
    baseline: str | None
    head: str | None
    since: str | None = Field(default=None, description="When this baseline was recorded")
    started_now: bool = Field(default=False, description="No baseline existed; tracking starts from this plan")
    baseline_missing: bool = Field(default=False, description="The baseline commit is gone; compared with HEAD")


class UpgradePlan(BaseModel):
    project_id: int
    database: str
    repos: list[RepoBaseline]
    modules: list[ModulePlan]
    counts: dict[str, int] = Field(description="Modules per action")
    total_modules: int = Field(description="Modules on the project's addons path")


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(upgrade_baselines)")}
    if "recorded_at" not in cols:
        conn.execute("ALTER TABLE upgrade_baselines ADD COLUMN recorded_at TEXT")
        conn.commit()


def _key(top: Path) -> str:
    return str(top.resolve())


def _dirty(top: Path) -> list[str]:
    """Repo-relative paths that differ from HEAD in the working tree, untracked ones included."""
    tracked = git.run(["diff", "--name-only", "--no-renames", "-z", "HEAD"], top) if git.head(top) else ""
    untracked = git.run(["ls-files", "--others", "--exclude-standard", "-z"], top)
    names = [n for n in (tracked + "\0" + untracked).split("\0") if n.strip()]
    return list(dict.fromkeys(n.strip("\n") for n in names))


def _hashes(top: Path, paths: list[str]) -> dict[str, str]:
    present = [p for p in paths if (top / p).is_file()]
    out = {p: DELETED for p in paths if p not in present}
    for i in range(0, len(present), 200):
        chunk = present[i : i + 200]
        blobs = git.out(["hash-object", "--", *chunk], top).splitlines()
        out.update(zip(chunk, blobs, strict=True))
    return out


class Captured(BaseModel):
    """A repository's state to record as the baseline once an upgrade succeeds."""

    repo_path: str
    head: str
    dirty: dict[str, str]


def capture(top: Path) -> Captured | None:
    head = git.head(top)
    return None if head is None else Captured(repo_path=_key(top), head=head, dirty=_hashes(top, _dirty(top)))


def store_baseline(conn: sqlite3.Connection, project_id: int, db_name: str, cap: Captured) -> None:
    ensure_schema(conn)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    key = cap.repo_path
    with conn:
        conn.execute(
            "INSERT INTO upgrade_baselines (project_id, db_name, repo_path, commit_sha, recorded_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(project_id, db_name, repo_path) DO UPDATE SET "
            "commit_sha = excluded.commit_sha, recorded_at = excluded.recorded_at",
            (project_id, db_name, key, cap.head, now),
        )
        conn.execute(
            "DELETE FROM upgrade_baseline_files WHERE project_id = ? AND db_name = ? AND repo_path = ?",
            (project_id, db_name, key),
        )
        conn.executemany(
            "INSERT INTO upgrade_baseline_files (project_id, db_name, repo_path, path, blob) VALUES (?, ?, ?, ?, ?)",
            [(project_id, db_name, key, p, b) for p, b in cap.dirty.items()],
        )


def save_baseline(conn: sqlite3.Connection, project_id: int, db_name: str, top: Path) -> None:
    cap = capture(top)
    if cap is not None:
        store_baseline(conn, project_id, db_name, cap)


def pending(conn: sqlite3.Connection, project_id: int, db_name: str) -> dict[str, Action]:
    """Modules left out of an earlier upgrade, with the action the plan had for them."""
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT module, action FROM upgrade_pending WHERE project_id = ? AND db_name = ?", (project_id, db_name)
    )
    return {r["module"]: r["action"] for r in rows}


def set_pending(conn: sqlite3.Connection, project_id: int, db_name: str, modules: dict[str, Action]) -> None:
    ensure_schema(conn)
    with conn:
        conn.execute("DELETE FROM upgrade_pending WHERE project_id = ? AND db_name = ?", (project_id, db_name))
        conn.executemany(
            "INSERT INTO upgrade_pending (project_id, db_name, module, action) VALUES (?, ?, ?, ?)",
            [(project_id, db_name, m, a) for m, a in modules.items()],
        )


def addon_roots(project_file: Path) -> list[Path]:
    project = project_toml.read(project_file)
    return [project_toml.resolve(project_file, a).resolve() for a in project.paths.addons]


def module_folders(roots: list[Path]) -> dict[str, Path]:
    """Every module on the project's addons path, by name (the first folder wins, like Odoo)."""
    out: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.name not in out and (child / "__manifest__.py").is_file():
                out[child.name] = child
    return out


def _baseline(conn: sqlite3.Connection, project_id: int, db_name: str, top: Path) -> tuple[str, str | None] | None:
    row = conn.execute(
        "SELECT commit_sha, recorded_at FROM upgrade_baselines WHERE project_id = ? AND db_name = ? AND repo_path = ?",
        (project_id, db_name, _key(top)),
    ).fetchone()
    return (row["commit_sha"], row["recorded_at"]) if row else None


def _baseline_files(conn: sqlite3.Connection, project_id: int, db_name: str, top: Path) -> dict[str, str]:
    rows = conn.execute(
        "SELECT path, blob FROM upgrade_baseline_files WHERE project_id = ? AND db_name = ? AND repo_path = ?",
        (project_id, db_name, _key(top)),
    )
    return {r["path"]: r["blob"] for r in rows}


def _has_commit(top: Path, sha: str) -> bool:
    try:
        git.run(["cat-file", "-e", f"{sha}^{{commit}}"], top)
        return True
    except git.GitError:
        return False


def changed_files(top: Path, base: str) -> dict[str, Status]:
    """Repo-relative paths that differ between commit `base` and the working tree, untracked files included."""
    out: dict[str, Status] = {}
    raw = git.run(["diff", "--name-status", "--no-renames", "-z", base], top)
    fields = [f for f in raw.split("\0") if f != ""]
    for code, path in zip(fields[0::2], fields[1::2], strict=False):
        status: Status = "added" if code.startswith("A") else "deleted" if code.startswith("D") else "modified"
        out[path.strip("\n")] = status
    for path in git.run(["ls-files", "--others", "--exclude-standard", "-z"], top).split("\0"):
        if path.strip():
            out.setdefault(path.strip("\n"), "added")
    return out


def _old_text(top: Path, base: str, path: str) -> str | None:
    try:
        return git.run(["show", f"{base}:{path}"], top)
    except git.GitError:
        return None


def _module_of(top: Path, path: str, roots: list[Path], cache: dict[Path, bool]) -> Path | None:
    """The module folder holding `path`: a folder with __manifest__.py directly inside an addons folder."""
    parent = (top / path).parent
    while True:
        for root in roots:
            if parent.parent == root:
                if parent not in cache:
                    cache[parent] = (parent / "__manifest__.py").is_file()
                return parent if cache[parent] else None
        if parent == top or parent.parent == parent:
            return None
        parent = parent.parent


def installed_modules(srv: db.Server, db_name: str) -> set[str] | None:
    """Installed modules of the database, or None when it cannot be asked."""
    try:
        with db.connect(srv, db_name) as pg:
            rows = pg.execute("SELECT name FROM ir_module_module WHERE state IN ('installed', 'to upgrade')")
            return {r[0] for r in rows}
    except (db.DbError, Exception):  # noqa: BLE001 - any failure only means "unknown"
        return None


def plan(
    conn: sqlite3.Connection,
    project_id: int,
    project_file: Path,
    installed: set[str] | None = None,
) -> UpgradePlan:
    """The plan for the project's database. A repository with no baseline yet starts one now."""
    ensure_schema(conn)
    project = project_toml.read(project_file)
    db_name = project.database.name
    if not db_name:
        raise UpgradeError("NO_DATABASE", "project.toml names no database", "Set one on the Database tab first.")

    baselines: list[RepoBaseline] = []
    modules: dict[Path, ModulePlan] = {}
    for name, top, folders in repos.repos(project_file):
        head = git.head(top)
        found = _baseline(conn, project_id, db_name, top)
        if found is None:
            save_baseline(conn, project_id, db_name, top)
            found = _baseline(conn, project_id, db_name, top)
            baselines.append(
                RepoBaseline(
                    name=name, path=str(top), baseline=head, head=head, since=found and found[1], started_now=True
                )
            )
            continue
        base, since = found
        missing = not _has_commit(top, base)
        baselines.append(
            RepoBaseline(name=name, path=str(top), baseline=base, head=head, since=since, baseline_missing=missing)
        )
        if missing:
            if head is None:
                continue
            base = head
        known = _baseline_files(conn, project_id, db_name, top)
        changes = changed_files(top, base)
        if known:
            now = _hashes(top, [p for p in changes if p in known])
            changes = {p: s for p, s in changes.items() if known.get(p) is None or now.get(p) != known[p]}
        roots = [Path(f).resolve() for f in folders]
        cache: dict[Path, bool] = {}
        listed: dict[Path, set[str]] = {}
        for path, status in sorted(changes.items()):
            module = _module_of(top.resolve(), path, roots, cache)
            if module is None:
                continue
            if module not in listed:
                listed[module] = manifest_files(
                    (module / "__manifest__.py").read_text(encoding="utf-8", errors="replace")
                )
            rel = PurePosixPath((top.resolve() / path).relative_to(module).as_posix())
            old = new = None
            if rel.suffix == ".py" and status == "modified":
                old = _old_text(top, base, path)
                target = top / path
                new = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None
            action, reason = classify(str(rel), status, listed[module], old, new)
            entry = modules.setdefault(
                module,
                ModulePlan(name=module.name, repo=name, path=str(module), action="nothing", installed=None, files=[]),
            )
            entry.files.append(FileChange(path=str(rel), status=status, action=action, reason=reason))

    available = module_folders(addon_roots(project_file))
    by_name = {m.name: m for m in modules.values()}
    for name, action in pending(conn, project_id, db_name).items():
        folder = available.get(name)
        if folder is None:
            continue
        reason = "left out of the last upgrade"
        item = by_name.get(name)
        if item is None:
            item = ModulePlan(name=name, repo="", path=str(folder), action="nothing", installed=None, files=[])
            modules[folder.resolve()] = item
        item.files.append(FileChange(path="", status="modified", action=action, reason=reason))

    out: list[ModulePlan] = []
    for m in modules.values():
        m.action = strongest([f.action for f in m.files])
        if installed is not None:
            m.installed = m.name in installed
            if not m.installed:
                m.action = "nothing"
        out.append(m)
    out.sort(key=lambda m: (-RANK[m.action], m.name))
    counts: dict[str, int] = {str(a): sum(1 for m in out if m.action == a) for a in RANK}
    return UpgradePlan(
        project_id=project_id,
        database=db_name,
        repos=baselines,
        modules=out,
        counts=counts,
        total_modules=len(available),
    )
