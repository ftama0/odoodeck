import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from odoodeck.api import create_app
from odoodeck.cli.main import app as cli
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager

TOKEN = "t0k3n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client():
    bus = EventBus()
    with TestClient(create_app(TOKEN, bus, JobManager(bus), {"127.0.0.1:8765"}), base_url="http://127.0.0.1:8765") as c:
        yield c


def wait_done(client: TestClient, job_id: str) -> dict:
    for _ in range(200):
        job = client.get(f"/api/v1/jobs/{job_id}", headers=AUTH).json()
        if job["state"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("scan job did not finish")


def test_scan_job_then_plan_then_apply(client: TestClient, ws: Path) -> None:
    r = client.post("/api/v1/workspace/scan", json={"path": str(ws)}, headers=AUTH)
    assert r.status_code == 202
    job = wait_done(client, r.json()["id"])
    assert job["state"] == "done"

    plan = client.get(f"/api/v1/workspace/scan/{job['id']}/plan", headers=AUTH).json()
    assert "16.0/ebkm" in {p["id"] for p in plan["projects"]}
    ebkm = next(p for p in plan["projects"] if p["id"] == "16.0/ebkm")
    assert ebkm["project"]["schema"] == 1

    r = client.post("/api/v1/workspace/apply", json={"path": str(ws), "project_ids": ["16.0/ebkm"]}, headers=AUTH)
    assert r.status_code == 200
    assert r.json()["written"] == [ebkm["toml_path"]]
    assert Path(ebkm["toml_path"]).is_file()


def test_scan_rejects_a_missing_folder(client: TestClient, tmp_path: Path) -> None:
    r = client.post("/api/v1/workspace/scan", json={"path": str(tmp_path / "nope")}, headers=AUTH)
    assert r.status_code == 422
    assert r.json()["code"] == "FOLDER_NOT_FOUND"


def test_apply_rejects_unknown_projects(client: TestClient, ws: Path) -> None:
    r = client.post("/api/v1/workspace/apply", json={"path": str(ws), "project_ids": ["x/y"]}, headers=AUTH)
    assert r.status_code == 422
    assert r.json()["code"] == "UNKNOWN_PROJECTS"


def test_cli_scan_is_read_only_and_apply_writes(ws: Path) -> None:
    runner = CliRunner()
    shown = runner.invoke(cli, ["scan", str(ws), "--json"])
    assert shown.exit_code == 0
    assert "16.0/ebkm" in {p["id"] for p in json.loads(shown.stdout)["projects"]}
    assert not (ws / "16" / "projects" / "ebkm" / "project.toml").exists()

    applied = runner.invoke(cli, ["scan", str(ws), "--apply", "--project", "16.0/ebkm", "--json"])
    assert applied.exit_code == 0
    assert (ws / "16" / "projects" / "ebkm" / "project.toml").is_file()

    bad = runner.invoke(cli, ["scan", str(ws), "--apply", "--project", "x/y"])
    assert bad.exit_code == 2


def test_projects_lists_what_apply_registered(client: TestClient, ws: Path) -> None:
    assert client.get("/api/v1/projects", headers=AUTH).json() == []
    client.post(
        "/api/v1/workspace/apply", json={"path": str(ws), "project_ids": ["16.0/ebkm", "19.0/multi"]}, headers=AUTH
    )
    listed = {p["name"]: p for p in client.get("/api/v1/projects", headers=AUTH).json()}
    assert listed["ebkm"]["odoo_version"] == "16.0"
    assert listed["ebkm"]["needs_setup"] is False
    assert listed["multi"]["edition"] == "community"
    (ws / "19" / "projects" / "multi" / "project.toml").unlink()
    listed = {p["name"]: p for p in client.get("/api/v1/projects", headers=AUTH).json()}
    assert listed["multi"]["error"] == "project.toml is missing"
