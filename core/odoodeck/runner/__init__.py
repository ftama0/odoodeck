"""Run Odoo instances (spec: Runner): spawn, read and parse the log, watch readiness, stop.

Every instance is a child of the core, so the core's Job Object ends it if the core dies.
"""

import logging
import logging.handlers
import os
import signal
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import psutil

from odoodeck import envs, ports, state
from odoodeck.events import EventBus
from odoodeck.runner.logparse import LogEntry, LogParser
from odoodeck.workspace import odoo_conf, odoo_files, project_toml
from odoodeck.workspace.models import ProjectToml

State = Literal["starting", "running", "stopping", "stopped", "failed"]
ACTIVE: tuple[State, ...] = ("starting", "running", "stopping")
BUFFER = 10_000
READY_TIMEOUT = 120.0
STOP_GRACE = 10.0
LOG_BATCH = 0.1

# What a failed start most likely means, from the last lines Odoo printed (spec: Errors and recovery).
FAILURES = (
    ("password authentication failed", "PG_AUTH_FAILED", "PostgreSQL rejected the password"),
    ("could not connect to server", "PG_UNREACHABLE", "Can't reach PostgreSQL"),
    ("connection to server at", "PG_UNREACHABLE", "Can't reach PostgreSQL"),
    ("address already in use", "PORT_IN_USE", "The port is in use"),
    ("only one usage of each socket address", "PORT_IN_USE", "The port is in use"),
    ("modulenotfounderror", "VENV_BROKEN", "Python environment needs setup"),
)


class RunnerError(Exception):
    def __init__(self, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.title, self.detail = code, title, detail


@dataclass
class InstanceInfo:
    project_id: int
    state: State
    pid: int | None = None
    http_port: int | None = None
    gevent_port: int | None = None
    started_at: str | None = None
    error_code: str | None = None
    error: str | None = None


@dataclass
class Instance:
    project_id: int
    project_file: Path
    info: InstanceInfo
    proc: subprocess.Popen[bytes] | None = None
    buffer: deque[LogEntry] = field(default_factory=lambda: deque(maxlen=BUFFER))
    parser: LogParser = field(default_factory=LogParser)
    pending: dict[int, LogEntry] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    file_log: logging.Logger | None = None
    exited: threading.Event = field(default_factory=threading.Event)  # set once the final state is published


def demo_flag(major: int) -> str:
    """19.0 made --without-demo a plain switch; `=all` there only logs a warning (spec: Spike results)."""
    return "--without-demo" if major >= 19 else "--without-demo=all"


class Runner:
    def __init__(self, bus: EventBus, connect: Callable[[], sqlite3.Connection] = state.connect) -> None:
        self._bus = bus
        self._connect = connect
        self._instances: dict[int, Instance] = {}
        self._guard = threading.Lock()
        # One state change at a time, so each event and table row carries the state it announces.
        self._state_lock = threading.RLock()
        with closing(connect()) as conn, conn:
            conn.execute("DELETE FROM instances")  # a new core: whatever ran before died with the old one

    # --- queries -------------------------------------------------------------------------------------

    def info(self, project_id: int) -> InstanceInfo:
        inst = self._instances.get(project_id)
        return inst.info if inst else InstanceInfo(project_id=project_id, state="stopped")

    def all(self) -> list[InstanceInfo]:
        return [i.info for i in self._instances.values()]

    def logs(self, project_id: int, since: int = 0, level: str | None = None, q: str | None = None) -> list[LogEntry]:
        inst = self._instances.get(project_id)
        if inst is None:
            return []
        with inst.lock:
            entries = [e for e in inst.buffer if e.seq > since]
        if level:
            entries = [e for e in entries if e.at_least(level)]
        if q:
            needle = q.lower()
            entries = [e for e in entries if needle in e.message.lower()]
        return entries

    # --- start ---------------------------------------------------------------------------------------

    def start(self, project_id: int, project_file: Path, progress: Callable[[float, str], None]) -> InstanceInfo:
        """Sync the env when needed, resolve ports, write odoo.conf, spawn. Returns once Odoo is spawned;
        readiness is reported through `instance.state` events."""
        with self._guard:
            current = self._instances.get(project_id)
            if current and current.info.state in ACTIVE:
                raise RunnerError("ALREADY_RUNNING", "The project is already running")
            inst = Instance(project_id, project_file, InstanceInfo(project_id=project_id, state="starting"))
            self._instances[project_id] = inst
        self._publish_state(inst)
        try:
            self._prepare_and_spawn(inst, progress)
        except Exception as exc:
            code, title, detail = (
                (exc.code, exc.title, exc.detail)
                if isinstance(exc, RunnerError | envs.EnvError)
                else ("START_FAILED", "Odoo could not be started", str(exc))
            )
            self._set_state(inst, "failed", code, f"{title}. {detail}" if detail else title)
            raise RunnerError(code, title, detail) from exc
        return inst.info

    def _prepare_and_spawn(self, inst: Instance, progress: Callable[[float, str], None]) -> None:
        cmd = prepare(inst.project_id, inst.project_file, progress, self._connect)
        args = [*cmd.args, demo_flag(cmd.major)]
        if cmd.project.server.dev:
            args.append(f"--dev={','.join(cmd.project.server.dev)}")
        http, gevent, odoo = cmd.http_port, cmd.gevent_port, cmd.cwd

        inst.file_log = _file_logger(inst.project_id, inst.project_file.parent / odoo_conf.CONF_DIR / "logs")
        progress(0.9, "Starting Odoo")
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        inst.proc = subprocess.Popen(
            args,
            cwd=str(odoo),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            # A new process group so CTRL_BREAK reaches Odoo alone. No CREATE_NO_WINDOW: the child shares the
            # core's hidden console, which CTRL_BREAK needs.
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        inst.info.pid = inst.proc.pid
        inst.info.http_port, inst.info.gevent_port = http, gevent
        inst.info.started_at = datetime.now(UTC).isoformat(timespec="seconds")
        self._publish_state(inst)
        threading.Thread(target=self._read, args=(inst,), name=f"odoo-log-{inst.project_id}", daemon=True).start()
        threading.Thread(target=self._flush, args=(inst,), name=f"odoo-flush-{inst.project_id}", daemon=True).start()
        threading.Thread(
            target=self._watch_ready, args=(inst,), name=f"odoo-ready-{inst.project_id}", daemon=True
        ).start()

    # --- stop ----------------------------------------------------------------------------------------

    def stop(self, project_id: int, wait: bool = False) -> InstanceInfo:
        inst = self._instances.get(project_id)
        if inst is None or inst.proc is None:
            return self.info(project_id)
        if inst.proc.poll() is not None:  # exited already; the reader may still be publishing why
            if wait:
                inst.exited.wait(5)
            return self.info(project_id)
        with self._state_lock:
            first = inst.info.state != "stopping"
            if first:
                self._set_state(inst, "stopping")
        if first:
            threading.Thread(target=self._stop, args=(inst,), name=f"odoo-stop-{project_id}", daemon=True).start()
        if wait:  # until the reader has published "stopped", so a restart can start at once
            inst.exited.wait(STOP_GRACE + 10)
        return inst.info

    def stop_all(self) -> None:
        for project_id in list(self._instances):
            self.stop(project_id)

    def _stop(self, inst: Instance) -> None:
        proc = inst.proc
        assert proc is not None
        with suppress(OSError):
            os.kill(proc.pid, getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        try:
            proc.wait(STOP_GRACE)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            proc.wait(5)

    # --- threads -------------------------------------------------------------------------------------

    def _read(self, inst: Instance) -> None:
        proc = inst.proc
        assert proc is not None and proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            if inst.file_log:
                inst.file_log.info(text)
            with inst.lock:
                entry, new = inst.parser.feed(text)
                if new:
                    inst.buffer.append(entry)
                inst.pending[entry.seq] = entry
        code = proc.wait()
        if inst.file_log:
            for handler in list(inst.file_log.handlers):
                handler.close()
                inst.file_log.removeHandler(handler)
        with self._state_lock:
            if inst.info.state == "stopping":
                self._set_state(inst, "stopped")
            elif inst.info.state != "failed":
                failure = self._classify(inst)
                self._set_state(inst, "failed", failure[0], f"{failure[1]} (exit code {code})")
        inst.exited.set()

    def _flush(self, inst: Instance) -> None:
        while True:
            time.sleep(LOG_BATCH)
            with inst.lock:
                batch, inst.pending = list(inst.pending.values()), {}
            if batch:
                self._bus.publish(
                    "instance.log", {"project_id": inst.project_id, "entries": [entry_dict(e) for e in batch]}
                )
            if inst.proc is not None and inst.proc.poll() is not None and not inst.pending:
                return

    def _watch_ready(self, inst: Instance) -> None:
        deadline = time.monotonic() + READY_TIMEOUT
        url = f"http://127.0.0.1:{inst.info.http_port}/web/health"
        while time.monotonic() < deadline:
            if inst.proc is None or inst.proc.poll() is not None or inst.info.state != "starting":
                return
            if _answers(url):
                with self._state_lock:  # a stop may have begun while we waited for the answer
                    if inst.info.state == "starting":
                        self._set_state(inst, "running")
                return
            time.sleep(0.5)
        with self._state_lock:
            if inst.info.state == "starting":
                self._set_state(inst, "failed", "START_TIMEOUT", "Odoo didn't answer within 120 s")

    # --- state ---------------------------------------------------------------------------------------

    def _classify(self, inst: Instance) -> tuple[str, str]:
        with inst.lock:
            tail = "\n".join(e.message for e in list(inst.buffer)[-200:]).lower()
        for needle, code, title in FAILURES:
            if needle in tail:
                return code, title
        return "EXITED", "Odoo stopped"

    def _set_state(self, inst: Instance, new: State, code: str | None = None, error: str | None = None) -> None:
        with self._state_lock:
            inst.info.state = new
            inst.info.error_code, inst.info.error = code, error
            self._publish_state(inst)

    def _publish_state(self, inst: Instance) -> None:
        with self._state_lock:
            info = replace(inst.info)
            self._write_state(info)
            self._bus.publish("instance.state", asdict(info))

    def _write_state(self, info: InstanceInfo) -> None:
        with closing(self._connect()) as conn, conn:
            if info.state in ACTIVE:
                conn.execute(
                    "INSERT INTO instances (project_id, pid, http_port, gevent_port, started_at, state) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(project_id) DO UPDATE SET pid = excluded.pid, "
                    "http_port = excluded.http_port, gevent_port = excluded.gevent_port, "
                    "started_at = excluded.started_at, state = excluded.state",
                    (info.project_id, info.pid, info.http_port, info.gevent_port, info.started_at, info.state),
                )
            else:
                conn.execute("DELETE FROM instances WHERE project_id = ?", (info.project_id,))


@dataclass
class OdooCommand:
    """`python odoo-bin -c odoo.conf`, ready for the flags of one run."""

    args: list[str]
    cwd: Path
    major: int
    http_port: int
    gevent_port: int
    project: ProjectToml


def prepare(
    project_id: int,
    project_file: Path,
    progress: Callable[[float, str], None],
    connect: Callable[[], sqlite3.Connection] = state.connect,
    check_free: bool = True,
) -> OdooCommand:
    """Sync the env when needed, resolve ports and write odoo.conf (spec: Runner, steps 1-3)."""
    env_state = envs.status(project_file)
    if env_state != "ready":
        progress(0.1, "Creating the Python environment" if env_state == "missing" else "Syncing requirements")
        envs.sync(project_file, lambda f, m: progress(0.1 + f * 0.6, m))
    project = project_toml.read(project_file)
    odoo = project_toml.resolve(project_file, project.paths.odoo)
    release = odoo_files.read_release(odoo / "odoo" / "release.py")
    odoo_bin = odoo / "odoo-bin"
    if release is None or not odoo_bin.is_file():
        raise RunnerError("ODOO_SOURCE_MISSING", "The Odoo source folder was not found", str(odoo))

    progress(0.75, "Choosing ports")
    try:
        with closing(connect()) as conn:
            http, gevent = ports.resolve(
                conn, project_id, project.server.http_port, project.server.gevent_port, check_free=check_free
            )
    except ports.PortInUse as exc:
        owner = f"used by {exc.owner}" if exc.owner else "in use"
        raise RunnerError("PORT_IN_USE", f"Port {exc.port} is {owner}") from exc
    except ports.NoFreePort as exc:
        raise RunnerError("NO_FREE_PORT", str(exc)) from exc

    progress(0.8, "Writing odoo.conf")
    conf = odoo_conf.write(odoo_conf.build(project_file, project, http, gevent))
    python = envs.plan(project_file).venv_python
    return OdooCommand([str(python), str(odoo_bin), "-c", str(conf)], odoo, release.major, http, gevent, project)


def entry_dict(entry: LogEntry) -> dict[str, Any]:
    data = asdict(entry)
    data.pop("lines")
    return data


def _answers(url: str) -> bool:
    """Any HTTP answer means the server is up; /web/health may be missing or need a database."""
    try:
        with urllib.request.urlopen(url, timeout=1):  # noqa: S310 - fixed http://127.0.0.1 URL
            return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError):
        return False


def _kill_tree(pid: int) -> None:
    try:
        parent = psutil.Process(pid)
        for child in parent.children(recursive=True):
            child.kill()
        parent.kill()
    except psutil.Error:
        pass


def _file_logger(project_id: int, folder: Path) -> logging.Logger:
    """`.odoodeck/logs/odoo.log`, rotated at 10 MB x 5."""
    folder.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"odoodeck.instance.{project_id}")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    handler = logging.handlers.RotatingFileHandler(
        folder / "odoo.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    return logger
