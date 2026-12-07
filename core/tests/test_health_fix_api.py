import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from odoodeck import health, settings
from odoodeck.api import create_app
from odoodeck.cli.main import app as cli
from odoodeck.events import EventBus
from odoodeck.health import CheckResult, Fix, Status
from odoodeck.jobs import JobManager

TOKEN = "t0k3n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
GIT_MISSING = CheckResult(
    "git", "Git", Status.ERROR, "missing", Fix("winget", "Install Git", "winget install Git.Git", "Git.Git")
)
PG_MISSING = CheckResult("pg_tools", "PostgreSQL tools", Status.ERROR, "missing", Fix("pick_folder", "Point to it"))
DISK_LOW = CheckResult("disk", "Disk space", Status.WARNING, "low")


@pytest.fixture
def client():
    bus = EventBus()
    with TestClient(create_app(TOKEN, bus, JobManager(bus), {"127.0.0.1:8765"}), base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture
def checks(monkeypatch):
    by_id = {c.id: c for c in (GIT_MISSING, PG_MISSING, DISK_LOW)}
    monkeypatch.setattr(
        health, "run_check", lambda check_id, probe=None, workspace=None, pg_bin=None: by_id.get(check_id)
    )
    return by_id


def wait_done(client: TestClient, job_id: str) -> dict:
    for _ in range(200):
        job = client.get(f"/api/v1/jobs/{job_id}", headers=AUTH).json()
        if job["state"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("fix job did not finish")


def fix(client: TestClient, check_id: str, path: str | None = None):
    return client.post("/api/v1/health/fix", json={"check_id": check_id, "path": path}, headers=AUTH)


def test_fix_rejects_unknown_checks_and_checks_without_a_runnable_fix(client, checks):
    assert fix(client, "nope").json()["code"] == "CHECK_NOT_FOUND"
    assert fix(client, "disk").json()["code"] == "NO_FIX"


def test_winget_fix_runs_the_checks_own_package_as_a_job(client, checks, monkeypatch):
    installed = []

    def fake_install(probe, package, progress):
        installed.append(package)
        progress(0.4, "Found Git")
        return "Successfully installed"

    monkeypatch.setattr(health, "install_package", fake_install)
    r = fix(client, "git")
    assert r.status_code == 202
    job = wait_done(client, r.json()["id"])
    assert (job["state"], job["kind"], installed) == ("done", "health.fix", ["Git.Git"])


def test_winget_failure_reads_as_plain_words(client, checks, monkeypatch):
    def failing(probe, package, progress):
        raise health.FixError("WINGET_FAILED", "winget could not install Git.Git", "Installer failed")

    monkeypatch.setattr(health, "install_package", failing)
    job = wait_done(client, fix(client, "git").json()["id"])
    assert (job["state"], job["error"]) == ("failed", "winget could not install Git.Git. Installer failed")


def test_pick_folder_saves_a_valid_pg_bin(client, checks, tmp_path: Path):
    bad = fix(client, "pg_tools", str(tmp_path))
    assert (bad.status_code, bad.json()["code"]) == (422, "PG_TOOLS_MISSING")
    for tool in health.PG_TOOLS:
        (tmp_path / f"{tool}.exe").write_text("")
    r = fix(client, "pg_tools", str(tmp_path))
    assert r.status_code == 202
    assert wait_done(client, r.json()["id"])["state"] == "done"
    assert settings.get(settings.PG_BIN) == str(tmp_path)


def test_cli_fix_asks_before_running(checks, monkeypatch):
    monkeypatch.setattr(health, "run_all", lambda probe=None, workspace=None, pg_bin=None: [GIT_MISSING, DISK_LOW])
    installed = []
    monkeypatch.setattr(health, "install_package", lambda p, package, progress: installed.append(package) or "ok")
    result = CliRunner().invoke(cli, ["health", "--fix"], input="n\n")
    assert "Git: run winget install Git.Git?" in result.output
    assert installed == []
    result = CliRunner().invoke(cli, ["health", "--fix"], input="y\n")
    assert installed == ["Git.Git"]
    assert result.exit_code == 1  # the fake checks still fail afterwards
