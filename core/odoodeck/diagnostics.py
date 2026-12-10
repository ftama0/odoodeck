"""Copy diagnostics: one zip to attach to a bug report, with passwords and tokens redacted.

The zip holds the OdooDeck and system versions, the health check results, settings (passwords only as
"saved" flags), registered Odoo versions, projects, recent jobs and the last lines of each log.
"""

import json
import logging
import logging.handlers
import platform
import re
import sqlite3
import sys
import zipfile
from collections import deque
from collections.abc import Callable, Iterable
from contextlib import closing, suppress
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from odoodeck import __version__, credentials, health, paths, preferences, projects, settings, state
from odoodeck import versions as odoo_versions
from odoodeck.runner import InstanceInfo
from odoodeck.workspace import odoo_conf

LOG_LINES = 500
JOB_ROWS = 50
CORE_LOG = "core.log"
MASK = "***"

log = logging.getLogger("odoodeck")

_SECRET_KEY = r"[\w.-]*(?:passw(?:or)?d|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)[\w.-]*"
_VALUE = r"(?:\"[^\"]*\"|'[^']*'|[^\s,;&\"'}\]]+)"
# `admin_passwd = x`, `"token": "x"`, `PGPASSWORD=x`, `--db_password=x`
_PAIR = re.compile(rf"(?i)(\b{_SECRET_KEY}[\"']?\s*[:=]\s*)({_VALUE})")
# `--db_password x`, `-w x` is not matched: only long options that name a secret
_OPTION = re.compile(rf"(?i)(--{_SECRET_KEY}\s+)({_VALUE})")
_BEARER = re.compile(r"(?i)\b(bearer|basic|token)(\s+)([A-Za-z0-9._~+/=-]{8,})")
_URL_AUTH = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@]+):([^\s/@]+)@")
_GITHUB = re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")


class DiagnosticsIn(BaseModel):
    path: str | None = None


class DiagnosticsOut(BaseModel):
    path: str
    size_bytes: int
    files: list[str]


class DiagnosticsError(Exception):
    def __init__(self, status: int, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.status, self.code, self.title, self.detail = status, code, title, detail


def setup_core_log() -> None:
    """`logs/core.log`, rotated at 1 MB x 3: core warnings, failed jobs and crashes, for diagnostics."""
    handler = logging.handlers.RotatingFileHandler(
        paths.logs_dir() / CORE_LOG, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    # uvicorn keeps its own level (warning): its info lines go to a stdout pipe nobody drains.
    logging.getLogger("uvicorn").addHandler(handler)


def known_secrets() -> list[str]:
    """Saved passwords and the session token: redacted wherever they appear, whatever the context."""
    found = [credentials.master_password(), credentials.pg_password(credentials.default_pg_user())]
    session = paths.app_home() / "core.json"
    with suppress(OSError, ValueError, AttributeError):
        found.append(json.loads(session.read_text(encoding="utf-8")).get("token"))
    return sorted({s for s in found if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    for secret in secrets:
        text = text.replace(secret, MASK)
    text = _PAIR.sub(lambda m: m.group(1) + _masked(m.group(2)), text)
    text = _OPTION.sub(lambda m: m.group(1) + _masked(m.group(2)), text)
    text = _BEARER.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
    text = _URL_AUTH.sub(lambda m: f"{m.group(1)}:{MASK}@", text)
    return _GITHUB.sub(MASK, text)


_KEY_ONLY = re.compile(rf"(?i)^{_SECRET_KEY}$")


def redact_value(value: Any, secrets: Iterable[str] = ()) -> Any:
    """JSON-safe redaction: string values under a secret key are masked, flags (`*_saved: true`) are kept."""
    if isinstance(value, dict):
        return {
            k: MASK if _KEY_ONLY.match(str(k)) and isinstance(v, str) and v else redact_value(v, secrets)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_value(v, secrets) for v in value]
    if isinstance(value, str):
        return redact(value, secrets)
    return value


def _masked(value: str) -> str:
    if value == MASK or value in ('""', "''"):
        return value
    if value[:1] in "\"'":
        return f"{value[0]}{MASK}{value[0]}"
    return MASK


def tail(path: Path, lines: int = LOG_LINES) -> str:
    with path.open(encoding="utf-8", errors="replace") as fh:
        return "".join(deque(fh, maxlen=lines))


def default_name() -> str:
    return f"odoodeck-diagnostics-{datetime.now():%Y%m%d-%H%M%S}.zip"


def _target(raw: str | None) -> Path:
    if not raw:
        return paths.logs_dir() / default_name()
    path = Path(raw).expanduser()
    if path.suffix.lower() != ".zip":
        raise DiagnosticsError(422, "DIAGNOSTICS_PATH_INVALID", "Save diagnostics as a .zip file", str(path))
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.parent.is_dir():
        raise DiagnosticsError(422, "DIAGNOSTICS_PATH_INVALID", "That folder does not exist", str(path.parent))
    return path


def _guard(name: str, fn: Callable[[], Any]) -> Any:
    """One failing part must not cost the whole report: record the error in its place."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - diagnostics are collected best effort
        return {"error": f"{type(exc).__name__}: {exc}", "part": name}


def _dump(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value


def _about() -> dict[str, Any]:
    return {
        "odoodeck": __version__,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "frozen": bool(getattr(sys, "frozen", False)),
        "os": platform.platform(),
        "machine": platform.machine(),
        "home": str(paths.app_home()),
    }


def _jobs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, kind, state, progress, message, created_at, finished_at FROM jobs ORDER BY created_at DESC LIMIT ?",
        (JOB_ROWS,),
    )
    return [dict(r) for r in rows]


def _project_logs(conn: sqlite3.Connection) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for p in projects.list_projects(conn):
        folder = Path(p.toml_path).parent / odoo_conf.CONF_DIR / "logs"
        slug = re.sub(r"[^\w.-]+", "_", p.name) or str(p.id)
        out += [(f"logs/projects/{p.id}-{slug}/{f.name}", f) for f in sorted(folder.glob("*.log"))]
    return out


def build(raw_path: str | None = None, instance: Callable[[int], InstanceInfo] | None = None) -> DiagnosticsOut:
    target = _target(raw_path)
    secrets = _guard("secrets", known_secrets)
    secrets = secrets if isinstance(secrets, list) else []
    parts: dict[str, str] = {}

    def add_json(name: str, fn: Callable[[], Any]) -> None:
        value = redact_value(json.loads(json.dumps(_guard(name, lambda: _dump(fn())), default=str)), secrets)
        parts[name] = json.dumps(value, indent=2, ensure_ascii=False) + "\n"

    def add_log(name: str, path: Path) -> None:
        try:
            parts[name] = redact(tail(path), secrets)
        except OSError as exc:
            parts[name] = f"Could not read {path}: {exc}\n"

    with closing(state.connect()) as conn:
        add_json("about.json", _about)
        add_json("health.json", lambda: [c.to_dict() for c in health.run_all(pg_bin=settings.get(settings.PG_BIN))])
        add_json("settings.json", lambda: preferences.read(conn))
        add_json("versions.json", lambda: odoo_versions.list_versions(conn))
        add_json("projects.json", lambda: projects.list_projects(conn, instance))
        add_json("jobs.json", lambda: _jobs(conn))
        core_log = paths.logs_dir() / CORE_LOG
        if core_log.is_file():
            add_log(f"logs/{CORE_LOG}", core_log)
        logs = _guard("project logs", lambda: _project_logs(conn))
        for name, path in logs if isinstance(logs, list) else []:
            add_log(name, path)

    parts["README.txt"] = (
        f"OdooDeck {__version__} diagnostics. Passwords and tokens are replaced with {MASK}.\n"
        f"Each log holds its last {LOG_LINES} lines. Paths and project names are included: "
        "look through the files before you share them.\n"
    )
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, text in parts.items():
                zf.writestr(name, text)
    except OSError as exc:
        raise DiagnosticsError(409, "DIAGNOSTICS_NOT_WRITTEN", "The diagnostics zip was not saved", str(exc)) from exc
    log.info("diagnostics saved to %s", target)
    return DiagnosticsOut(path=str(target), size_bytes=target.stat().st_size, files=sorted(parts))
