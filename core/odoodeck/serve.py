"""`odoodeck serve`: the core process the GUI starts (spec: Architecture)."""

import atexit
import json
import os
import socket
import sys
import threading
from typing import IO, Any

import uvicorn

from odoodeck import __version__, diagnostics, paths, state, state_repair, winjob
from odoodeck.api import create_app
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager


class AlreadyRunning(RuntimeError):
    pass


def _acquire_lock() -> IO[Any]:
    """One core per Windows user: hold an exclusive lock on core.lock for the life of the process."""
    handle = open(paths.app_home() / "core.lock", "a+")  # noqa: SIM115 - held until exit
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise AlreadyRunning("Another OdooDeck core is already running") from exc
    return handle


def _write_session(port: int, token: str) -> None:
    """Lets the CLI find a running core. %LOCALAPPDATA% is readable by the current user only."""
    session = paths.app_home() / "core.json"
    session.write_text(json.dumps({"port": port, "token": token, "pid": os.getpid()}), encoding="utf-8")
    atexit.register(lambda: session.unlink(missing_ok=True))


def _exit_when_stdin_closes() -> None:
    def watch() -> None:
        sys.stdin.buffer.read()  # returns at EOF: the GUI went away, normally or not
        os._exit(0)

    threading.Thread(target=watch, name="stdin-watchdog", daemon=True).start()


def serve(port: int, token: str, watch_stdin: bool, extra_origins: list[str]) -> None:
    lock = _acquire_lock()
    job_handle = winjob.kill_children_with_self()
    notice = state_repair.repair_on_start(paths.state_db())  # before any connection holds the file
    conn = state.connect()
    bus = EventBus()
    jobs = JobManager(bus, conn)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", port))
    real_port = sock.getsockname()[1]
    app = create_app(
        token, bus, jobs, {f"127.0.0.1:{real_port}", f"localhost:{real_port}"}, extra_origins, state_notice=notice
    )

    _write_session(real_port, token)
    if watch_stdin:
        _exit_when_stdin_closes()
    print(f"READY port={real_port} pid={os.getpid()}", flush=True)
    try:
        # ws="websockets-sansio": fail at start, not silently, if the events socket cannot be served.
        config = uvicorn.Config(app, log_level="warning", ws="websockets-sansio")
        diagnostics.setup_core_log()  # after uvicorn set up its own loggers
        diagnostics.log.info("core %s started on port %s, pid %s", __version__, real_port, os.getpid())
        if notice:
            diagnostics.log.warning(
                "state.db was damaged (%s); backup in %s; recovered %s",
                notice.problems[0],
                notice.backup,
                notice.recovered,
            )
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        del job_handle
        lock.close()
