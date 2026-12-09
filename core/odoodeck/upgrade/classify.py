"""What a changed file asks of its module (spec: Smart upgrade). Pure functions: no git, no files.

upgrade: manifest, manifest-listed data, security/, i18n/, a Python file added or removed, or a model class whose
         _name, _inherit, fields or constraints changed (compared by AST)
restart: Python that changed only inside method bodies (or outside model classes)
refresh: only files under static/
nothing: tests/, docs, README*, and data files the manifest does not list
"""

import ast
from pathlib import PurePosixPath
from typing import Literal

Action = Literal["upgrade", "restart", "refresh", "nothing"]
Status = Literal["added", "modified", "deleted"]
RANK: dict[Action, int] = {"nothing": 0, "refresh": 1, "restart": 2, "upgrade": 3}

DATA_KEYS = ("data", "demo", "init_xml", "update_xml", "demo_xml")
SCHEMA_FOLDERS = ("security", "i18n", "i18n_extra")
QUIET_FOLDERS = ("tests", "doc", "docs")
QUIET_SUFFIXES = (".md", ".rst")
# Class attributes that shape the database or the model registry.
MODEL_ATTRS = frozenset(
    {"_name", "_inherit", "_inherits", "_sql_constraints", "_table", "_auto", "_parent_store", "_rec_names_search"}
)
SCHEMA_CALLS = frozenset({"Constraint", "Index", "UniqueIndex"})  # models.Constraint & co. (Odoo 18+)


def strongest(actions: list[Action]) -> Action:
    return max(actions, key=lambda a: RANK[a], default="nothing")


def manifest_files(source: str) -> set[str]:
    """Data files a manifest lists, as module-relative POSIX paths. An unreadable manifest lists nothing."""
    try:
        manifest = ast.literal_eval(source)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return set()
    if not isinstance(manifest, dict):
        return set()
    files: set[str] = set()
    for key in DATA_KEYS:
        for item in manifest.get(key) or []:
            if isinstance(item, str):
                files.add(str(PurePosixPath(item.replace("\\", "/"))))
    return files


def _is_schema_call(value: ast.expr | None) -> bool:
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id == "fields" or (func.value.id == "models" and func.attr in SCHEMA_CALLS)
    return False


def _targets(stmt: ast.stmt) -> tuple[list[str], ast.expr | None]:
    if isinstance(stmt, ast.Assign):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)], stmt.value
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return [stmt.target.id], stmt.value
    return [], None


def model_signatures(source: str) -> dict[str, str] | None:
    """For each model class (one that sets _name or _inherit): a dump of the statements that shape its schema.
    None when the source does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    out: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        parts: list[str] = []
        is_model = False
        for stmt in node.body:
            names, value = _targets(stmt)
            if not names:
                continue
            if any(n in ("_name", "_inherit") for n in names):
                is_model = True
            if any(n in MODEL_ATTRS for n in names) or _is_schema_call(value):
                parts.append(ast.dump(stmt, include_attributes=False))
        if is_model:
            out[node.name] = "\n".join(parts)
    return out


def python_change(old: str, new: str) -> tuple[Action, str]:
    before, after = model_signatures(old), model_signatures(new)
    if after is None:
        return "upgrade", "does not parse; upgrading is the safe choice"
    if before is None:
        return "upgrade", "could not compare with the earlier version"
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(n for n in set(before) & set(after) if before[n] != after[n])
    if added or removed or changed:
        bits = []
        if changed:
            bits.append(f"fields or model attributes of {', '.join(changed)} changed")
        if added:
            bits.append(f"model class {', '.join(added)} added")
        if removed:
            bits.append(f"model class {', '.join(removed)} removed")
        return "upgrade", "; ".join(bits)
    if not before and not after:
        return "restart", "Python changed; no model definitions in this file"
    return "restart", "Python changed inside methods only"


def classify(
    path: str, status: Status, listed: set[str], old: str | None = None, new: str | None = None
) -> tuple[Action, str]:
    """`path` is relative to the module folder, with forward slashes."""
    p = PurePosixPath(path)
    top = p.parts[0] if len(p.parts) > 1 else ""
    if path == "__manifest__.py":
        return "upgrade", "manifest changed"
    if top in QUIET_FOLDERS:
        return "nothing", "tests and docs are not loaded"
    if top == "static":
        return "refresh", "web asset; hard-refresh the browser"
    if p.name.upper().startswith("README") or p.suffix.lower() in QUIET_SUFFIXES:
        return "nothing", "documentation"
    if top in SCHEMA_FOLDERS:
        return "upgrade", f"{top}/ is loaded on upgrade"
    if path in listed:
        return "upgrade", "data file listed in the manifest"
    if p.suffix == ".py":
        if status == "added":
            return "upgrade", "new Python file"
        if status == "deleted":
            return "upgrade", "Python file removed"
        if old is None or new is None:
            return "upgrade", "could not compare with the earlier version"
        return python_change(old, new)
    if p.suffix.lower() in (".xml", ".csv"):
        return "nothing", "not listed in the manifest, so Odoo does not load it"
    return "nothing", "not code or data Odoo loads"
