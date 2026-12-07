import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from test_envs import FakeUv, make_project
from typer.testing import CliRunner

from odoodeck import envs, state
from odoodeck.api import create_app
from odoodeck.cli.main import app as cli
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager

TOKEN = "t0k3n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def fake_uv(monkeypatch):
    monkeypatch.setenv("ODOODECK_UV", "uv.exe")
    runner = FakeUv()
    real = envs.sync
    monkeypatch.setattr(envs, "sync", lambda path, progress, recreate=False: real(path, progress, recreate, runner))
    return runner


@pytest.fixture
def client():
    bus = EventBus()
    with TestClient(create_app(TOKEN, bus, JobManager(bus), {"127.0.0.1:8765"}), base_url="http://127.0.0.1:8765") as c:
        yield c


def register(project_file) -> int:
    with closing(state.connect()) as conn, conn:
        return int(conn.execute("INSERT INTO projects (toml_path) VALUES (?)", (str(project_file),)).lastrowid)


def wait_done(client, job_id):
    for _ in range(200):
        job = client.get(f"/api/v1/jobs/{job_id}", headers=AUTH).json()
        if job["state"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_sync_job_then_project_is_ready(client, tmp_path):
    pid = register(make_project(tmp_path, 18))
    assert client.get("/api/v1/projects", headers=AUTH).json()[0]["env"] == "missing"
    r = client.post(f"/api/v1/projects/{pid}/env/sync", headers=AUTH)
    assert r.status_code == 202
    assert wait_done(client, r.json()["id"])["state"] == "done"
    project = client.get("/api/v1/projects", headers=AUTH).json()[0]
    assert (project["env"], project["needs_setup"]) == ("ready", False)


def test_sync_errors(client, tmp_path):
    assert client.post("/api/v1/projects/99/env/sync", headers=AUTH).json()["code"] == "PROJECT_NOT_FOUND"
    project_file = make_project(tmp_path, 18)
    (tmp_path / "src" / "odoo" / "release.py").unlink()
    r = client.post(f"/api/v1/projects/{register(project_file)}/env/sync", headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (422, "ODOO_SOURCE_MISSING")


def test_too_old_venv_fails_the_job_in_plain_words(client, tmp_path):
    from conftest import touch, venv

    project_file = make_project(tmp_path, 18)
    touch(
        tmp_path / "src" / "odoo" / "release.py", "version_info = (18, 0, 0, FINAL, 0, '')\nMIN_PY_VERSION = (3, 10)\n"
    )
    venv(tmp_path / "venv", "3.8.10")
    job = wait_done(
        client, client.post(f"/api/v1/projects/{register(project_file)}/env/sync", headers=AUTH).json()["id"]
    )
    assert job["state"] == "failed"
    assert job["error"].startswith("The environment has Python 3.8.10")


def test_cli_env_sync_by_name(tmp_path):
    register(make_project(tmp_path, 18))
    result = CliRunner().invoke(cli, ["env", "sync", "proj"])
    assert result.exit_code == 0, result.output
    assert "Created" in result.output
    assert CliRunner().invoke(cli, ["env", "sync", "nope"]).exit_code == 2


def test_project_detail(client, tmp_path):
    pid = register(make_project(tmp_path, 17))
    body = client.get(f"/api/v1/projects/{pid}", headers=AUTH).json()
    assert body["python"] == "3.11"
    assert [(a["kind"], a["exists"]) for a in body["addons_path"]] == [
        ("core", True),
        ("core", True),
        ("project", True),
    ]
    assert body["folder"].endswith("proj")
    assert client.get("/api/v1/projects/99", headers=AUTH).json()["code"] == "PROJECT_NOT_FOUND"
