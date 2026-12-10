"""Odoo source trees shared by projects (spec: Core modules, Versions).

Remote list from `git ls-remote`, shallow single-branch clones, commits-behind checks and fast-forward updates.
"""

import re
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from odoodeck import envs, git, settings
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import Edition

ODOO_URL = "https://github.com/odoo/odoo.git"
ENTERPRISE_URL = "https://github.com/odoo/enterprise.git"
# Settings that point at a mirror instead (tests use local repositories).
ODOO_REMOTE = "odoo_remote"
ENTERPRISE_REMOTE = "enterprise_remote"
MIN_MAJOR = 16
SERIES = re.compile(r"^(\d+)\.0$")

Progress = Callable[[float, str], None]
TreeKind = Literal["community", "enterprise"]


class VersionError(Exception):
    def __init__(self, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.title, self.detail = code, title, detail


_busy: set[str] = set()
_busy_lock = threading.Lock()


@contextmanager
def busy(version: str) -> Iterator[None]:
    """One download or update per series at a time."""
    with _busy_lock:
        if version in _busy:
            raise VersionError("VERSION_BUSY", f"{version} is already being downloaded or updated")
        _busy.add(version)
    try:
        yield
    finally:
        with _busy_lock:
            _busy.discard(version)


def urls(conn: sqlite3.Connection | None = None) -> tuple[str, str]:
    return settings.get(ODOO_REMOTE, conn) or ODOO_URL, settings.get(ENTERPRISE_REMOTE, conn) or ENTERPRISE_URL


def major(version: str) -> int | None:
    m = SERIES.match(version)
    return int(m.group(1)) if m else None


def supported(names: list[str]) -> list[str]:
    """Stable series branches (`18.0`), 16.0 and later, newest first."""
    found = {n for n in names if (major(n) or 0) >= MIN_MAJOR}
    return sorted(found, key=lambda n: major(n) or 0, reverse=True)


class TreeOut(BaseModel):
    kind: TreeKind
    path: str
    exists: bool
    is_git: bool = Field(description="The folder is the top of its own git repository")
    branch: str | None = None
    head: str | None = None
    shallow: bool = False
    behind: int | None = Field(default=None, description="Commits behind origin at the last check; None until checked")
    checked_at: str | None = None
    error_code: str | None = None
    error: str | None = None


class VersionOut(BaseModel):
    id: int
    version: str
    edition: Edition
    python: str
    projects: int = Field(description="Registered projects whose project.toml points at this source")
    trees: list[TreeOut]
    venvs: list[str] = Field(default_factory=list, description="Python environments its projects use, most used first")
    projects_root: str = Field(description="Where a new project of this version goes by default")


def _same(a: Path, b: Path) -> bool:
    return str(a.resolve()).lower() == str(b.resolve()).lower()


@dataclass
class _Use:
    source: Path
    folder: Path
    venv: Path | None
    series: str


def _project_sources(conn: sqlite3.Connection) -> list[_Use]:
    found: list[_Use] = []
    for row in conn.execute("SELECT toml_path FROM projects"):
        toml = Path(row["toml_path"])
        try:
            project = project_toml.read(toml)
        except (OSError, ValueError, ValidationError):
            continue
        venv = project_toml.resolve(toml, project.paths.venv) if project.paths.venv else None
        found.append(_Use(project_toml.resolve(toml, project.paths.odoo), toml.parent, venv, project.odoo_version))
    return found


def _most_used(paths: list[Path]) -> list[str]:
    counts = Counter(str(p) for p in paths)
    return [p for p, _ in counts.most_common()]


def _tree(conn: sqlite3.Connection, kind: TreeKind, path: Path) -> TreeOut:
    t = TreeOut(kind=kind, path=str(path), exists=path.is_dir(), is_git=False)
    if t.exists and git.is_root(path):
        t.is_git, t.branch, t.head, t.shallow = True, git.branch(path), git.head(path), git.is_shallow(path)
    row = conn.execute("SELECT * FROM version_checks WHERE path = ?", (str(path),)).fetchone()
    if row:
        t.behind, t.checked_at = row["behind"], row["checked_at"]
        t.error_code, t.error = row["error_code"], row["error"]
    return t


def _trees(row: sqlite3.Row) -> list[tuple[TreeKind, Path]]:
    trees: list[tuple[TreeKind, Path]] = [("community", Path(row["source_path"]))]
    if row["enterprise_path"]:
        trees.append(("enterprise", Path(row["enterprise_path"])))
    return trees


def list_versions(conn: sqlite3.Connection) -> list[VersionOut]:
    sources = _project_sources(conn)
    out: list[VersionOut] = []
    for row in conn.execute("SELECT * FROM versions"):
        source = Path(row["source_path"])
        uses = [u for u in sources if _same(u.source, source)]
        # No project on this source yet: take the defaults from projects of the same series.
        near = uses or [u for u in sources if u.series == row["version"]]
        roots = _most_used([u.folder.parent for u in near])
        out.append(
            VersionOut(
                id=row["id"],
                version=row["version"],
                edition=row["edition"],
                python=row["python"] or envs.PYTHON_FOR_SERIES.get(major(row["version"]) or 0, envs.DEFAULT_PYTHON),
                projects=len(uses),
                trees=[_tree(conn, kind, path) for kind, path in _trees(row)],
                venvs=[v for v in _most_used([u.venv for u in near if u.venv]) if (Path(v) / "pyvenv.cfg").is_file()],
                projects_root=roots[0] if roots else str(source.parent / "projects"),
            )
        )
    return sorted(out, key=lambda v: (major(v.version) or 0, v.version), reverse=True)


def _row(conn: sqlite3.Connection, version_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM versions WHERE id = ?", (version_id,)).fetchone()
    if row is None:
        raise VersionError("VERSION_NOT_FOUND", f"No version {version_id}")
    found: sqlite3.Row = row
    return found


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _record(conn: sqlite3.Connection, path: Path, behind: int | None, err: git.GitError | None = None) -> None:
    with conn:
        conn.execute(
            "INSERT INTO version_checks (path, behind, checked_at, error_code, error) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET behind = excluded.behind, checked_at = excluded.checked_at, "
            "error_code = excluded.error_code, error = excluded.error",
            (str(path), behind, _now(), err.code if err else None, err.title if err else None),
        )


def behind(path: Path) -> int:
    """Fetch the tree's branch from origin and count the commits HEAD lacks."""
    name = git.branch(path)
    if name is None:
        raise git.GitError("GIT_DETACHED", "HEAD is detached", "Check out the version's branch first.")
    git.fetch_branch(path, name)
    return git.count(path, "HEAD..FETCH_HEAD")


def check(conn: sqlite3.Connection, progress: Progress, version_id: int | None = None) -> list[VersionOut]:
    """Refresh commits-behind for every git tree (or one version's). A failing tree records its error and
    the others go on: an Enterprise tree without access must not hide Community updates."""
    rows = [_row(conn, version_id)] if version_id is not None else conn.execute("SELECT * FROM versions").fetchall()
    trees = [(row["version"], kind, path) for row in rows for kind, path in _trees(row)]
    for i, (version, kind, path) in enumerate(trees):
        progress(i / max(len(trees), 1), f"Checking {version} {kind}")
        if not (path.is_dir() and git.is_root(path)):
            continue
        try:
            _record(conn, path, behind(path))
        except git.GitError as exc:
            _record(conn, path, None, exc)
    progress(1.0, "Checked")
    return list_versions(conn)


class UpdateOut(BaseModel):
    version: str
    updated: list[str] = Field(description="Trees that moved, as '<kind>: <old>..<new>'")


def update(conn: sqlite3.Connection, version_id: int, progress: Progress) -> UpdateOut:
    """Fast-forward each git tree of a version. Local changes or local commits stop it before anything moves."""
    row = _row(conn, version_id)
    with busy(row["version"]):
        return _update(conn, row, progress)


def _update(conn: sqlite3.Connection, row: sqlite3.Row, progress: Progress) -> UpdateOut:
    version_id = row["id"]
    trees = [(k, p) for k, p in _trees(row) if p.is_dir() and git.is_root(p)]
    if not trees:
        raise VersionError("VERSION_NOT_GIT", f"{row['version']} is not a git checkout", "Update it by hand.")
    for kind, path in trees:
        changed = git.changed_files(path)
        if changed:
            raise git.GitError(
                "GIT_NOT_FAST_FORWARD",
                f"Local changes in {row['version']} {kind} block the update",
                "\n".join(changed[:50]) + (f"\n… and {len(changed) - 50} more" if len(changed) > 50 else ""),
            )
    moved: list[str] = []
    for i, (kind, path) in enumerate(trees):
        progress(i / len(trees), f"Fetching {row['version']} {kind}")
        before = git.head(path)
        n = behind(path)
        if git.count(path, "FETCH_HEAD..HEAD"):
            raise git.GitError(
                "GIT_NOT_FAST_FORWARD", f"{row['version']} {kind} has local commits", "Move or drop them first."
            )
        if n:
            git.run(["merge", "--ff-only", "FETCH_HEAD"], path)
            moved.append(f"{kind}: {(before or '')[:8]}..{(git.head(path) or '')[:8]}")
        _record(conn, path, 0)
    if trees[0][0] == "community":
        with conn:
            conn.execute("UPDATE versions SET git_head = ? WHERE id = ?", (git.head(trees[0][1]), version_id))
    progress(1.0, "Up to date")
    return UpdateOut(version=row["version"], updated=moved)


class RemoteVersion(BaseModel):
    version: str
    installed: Edition | None = Field(description="What is already registered for this series")
    enterprise_available: bool = Field(description="The Enterprise branch is visible with the current access")


class RemoteOut(BaseModel):
    root: str | None = Field(description="Where downloads go: <root>\\odoo\\<v> and <root>\\enterprise\\<v>")
    versions: list[RemoteVersion]
    enterprise_access: Literal["ok", "auth_required", "error"]
    enterprise_error: str | None = None


def default_root(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT root FROM workspaces ORDER BY last_opened DESC LIMIT 1").fetchone()
    return row["root"] if row else None


def _installed(conn: sqlite3.Connection) -> dict[str, Edition]:
    found: dict[str, Edition] = {}
    for row in conn.execute("SELECT version, edition FROM versions"):
        if found.get(row["version"]) != "enterprise":
            found[row["version"]] = row["edition"]
    return found


def remote(conn: sqlite3.Connection) -> RemoteOut:
    """Series on GitHub. Enterprise is asked without any prompt; no access shows as `auth_required`."""
    odoo_url, ent_url = urls(conn)
    community = supported(git.ls_remote_heads(odoo_url))
    access: Literal["ok", "auth_required", "error"] = "ok"
    error = None
    enterprise: set[str] = set()
    try:
        enterprise = set(supported(git.ls_remote_heads(ent_url)))
    except git.GitError as exc:
        access = "auth_required" if exc.code == "GIT_AUTH_REQUIRED" else "error"
        error = exc.detail or exc.title
    installed = _installed(conn)
    return RemoteOut(
        root=default_root(conn),
        versions=[
            RemoteVersion(version=v, installed=installed.get(v), enterprise_available=v in enterprise)
            for v in community
        ],
        enterprise_access=access,
        enterprise_error=error,
    )


def connect_enterprise(conn: sqlite3.Connection) -> None:
    """One git call that may show Git Credential Manager's sign-in. Raises GIT_AUTH_REQUIRED if it still fails."""
    git.ls_remote_heads(urls(conn)[1], interactive=True)


class DownloadOut(BaseModel):
    id: int
    version: str
    edition: Edition
    source_path: str
    enterprise_path: str | None


def _target(dest: Path) -> None:
    if dest.exists() and any(dest.iterdir()):
        raise VersionError("VERSION_EXISTS", f"{dest} already exists and is not empty", "Import it instead.")


def download(conn: sqlite3.Connection, version: str, edition: Edition, root: Path, progress: Progress) -> DownloadOut:
    """Clone Community (unless this series is already registered), then Enterprise when asked, and register
    the version. Enterprise is cloned without prompts: run Connect Enterprise first when access is missing."""
    with busy(version):
        return _download(conn, version, edition, root, progress)


def _download(conn: sqlite3.Connection, version: str, edition: Edition, root: Path, progress: Progress) -> DownloadOut:
    if (major(version) or 0) < MIN_MAJOR:
        raise VersionError("VERSION_UNSUPPORTED", f"{version} is not supported", "OdooDeck needs 16.0 or later.")
    odoo_url, ent_url = urls(conn)
    row = conn.execute(
        "SELECT * FROM versions WHERE version = ? ORDER BY edition = 'enterprise' DESC, id LIMIT 1", (version,)
    ).fetchone()
    if row and (edition == "community" or row["enterprise_path"]):
        raise VersionError("VERSION_EXISTS", f"{version} {edition.title()} is already installed")
    community = Path(row["source_path"]) if row else root / "odoo" / version
    enterprise = root / "enterprise" / version if edition == "enterprise" else None
    if row is None:
        _target(community)
    if enterprise:
        _target(enterprise)

    steps = (0 if row else 1) + (1 if enterprise else 0)
    span = 1 / steps
    start = 0.0
    if row is None:
        progress(0.0, f"Downloading {version} Community")
        git.clone(odoo_url, version, community, progress, start, span)
        start += span
    if enterprise:
        progress(start, f"Downloading {version} Enterprise")
        try:
            git.clone(ent_url, version, enterprise, progress, start, span)
        except git.GitError:
            if row is None:  # keep Community: register it so the work is not lost
                _register(conn, version, community, None)
            raise
    progress(1.0, "Registering")
    for fresh in ([community] if row is None else []) + ([enterprise] if enterprise else []):
        _record(conn, fresh, 0)  # a fresh clone is up to date
    if row is None:
        vid = _register(conn, version, community, enterprise)
    else:
        with conn:
            conn.execute(
                "UPDATE versions SET edition = 'enterprise', enterprise_path = ? WHERE id = ?",
                (str(enterprise), row["id"]),
            )
        vid = row["id"]
    return DownloadOut(
        id=vid,
        version=version,
        edition=edition,
        source_path=str(community),
        enterprise_path=str(enterprise) if enterprise else None,
    )


def _register(conn: sqlite3.Connection, version: str, source: Path, enterprise: Path | None) -> int:
    python = envs.PYTHON_FOR_SERIES.get(major(version) or 0, envs.DEFAULT_PYTHON)
    with conn:
        cur = conn.execute(
            "INSERT INTO versions (version, edition, source_path, enterprise_path, git_head, python) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                version,
                "enterprise" if enterprise else "community",
                str(source),
                str(enterprise) if enterprise else None,
                git.head(source),
                python,
            ),
        )
    return int(cur.lastrowid or 0)
