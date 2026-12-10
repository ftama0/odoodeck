"""Copy diagnostics (T-37): one zip with versions, health, settings and log tails, secrets redacted."""

import json
import logging
import zipfile

import pytest
from test_db import AUTH, client_with, make_project, register
from typer.testing import CliRunner

from odoodeck import credentials, diagnostics, health, paths
from odoodeck.cli.main import app as cli
from odoodeck.workspace import odoo_conf


@pytest.fixture(autouse=True)
def quick_health(monkeypatch):
    ok = health.CheckResult(id="git", label="Git", status=health.Status.OK, detail="git 2.47")
    monkeypatch.setattr(health, "run_all", lambda **_: [ok])


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("admin_passwd = s3cret!", "admin_passwd = ***"),
        ('{"db_password": "two words", "user": "odoo"}', '{"db_password": "***", "user": "odoo"}'),
        ("PGPASSWORD=abc123 psql -h localhost", "PGPASSWORD=*** psql -h localhost"),
        ("odoo-bin --db_password hunter22 -d x", "odoo-bin --db_password *** -d x"),
        ("--db_password=hunter22", "--db_password=***"),
        ("Authorization: Bearer abcdefghijkl", "Authorization: Bearer ***"),
        ("Bearer abcdefghijkl0123", "Bearer ***"),
        ("https://me:ghp_secretsecret@github.com/odoo/enterprise", "https://me:***@github.com/odoo/enterprise"),
        ("token ghp_" + "a" * 36, "token ***"),
        ("api_key: 'k-123'", "api_key: '***'"),
        ("db_password = False", "db_password = ***"),
        ("Loading module password_policy (3/80)", "Loading module password_policy (3/80)"),
        ("2026-12-10 INFO shop odoo.modules.loading: 80 modules loaded", None),
    ],
)
def test_redact(line, kept):
    assert diagnostics.redact(line) == (line if kept is None else kept)


def test_redact_known_secrets_anywhere():
    assert diagnostics.redact("login failed for odoo with Xy9#long", ["Xy9#long"]) == "login failed for odoo with ***"


def test_redact_value_keeps_json_and_flags():
    data = {"pg_password_saved": True, "token": "abc", "rows": [{"msg": "PGPASSWORD=x1 psql"}], "n": 3}
    assert diagnostics.redact_value(data) == {
        "pg_password_saved": True,
        "token": "***",
        "rows": [{"msg": "PGPASSWORD=*** psql"}],
        "n": 3,
    }


def test_tail_keeps_the_last_lines(tmp_path):
    log = tmp_path / "odoo.log"
    log.write_text("".join(f"line {i}\n" for i in range(1200)), encoding="utf-8")
    text = diagnostics.tail(log)
    assert text.count("\n") == 500 and text.startswith("line 700\n") and text.endswith("line 1199\n")


def test_api_builds_a_redacted_zip(tmp_path, memory_keyring):
    credentials.set_master_password("master-pw-123")
    project_file = make_project(tmp_path, "shop")
    pid = register(project_file)
    logs = project_file.parent / odoo_conf.CONF_DIR / "logs"
    logs.mkdir(parents=True)
    (logs / "odoo.log").write_text(
        "".join(f"INFO line {i}\n" for i in range(600)) + "ERROR admin_passwd master-pw-123 rejected\n",
        encoding="utf-8",
    )
    (paths.logs_dir() / diagnostics.CORE_LOG).write_text("WARNING 500 X: boom (token=abcdef)\n", encoding="utf-8")
    dest = tmp_path / "diag.zip"

    with client_with() as c:
        r = c.post("/api/v1/diagnostics", json={"path": str(dest)}, headers=AUTH)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["path"] == str(dest) and out["size_bytes"] == dest.stat().st_size

    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist())
        assert {"about.json", "health.json", "settings.json", "versions.json", "projects.json", "jobs.json"} <= names
        assert {"README.txt", "logs/core.log"} <= names and set(out["files"]) == names
        odoo_log = next(n for n in names if n.startswith(f"logs/projects/{pid}-") and n.endswith("/odoo.log"))
        text = zf.read(odoo_log).decode()
        assert text.count("\n") == 500 and "master-pw-123" not in text and "admin_passwd *** rejected" in text
        assert "token=***" in zf.read("logs/core.log").decode()
        about = json.loads(zf.read("about.json"))
        assert about["odoodeck"] and about["os"]
        assert json.loads(zf.read("health.json"))[0]["id"] == "git"
        settings_out = json.loads(zf.read("settings.json"))
        assert settings_out["master_password_saved"] is True
        assert [p["id"] for p in json.loads(zf.read("projects.json"))] == [pid]
        assert all("master-pw-123" not in zf.read(n).decode() for n in names)


def test_api_default_path_and_bad_paths(tmp_path):
    with client_with() as c:
        r = c.post("/api/v1/diagnostics", json={}, headers=AUTH)
        assert r.status_code == 200, r.text
        assert r.json()["path"].startswith(str(paths.logs_dir()))
        r = c.post("/api/v1/diagnostics", json={"path": str(tmp_path / "diag.txt")}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "DIAGNOSTICS_PATH_INVALID")
        r = c.post("/api/v1/diagnostics", json={"path": str(tmp_path / "nope" / "d.zip")}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "DIAGNOSTICS_PATH_INVALID")


def test_one_broken_part_does_not_stop_the_zip(tmp_path, monkeypatch):
    def broken(**_):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(health, "run_all", broken)
    out = diagnostics.build(str(tmp_path / "d.zip"))
    with zipfile.ZipFile(out.path) as zf:
        assert "probe exploded" in json.loads(zf.read("health.json"))["error"]


def test_core_log_records_failures(tmp_path):
    diagnostics.setup_core_log()
    try:
        logging.getLogger("odoodeck.jobs").warning("job db.restore x failed: boom")
        with client_with() as c:
            c.get("/api/v1/projects/999", headers=AUTH)
        text = (paths.logs_dir() / diagnostics.CORE_LOG).read_text(encoding="utf-8")
        assert "job db.restore x failed: boom" in text and "404 PROJECT_NOT_FOUND" in text
    finally:
        for name in ("odoodeck", "uvicorn"):
            for handler in list(logging.getLogger(name).handlers):
                if isinstance(handler, logging.handlers.RotatingFileHandler):
                    handler.close()
                    logging.getLogger(name).removeHandler(handler)


def test_cli_writes_the_zip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(cli, ["diagnostics"])
    assert r.exit_code == 0, r.output
    assert len(list(tmp_path.glob("odoodeck-diagnostics-*.zip"))) == 1
    r = CliRunner().invoke(cli, ["diagnostics", "--out", "x.txt"])
    assert r.exit_code == 1 and ".zip" in r.output
