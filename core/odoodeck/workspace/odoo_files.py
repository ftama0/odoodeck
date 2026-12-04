"""Readers for the files the scanner looks at. Nothing here imports or runs Odoo code."""

import ast
import configparser
from dataclasses import dataclass, field
from pathlib import Path

# Lowest Python per Odoo series when release.py does not say (MIN_PY_VERSION appears in 19.0).
FALLBACK_MIN_PYTHON = {16: (3, 7), 17: (3, 10), 18: (3, 10)}
LOWEST_SUPPORTED_MAJOR = 16


@dataclass
class OdooRelease:
    series: str
    major: int
    min_python: tuple[int, int] | None


def read_release(release_py: Path) -> OdooRelease | None:
    """Parse `odoo/release.py` for version_info and MIN_PY_VERSION."""
    try:
        tree = ast.parse(release_py.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return None
    info: tuple[object, ...] | None = None
    min_py: tuple[int, int] | None = None
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = {t.id for t in node.targets if isinstance(t, ast.Name)}
        if "version_info" in names and isinstance(node.value, ast.Tuple):
            info = tuple(e.value if isinstance(e, ast.Constant) else None for e in node.value.elts)
        elif "MIN_PY_VERSION" in names:
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                continue
            if isinstance(value, tuple) and len(value) >= 2:
                min_py = (int(value[0]), int(value[1]))
    if not info or len(info) < 2:
        return None
    first, minor = info[0], info[1]
    if isinstance(first, int) and isinstance(minor, int):
        major, series = first, f"{first}.{minor}"
    elif isinstance(first, str) and first.startswith("saas~") and isinstance(minor, int):
        major, series = int(first.removeprefix("saas~")), f"{first}.{minor}"
    else:
        return None
    return OdooRelease(series=series, major=major, min_python=min_py or FALLBACK_MIN_PYTHON.get(major))


def read_manifest_version(manifest: Path) -> str | None:
    try:
        data = ast.literal_eval(manifest.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, SyntaxError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) else None


def read_venv_python(pyvenv_cfg: Path) -> str | None:
    """`version` (venv) or `version_info` (uv) from pyvenv.cfg."""
    try:
        lines = pyvenv_cfg.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    values = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip().lower()] = value.strip()
    return values.get("version") or values.get("version_info")


def python_tuple(version: str | None) -> tuple[int, int] | None:
    if not version:
        return None
    parts = version.split(".")
    try:
        return int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return None


def git_head(repo: Path) -> str | None:
    """Commit SHA of HEAD, read from .git without running git."""
    git_dir = repo / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not head.startswith("ref: "):
        return head or None
    ref = head.removeprefix("ref: ")
    try:
        return (git_dir / ref).read_text(encoding="utf-8").strip()
    except OSError:
        pass
    try:
        for line in (git_dir / "packed-refs").read_text(encoding="utf-8").splitlines():
            sha, _, name = line.partition(" ")
            if name == ref:
                return sha
    except OSError:
        pass
    return None


@dataclass
class OdooConf:
    path: Path
    options: dict[str, str] = field(default_factory=dict)

    @property
    def addons_path(self) -> list[str]:
        return [p.strip() for p in self.options.get("addons_path", "").split(",") if p.strip()]

    def int_option(self, key: str) -> int | None:
        try:
            return int(self.options.get(key, ""))
        except ValueError:
            return None

    def str_option(self, key: str) -> str | None:
        value = self.options.get(key, "")
        return None if value in ("", "False", "None") else value


def read_conf(path: Path) -> OdooConf | None:
    """An Odoo conf: an [options] section. Returns None for any other .conf file."""
    parser = configparser.RawConfigParser(strict=False)
    try:
        parser.read_string(path.read_text(encoding="utf-8", errors="replace"), source=str(path))
    except (OSError, configparser.Error):
        return None
    if not parser.has_section("options"):
        return None
    return OdooConf(path=path, options={k: v.strip() for k, v in parser.items("options")})
