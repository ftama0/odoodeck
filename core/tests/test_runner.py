import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from conftest import source, touch
from fastapi.testclient import TestClient

from odoodeck import envs, runner, settings, state
from odoodeck.api import create_app
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager
from odoodeck.runner.logparse import LogParser
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ProjectToml, TomlPaths, TomlServer

TOKEN = "t0k3n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BASE = 47169

FAKE_ODOO = r"""
import configparser, http.server, signal, sys, threading, time
conf = configparser.ConfigParser(); conf.read(sys.argv[sys.argv.index("-c") + 1])
port = int(conf["options"]["http_port"])
def log(level, logger, msg): print(f"2026-12-07 10:00:00,000 4242 {level} ? {logger}: {msg}", flush=True)
log("INFO", "odoo", "Odoo version 18.0")
log("INFO", "odoo", "args: " + " ".join(sys.argv[1:]))
MODE
log("ERROR", "odoo.modules.loading", "Failed to load")
print("Traceback (most recent call last):", flush=True)
print('  File "C:\\addons\\mod\\models.py", line 42, in compute', flush=True)
print("ValueError: boom", flush=True)
stop = threading.Event()
signal.signal(getattr(signal, "SIGBREAK", signal.SIGTERM), lambda *a: stop.set())
server = http.server.ThreadingHTTPServer(("127.0.0.1", port), http.server.SimpleHTTPRequestHandler)
threading.Thread(target=server.serve_forever, daemon=True).start()
log("INFO", "odoo.service.server", f"HTTP service (werkzeug) running on 127.0.0.1:{port}")
while not stop.wait(0.2):
    pass
log("INFO", "odoo.service.server", "Stopping gracefully")
"""


def test_parser_folds_tracebacks_and_keeps_prints():
    parser = LogParser()
    head, new = parser.feed("2026-12-07 10:00:00,000 4242 ERROR db1 odoo.http: Exception during request")
    assert new and (head.level, head.db, head.logger) == ("ERROR", "db1", "odoo.http")
    for line in ["Traceback (most recent call last):", '  File "C:\\a\\b.py", line 7, in f', "KeyError: 'x'"]:
        entry, new = parser.feed(line)
        assert entry is head and not new
    assert (head.file, head.line) == ("C:\\a\\b.py", 7)
    printed, new = parser.feed("hello from print()")
    assert new and printed.level == "INFO" and printed.seq == head.seq + 1
    assert not printed.at_least("warning") and head.at_least("warning")


def test_parser_skips_blank_lines_and_flags_uncaught_exceptions():
    parser = LogParser()
    head, _ = parser.feed("2026-12-07 10:00:00,000 4242 INFO ? odoo.sql_db: Connection to the database failed")
    assert parser.feed("") == (head, False)
    thread, new = parser.feed("Exception in thread odoo.service.cron.cron0:")
    assert new and thread.level == "ERROR"
    parser.feed("Traceback (most recent call last):")
    parser.feed('  File "C:\\venv\\psycopg2\\__init__.py", line 122, in connect')
    parser.feed("psycopg2.OperationalError: connection failed")
    assert (thread.file, thread.line) == ("C:\\venv\\psycopg2\\__init__.py", 122)
    assert parser.feed("   ") == (thread, False)
    assert parser.feed("hello")[0].level == "INFO"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A registered 18.0 project whose odoo-bin is a fake Odoo, run by this Python."""

    def make(mode: str = "", http_port="auto") -> tuple[int, Path]:
        src = tmp_path / "src"
        source(src, 18)
        touch(src / "odoo-bin", FAKE_ODOO.replace("MODE", mode))
        project_file = tmp_path / "proj" / "project.toml"
        project_file.parent.mkdir(exist_ok=True)
        project_toml.write(
            ProjectToml(
                name="proj",
                odoo_version="18.0",
                paths=TomlPaths(odoo="../src", venv="../venv"),
                server=TomlServer(http_port=http_port),
            ),
            project_file,
        )
        with closing(state.connect()) as conn, conn:
            pid = int(conn.execute("INSERT INTO projects (toml_path) VALUES (?)", (str(project_file),)).lastrowid)
        return pid, project_file

    settings.put("http_pool", f"{BASE}-{BASE + 9}")
    settings.put("gevent_pool", f"{BASE + 100}-{BASE + 109}")
    monkeypatch.setattr(envs, "status", lambda path: "ready")
    monkeypatch.setattr(envs.EnvPlan, "venv_python", property(lambda self: Path(sys.executable)))
    monkeypatch.setattr(runner, "STOP_GRACE", 3.0)
    return make


def wait_state(run: runner.Runner, pid: int, *states: str, timeout: float = 20) -> runner.InstanceInfo:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        info = run.info(pid)
        if info.state in states:
            return info
        time.sleep(0.1)
    raise AssertionError(f"state stayed {run.info(pid).state}")


def test_start_ready_logs_and_stop(project):
    pid, project_file = project()
    events: list[tuple[str, dict]] = []
    bus = EventBus()
    bus.publish = lambda kind, data: events.append((kind, data))  # type: ignore[method-assign]
    run = runner.Runner(bus)
    info = run.start(pid, project_file, lambda f, m: None)
    assert info.http_port == BASE and info.gevent_port == BASE + 100
    assert wait_state(run, pid, "running").pid
    entries = run.logs(pid)
    assert "--without-demo=all" in entries[1].message
    error = next(e for e in run.logs(pid, level="error"))
    assert (error.file, error.line) == ("C:\\addons\\mod\\models.py", 42)
    assert (project_file.parent / ".odoodeck" / "odoo.conf").is_file()
    assert (project_file.parent / ".odoodeck" / "logs" / "odoo.log").is_file()
    with pytest.raises(runner.RunnerError):
        run.start(pid, project_file, lambda f, m: None)

    run.stop(pid, wait=True)
    assert wait_state(run, pid, "stopped").state == "stopped"
    states = [d["state"] for k, d in events if k == "instance.state"]
    assert states[:2] == ["starting", "starting"] and "running" in states and states[-1] == "stopped"
    assert any(k == "instance.log" for k, _ in events)


def test_a_crash_is_classified(project):
    pid, project_file = project(
        'log("ERROR", "odoo.sql_db", "password authentication failed for user odoo"); sys.exit(1)'
    )
    run = runner.Runner(EventBus())
    run.start(pid, project_file, lambda f, m: None)
    info = wait_state(run, pid, "failed")
    assert info.error_code == "PG_AUTH_FAILED"
    assert "exit code 1" in (info.error or "")


def test_fixed_port_in_use_fails_before_spawning(project):
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", BASE + 5))
        sock.listen()
        pid, project_file = project(http_port=BASE + 5)
        run = runner.Runner(EventBus())
        with pytest.raises(runner.RunnerError) as err:
            run.start(pid, project_file, lambda f, m: None)
    assert err.value.code == "PORT_IN_USE"
    assert run.info(pid).state == "failed"


def test_api_asks_about_gitignore_once_then_starts(project, tmp_path):
    pid, project_file = project()
    touch(tmp_path / ".git" / "HEAD", "ref: refs/heads/main\n")
    bus = EventBus()
    with TestClient(create_app(TOKEN, bus, JobManager(bus), {"127.0.0.1:8765"}), base_url="http://127.0.0.1:8765") as c:
        r = c.post(f"/api/v1/projects/{pid}/start", headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (409, "GITIGNORE_DECISION")
        c.post(f"/api/v1/projects/{pid}/gitignore", json={"decision": "add"}, headers=AUTH)
        assert ".odoodeck/" in (tmp_path / ".gitignore").read_text()
        job = c.post(f"/api/v1/projects/{pid}/start", headers=AUTH).json()
        for _ in range(100):
            job = c.get(f"/api/v1/jobs/{job['id']}", headers=AUTH).json()
            if job["state"] in ("done", "failed"):
                break
            time.sleep(0.1)
        assert job["state"] == "done", job
        for _ in range(100):
            if c.get(f"/api/v1/projects/{pid}/instance", headers=AUTH).json()["state"] == "running":
                break
            time.sleep(0.1)
        project_row = c.get("/api/v1/projects", headers=AUTH).json()[0]
        assert (project_row["state"], project_row["port"]) == ("running", BASE)
        logs = c.get(f"/api/v1/projects/{pid}/logs?level=error", headers=AUTH).json()
        assert logs[0]["line"] == 42
        assert c.post(f"/api/v1/projects/{pid}/stop", headers=AUTH).json()["state"] == "stopping"
    # leaving the client stops everything (lifespan)


def test_stop_and_wait_allows_an_immediate_restart(project):
    pid, project_file = project()
    run = runner.Runner(EventBus())
    run.start(pid, project_file, lambda f, m: None)
    wait_state(run, pid, "running")
    assert run.stop(pid, wait=True).state == "stopped"
    run.start(pid, project_file, lambda f, m: None)  # raised ALREADY_RUNNING while the reader caught up
    assert wait_state(run, pid, "running").state == "running"
    run.stop(pid, wait=True)
