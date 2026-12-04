"""Scan a folder for Odoo sources, enterprise, venvs, confs and addon repos; build an import plan.

`scan` only reads. It never imports Odoo code and writes nothing (spec: Scanner).
"""

import os
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from odoodeck.workspace import project_toml
from odoodeck.workspace.models import (
    ConfFound,
    Edition,
    EnterpriseFound,
    ImportPlan,
    PlanFix,
    PlanIssue,
    ProjectFound,
    ProjectToml,
    TomlDatabase,
    TomlPaths,
    TomlServer,
    VenvFound,
    VersionFound,
)
from odoodeck.workspace.odoo_files import (
    LOWEST_SUPPORTED_MAJOR,
    OdooConf,
    OdooRelease,
    git_head,
    python_tuple,
    read_conf,
    read_manifest_version,
    read_release,
    read_venv_python,
)

MAX_DEPTH = 4
SKIP_DIRS = frozenset({"node_modules", "__pycache__", "site-packages"})
# Inside an Odoo source tree these hold Odoo itself; sibling folders (community/, enterprise/) are still walked.
SOURCE_CONTENT = frozenset({"odoo", "addons", "doc", "debian", "setup", "odoo.egg-info"})
VENV_NAMES = ("venv", ".venv", "env")

Progress = Callable[[float, str], None]


@dataclass
class _Source:
    path: Path
    release: OdooRelease
    id: str = ""


@dataclass
class _Candidate:
    """A folder of addons: its children are modules (or it is a module at a git root)."""

    path: Path
    addons_dir: Path
    modules: list[str]


@dataclass
class _Found:
    sources: list[_Source] = field(default_factory=list)
    enterprise: list[Path] = field(default_factory=list)
    venvs: dict[Path, str | None] = field(default_factory=dict)
    confs: list[OdooConf] = field(default_factory=list)
    candidates: list[_Candidate] = field(default_factory=list)
    git_roots: set[Path] = field(default_factory=set)


def _key(path: Path) -> tuple[str, ...]:
    return tuple(p.lower() for p in path.parts)


def _common(a: Path, b: Path) -> int:
    n = 0
    for x, y in zip(_key(a), _key(b), strict=False):
        if x != y:
            break
        n += 1
    return n


def _inside(child: Path, parent: Path) -> bool:
    ck, pk = _key(child), _key(parent)
    return ck[: len(pk)] == pk


def _walk(root: Path, progress: Progress | None, check: Callable[[], None] | None) -> _Found:
    found = _Found()
    stack: list[tuple[Path, int]] = [(root, 0)]
    visited = 0
    while stack:
        folder, depth = stack.pop()
        if check:
            check()
        visited += 1
        if progress and visited % 50 == 0:
            progress(min(0.9, visited / 3000), f"Scanning {folder}")
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        dirs = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
        files = {e.name for e in entries if e.is_file(follow_symlinks=False)}

        if "pyvenv.cfg" in files:
            found.venvs[folder] = read_venv_python(folder / "pyvenv.cfg")
            continue
        if (folder / "web_enterprise" / "__manifest__.py").is_file():
            found.enterprise.append(folder)
            continue
        if (folder / "base" / "__manifest__.py").is_file():
            continue  # a copy of Odoo's own addons, never a project

        is_git = ".git" in dirs or ".git" in files
        if is_git:
            found.git_roots.add(folder)

        skip: frozenset[str] = frozenset()
        release_py = folder / "odoo" / "release.py"
        if release_py.is_file() and (release := read_release(release_py)):
            found.sources.append(_Source(folder, release))
            skip = SOURCE_CONTENT
        for name in sorted(files):
            if name.endswith(".conf") and (conf := read_conf(folder / name)) and "addons_path" in conf.options:
                found.confs.append(conf)

        if "__manifest__.py" in files:
            if is_git and folder != root:  # a single-module repo
                found.candidates.append(_Candidate(folder, folder.parent, [folder.name]))
            continue
        modules = [d for d in dirs if (folder / d / "__manifest__.py").is_file()]
        if modules and not skip:
            found.candidates.append(_Candidate(folder, folder, modules))
            continue

        if depth < MAX_DEPTH:
            for name in reversed(dirs):
                if name in skip or name in SKIP_DIRS or (name.startswith(".") and name != ".venv"):
                    continue
                stack.append((folder / name, depth + 1))
    return found


def _nearest[T](path: Path, items: Iterable[T], where: Callable[[T], Path], floor: int) -> list[T]:
    """Items sharing the longest path prefix with `path`, if that prefix is deeper than `floor` parts."""
    best, out = floor, []
    for item in items:
        n = _common(path, where(item))
        if n > best:
            best, out = n, [item]
        elif n == best and n > floor:
            out.append(item)
    return out


def _pick_source(candidates: list[_Source], sources: list[_Source]) -> _Source | None:
    if not candidates:
        return None

    def rank(s: _Source) -> tuple[int, int, str]:
        has_nested = any(o is not s and _inside(o.path, s.path) for o in sources)
        return (1 if has_nested else 0, 0 if (s.path / ".git").exists() else 1, str(s.path).lower())

    return sorted(candidates, key=rank)[0]


def _pick_venv(project: Path, venvs: list[Path], floor: int) -> Path | None:
    near = _nearest(project, venvs, lambda v: v, floor)
    if not near:
        return None

    def rank(v: Path) -> tuple[int, int, str]:
        local = 0 if _inside(v, project) else 1
        named = 0 if v.name.lower() in VENV_NAMES else 1
        return (local, named, str(v).lower())

    return sorted(near, key=rank)[0]


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _conf_lists(conf: OdooConf, folder: Path) -> bool:
    """True when the conf's addons_path names this folder or one of its parents."""
    target = _norm(folder)
    for entry in conf.addons_path:
        e = _norm(entry)
        if target == e or target.startswith(e.rstrip("\\/") + os.sep):
            return True
    return False


def scan(root: Path, progress: Progress | None = None, check: Callable[[], None] | None = None) -> ImportPlan:
    root = root.resolve()
    found = _walk(root, progress, check)
    if progress:
        progress(0.95, "Building the import plan")
    return _build_plan(root, found)


def _build_plan(root: Path, found: _Found) -> ImportPlan:
    issues: list[PlanIssue] = []
    floor = len(root.parts)
    sources = sorted(found.sources, key=lambda s: str(s.path).lower())
    one_series = len({s.release.series for s in sources}) == 1
    near_floor = floor - 1 if one_series else floor  # a single-version workspace: everything belongs to it

    by_series: dict[str, list[_Source]] = defaultdict(list)
    for s in sources:
        by_series[s.release.series].append(s)
    versions: list[VersionFound] = []
    for series, group in by_series.items():
        for s in group:
            rel = s.path.relative_to(root).as_posix() if _inside(s.path, root) else str(s.path)
            s.id = series if len(group) == 1 else f"{series}@{rel or '.'}"
            versions.append(
                VersionFound(
                    id=s.id,
                    version=series,
                    supported=s.release.major >= LOWEST_SUPPORTED_MAJOR,
                    source_path=str(s.path),
                    git_head=git_head(s.path),
                    min_python=".".join(map(str, s.release.min_python)) if s.release.min_python else None,
                )
            )
        if len(group) > 1:
            issues.append(
                PlanIssue(
                    code="multiple_sources",
                    severity="warning",
                    message=f"Found {len(group)} Odoo {series} sources; each project uses the one nearest to it.",
                    subjects=[s.id for s in group],
                    fix=PlanFix(action="choose_source", label="Choose the source per project"),
                )
            )
        if group[0].release.major < LOWEST_SUPPORTED_MAJOR:
            issues.append(
                PlanIssue(
                    code="unsupported_version",
                    severity="warning",
                    message=f"Odoo {series} is older than {LOWEST_SUPPORTED_MAJOR}.0 and is not supported.",
                    subjects=[s.id for s in group],
                )
            )

    # Group addon folders by git repo: a repo with addons/ and extra-addons/ is one project.
    projects_by_path: dict[Path, list[_Candidate]] = defaultdict(list)
    for cand in found.candidates:
        repo = next(
            (g for g in sorted(found.git_roots, key=lambda g: -len(g.parts)) if _inside(cand.path, g) and g != root),
            cand.path,
        )
        projects_by_path[repo].append(cand)

    venv_paths = list(found.venvs)
    projects: list[ProjectFound] = []
    wanted_port: dict[str, int | None] = {}
    seen_ids: set[str] = set()
    for path in sorted(projects_by_path, key=lambda p: str(p).lower()):
        cands = projects_by_path[path]
        addons_dirs = list(dict.fromkeys(c.addons_dir for c in cands))
        modules = sorted({m for c in cands for m in c.modules})

        active = next((c for c in found.confs if any(_conf_lists(c, d) for d in [path, *addons_dirs])), None)
        source: _Source | None = None
        if active:
            source = _source_of_conf(active, sources, found.enterprise, near_floor)
        if source is None:
            source = _pick_source(_nearest(path, sources, lambda s: s.path, near_floor), sources)
        project_series = source.release.series if source else _manifest_series(cands)

        conf = active
        link: Literal["active", "shared", "none"] = "active" if active else "none"
        if conf is None:
            same = [
                c
                for c in found.confs
                if source is None or _source_of_conf(c, sources, found.enterprise, near_floor) is source
            ]
            near = _nearest(path, same, lambda c: c.path.parent, near_floor)
            if near:
                conf, link = sorted(near, key=lambda c: str(c.path).lower())[0], "shared"

        venv = _pick_venv(path, venv_paths, near_floor)
        enterprise_path, enterprise_missing = _enterprise_of(conf, found.enterprise)
        edition: Edition = "enterprise" if (enterprise_path or enterprise_missing) else "community"

        pid = f"{project_series or 'unknown'}/{path.name}"
        while pid in seen_ids:
            pid += "-2"
        seen_ids.add(pid)

        toml_file = path / project_toml.FILE_NAME
        base = path
        addons = [project_toml.rel_or_abs(d, base) for d in addons_dirs]
        if conf and link == "active":
            for entry in conf.addons_path:
                p = Path(entry)
                if (
                    p.is_dir()
                    and not any(_inside(p, x) for x in [*addons_dirs, *(s.path for s in sources)])
                    and not (enterprise_path and _inside(p, enterprise_path))
                ):
                    addons.append(project_toml.rel_or_abs(p, base))

        project = ProjectToml(
            name=path.name,
            odoo_version=project_series or "unknown",
            edition=edition,
            paths=TomlPaths(
                odoo=project_toml.rel_or_abs(source.path, base) if source else "",
                enterprise=project_toml.rel_or_abs(enterprise_path, base) if enterprise_path else None,
                addons=list(dict.fromkeys(addons)),
                venv=project_toml.rel_or_abs(venv, base) if venv else None,
                data_dir=conf.str_option("data_dir") if conf else None,
            ),
            server=project_toml.server_from_conf(conf, keep_ports=True) if conf else TomlServer(),
            database=project_toml.database_from_conf(conf) if conf and link == "active" else TomlDatabase(),
            options=project_toml.conf_options(conf) if conf else {},
        )
        wanted_port[pid] = project.server.http_port if isinstance(project.server.http_port, int) else None

        supported = source is not None and source.release.major >= LOWEST_SUPPORTED_MAJOR
        python = found.venvs.get(venv) if venv else None
        too_old = bool(
            source and source.release.min_python and (pt := python_tuple(python)) and pt < source.release.min_python
        )
        status: Literal["ready", "needs_setup", "unsupported"] = (
            "unsupported" if not supported else ("needs_setup" if venv is None or too_old else "ready")
        )

        projects.append(
            ProjectFound(
                id=pid,
                name=path.name,
                path=str(path),
                git=(path / ".git").exists(),
                modules=modules,
                version_id=source.id if source else None,
                edition=edition,
                conf_path=str(conf.path) if conf else None,
                conf_link=link,
                conf_secrets=project_toml.conf_secrets(conf) if conf else [],
                venv_path=str(venv) if venv else None,
                toml_path=str(toml_file),
                already_imported=toml_file.exists(),
                status=status,
                project=project,
            )
        )
        issues.extend(_project_issues(projects[-1], source, python, too_old, enterprise_missing))

    issues.extend(_port_issues(projects, wanted_port))
    return ImportPlan(
        root=str(root),
        versions=versions,
        enterprise=[
            EnterpriseFound(path=str(e), version=_enterprise_series(e, sources, near_floor)) for e in found.enterprise
        ],
        venvs=[VenvFound(path=str(v), python=py) for v, py in found.venvs.items()],
        confs=[
            ConfFound(
                path=str(c.path),
                http_port=c.int_option("http_port") or c.int_option("xmlrpc_port"),
                db_name=c.str_option("db_name"),
                addons_path=c.addons_path,
                data_dir=c.str_option("data_dir"),
            )
            for c in found.confs
        ],
        projects=projects,
        issues=issues,
    )


def _source_of_conf(conf: OdooConf, sources: list[_Source], enterprise: list[Path], floor: int) -> _Source | None:
    """The source whose addons the conf lists; else the one nearest to the conf file."""
    for entry in conf.addons_path:
        if any(_inside(Path(entry), e) or _inside(e, Path(entry)) for e in enterprise):
            continue  # enterprise may sit inside a source tree; it says nothing about which one runs
        inside = [s for s in sources if _inside(Path(entry), s.path)]
        if inside:
            return _pick_source(inside, sources)
    return _pick_source(_nearest(conf.path.parent, sources, lambda s: s.path, floor), sources)


def _enterprise_of(conf: OdooConf | None, enterprise: list[Path]) -> tuple[Path | None, bool]:
    """The enterprise folder the conf uses, and whether it names one that does not exist."""
    if conf is None:
        return None, False
    for entry in conf.addons_path:
        p = Path(entry)
        for e in enterprise:
            if _norm(p) == _norm(e) or _inside(e, p):
                return e, False
        named = "enterprise" in p.name.lower() or "enterprise" in p.parent.name.lower()
        if named and not p.is_dir():
            return None, True
    return None, False


def _enterprise_series(path: Path, sources: list[_Source], floor: int) -> str | None:
    version = read_manifest_version(path / "web_enterprise" / "__manifest__.py")
    if version and version.count(".") >= 3:
        return ".".join(version.split(".")[:2])
    near = _pick_source(_nearest(path, sources, lambda s: s.path, floor), sources)
    return near.release.series if near else None


def _manifest_series(cands: list[_Candidate]) -> str | None:
    counts: dict[str, int] = defaultdict(int)
    for c in cands:
        for m in c.modules:
            v = read_manifest_version(c.addons_dir / m / "__manifest__.py")
            if v and v.count(".") >= 3:
                counts[".".join(v.split(".")[:2])] += 1
    return max(counts, key=lambda k: counts[k]) if counts else None


def _project_issues(
    p: ProjectFound, source: _Source | None, python: str | None, too_old: bool, enterprise_missing: bool
) -> list[PlanIssue]:
    out: list[PlanIssue] = []
    if source is None:
        out.append(
            PlanIssue(
                code="unsupported_version",
                severity="warning",
                message=f"No Odoo source found for {p.name}"
                + (f" (its modules target {p.project.odoo_version})" if p.project.odoo_version != "unknown" else ""),
                subjects=[p.id],
                fix=PlanFix(action="download_version", label="Download that Odoo version"),
            )
        )
    if p.conf_path is None:
        out.append(
            PlanIssue(
                code="no_conf",
                severity="warning",
                message=f"{p.name} has no Odoo config; one is generated from project.toml on start.",
                subjects=[p.id],
                fix=PlanFix(action="generate_config", label="Generate config"),
            )
        )
    if p.venv_path is None:
        out.append(
            PlanIssue(
                code="no_venv",
                severity="warning",
                message=f"{p.name} has no Python environment; the first start creates it.",
                subjects=[p.id],
                fix=PlanFix(action="env_sync", label="Create the environment on first start"),
            )
        )
    elif too_old and source and source.release.min_python:
        need = ".".join(map(str, source.release.min_python))
        out.append(
            PlanIssue(
                code="venv_python_too_old",
                severity="error",
                message=f"Python {python} in {p.venv_path} is older than Odoo {source.release.series} needs ({need}).",
                subjects=[p.id],
                fix=PlanFix(action="env_sync", label="Recreate the environment"),
            )
        )
    if enterprise_missing:
        out.append(
            PlanIssue(
                code="enterprise_missing",
                severity="error",
                message=f"{p.name}'s config names an Enterprise folder that does not exist.",
                subjects=[p.id],
                fix=PlanFix(action="download_enterprise", label="Download Enterprise"),
            )
        )
    return out


def _port_issues(projects: list[ProjectFound], wanted: dict[str, int | None]) -> list[PlanIssue]:
    """Projects that ask for the same port get automatic ports instead."""
    by_port: dict[int, list[ProjectFound]] = defaultdict(list)
    for p in projects:
        port = wanted.get(p.id)
        if port is not None:
            by_port[port].append(p)
    out: list[PlanIssue] = []
    for port, group in sorted(by_port.items()):
        if len(group) < 2:
            continue
        for p in group:
            p.project.server.http_port = "auto"
            p.project.server.gevent_port = "auto"
        out.append(
            PlanIssue(
                code="port_conflict",
                severity="warning",
                message=f"Port {port} is set for {len(group)} projects; they get automatic ports.",
                subjects=[p.id for p in group],
                fix=PlanFix(action="auto_ports", label="Use automatic ports"),
            )
        )
    return out
