"""Destructive-action guards (T-38): roll back and restore over a database ask for its name.

Tests marked `pg` need ODOODECK_TEST_PG; they only touch odoodeck_scratch_* databases.
"""

import sys
from contextlib import closing
from pathlib import Path

import pytest
import test_db
from conftest import touch
from test_backups import FAKE_NEUTRALIZE, make_db, noop, wait
from test_db import AUTH, client_with, make_project, pg_only, register, rows
from typer.testing import CliRunner

from odoodeck import db, state
from odoodeck.cli.main import app as cli
from odoodeck.db import backups, snapshots
from odoodeck.workspace import odoo_conf, project_toml

pg, scratch = test_db.pg, test_db.scratch


def test_api_rollback_needs_the_name(tmp_path):
    register(make_project(tmp_path, "itr_dev"))
    with client_with() as c:
        for confirm in ("", "itr"):
            r = c.post("/api/v1/databases/itr_dev/snapshots/99/rollback", params={"confirm": confirm}, headers=AUTH)
            assert (r.status_code, r.json()["code"]) == (422, "CONFIRM_MISMATCH")
        r = c.post("/api/v1/databases/itr_dev/snapshots/99/rollback", params={"confirm": "itr_dev"}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (404, "SNAPSHOT_NOT_FOUND")


def test_cli_rollback_of_an_unknown_snapshot(tmp_path):
    register(make_project(tmp_path, "itr_dev"))
    result = CliRunner().invoke(cli, ["db", "rollback", "itr_dev", "99"], input="itr_dev\n")
    assert result.exit_code == 1 and "No snapshot 99" in result.output


# --- with a server -------------------------------------------------------------------------------------


def _with_snapshot(pg, name: str, tmp_path: Path) -> tuple[Path, int]:
    project_file = make_project(tmp_path, name)
    register(project_file)
    make_db(pg, name)
    data_dir = odoo_conf.data_dir(project_file, project_toml.read(project_file))
    snap = snapshots.take(pg, name, data_dir, noop, "first")
    with db.connect(pg, name) as conn:
        conn.execute("INSERT INTO ir_module_module VALUES ('sale', 'installed', NULL)")
    return data_dir, snap.id


@pg_only
def test_api_rollback_keeps_the_current_state_first(pg, scratch, tmp_path):
    name = scratch()
    data_dir, snap_id = _with_snapshot(pg, name, tmp_path)
    with client_with() as c:
        r = c.post(f"/api/v1/databases/{name}/snapshots/{snap_id}/rollback", params={"confirm": name}, headers=AUTH)
        assert r.status_code == 202, r.text
        job = wait(c, r.json()["id"])
    assert job["state"] == "done", job
    assert rows(pg, name) == ["base"]
    with closing(state.connect()) as conn:
        listed = {s.label: s for s in snapshots.list_snapshots(conn, name, data_dir)}
    before = listed["Before rollback"]
    assert before.source == "automatic"

    # rolling back to the "Before rollback" snapshot undoes the roll back; this time keep nothing
    with client_with() as c:
        r = c.post(
            f"/api/v1/databases/{name}/snapshots/{before.id}/rollback",
            params={"confirm": name, "snapshot": "false"},
            headers=AUTH,
        )
        job = wait(c, r.json()["id"])
    assert job["state"] == "done"
    assert rows(pg, name) == ["base", "sale"]
    with closing(state.connect()) as conn:
        assert len(snapshots.list_snapshots(conn, name, data_dir)) == 2
    snapshots.delete_all(pg, name, data_dir)


@pg_only
def test_cli_rollback_asks_for_the_name_and_keeps_the_state(pg, scratch, tmp_path):
    name = scratch()
    data_dir, snap_id = _with_snapshot(pg, name, tmp_path)
    result = CliRunner().invoke(cli, ["db", "rollback", name, str(snap_id)], input="wrong\n")
    assert result.exit_code == 1 and "Not rolled back" in result.output
    assert rows(pg, name) == ["base", "sale"]
    result = CliRunner().invoke(cli, ["db", "rollback", name, str(snap_id)], input=f"{name}\n")
    assert result.exit_code == 0, result.output
    assert "the state before is" in result.output and rows(pg, name) == ["base"]
    snapshots.delete_all(pg, name, data_dir)


@pg_only
def test_api_restore_over_an_existing_database(pg, scratch, tmp_path):
    source, target = scratch(), scratch()
    make_db(pg, source)
    archive = backups.backup(pg, source, tmp_path / "none", tmp_path, noop).path
    make_db(pg, target)
    with db.connect(pg, target) as conn:
        conn.execute("INSERT INTO ir_module_module VALUES ('old', 'installed', NULL)")
    old_store = odoo_conf.default_data_dir() / "filestore" / target
    touch(old_store / "ab" / "old", "old")

    body = {"file": archive, "name": target, "neutralize": False, "snapshot": False}
    with client_with() as c:
        r = c.post("/api/v1/databases/restore", json=body, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (409, "DB_EXISTS")
        assert r.json()["fix"]["action"] == "confirm"
        r = c.post("/api/v1/databases/restore", json={**body, "confirm": "nope"}, headers=AUTH)
        assert r.status_code == 409
        r = c.post("/api/v1/databases/restore", json={**body, "confirm": target}, headers=AUTH)
        assert r.status_code == 202, r.text
        job = wait(c, r.json()["id"])
        assert job["state"] == "done", job
        assert c.get(f"/api/v1/jobs/{job['id']}/restore", headers=AUTH).json()["replaced"] is True
    assert rows(pg, target) == ["base"]
    assert not old_store.exists()
    with db.connect(pg) as conn:
        assert not db.exists(conn, backups._aside(target))


@pg_only
def test_a_failed_restore_over_puts_the_old_database_back(pg, scratch, tmp_path, monkeypatch):
    source, target = scratch(), scratch()
    make_db(pg, source)
    archive = Path(backups.backup(pg, source, tmp_path / "none", tmp_path, noop).path)
    make_db(pg, target)
    with db.connect(pg, target) as conn:
        conn.execute("INSERT INTO ir_module_module VALUES ('old', 'installed', NULL)")
    store = tmp_path / "fs" / target
    touch(store / "ab" / "old", "old")

    neutralize = [sys.executable, str(touch(tmp_path / "fake-neutralize", FAKE_NEUTRALIZE))]
    monkeypatch.setenv("FAKE_ODOO_FAIL", "1")
    with pytest.raises(db.DbError) as err:
        backups._restore_over(pg, archive, target, store, noop, neutralize, None)
    assert err.value.code == "NEUTRALIZE_FAILED"
    assert rows(pg, target) == ["base", "old"]
    assert (store / "ab" / "old").read_text() == "old"
    with db.connect(pg) as conn:
        assert not db.exists(conn, backups._aside(target))


@pg_only
def test_cli_restore_over_needs_replace_and_the_name(pg, scratch, tmp_path):
    source, target = scratch(), scratch()
    make_db(pg, source)
    archive = backups.backup(pg, source, tmp_path / "none", tmp_path, noop).path
    make_db(pg, target)
    with db.connect(pg, target) as conn:
        conn.execute("INSERT INTO ir_module_module VALUES ('old', 'installed', NULL)")
    args = ["db", "restore", archive, "--name", target, "--no-neutralize", "--no-snapshot"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1 and "--replace" in result.output
    result = CliRunner().invoke(cli, [*args, "--replace"], input="wrong\n")
    assert result.exit_code == 1 and "Not restored" in result.output
    assert rows(pg, target) == ["base", "old"]
    result = CliRunner().invoke(cli, [*args, "--replace"], input=f"{target}\n")
    assert result.exit_code == 0, result.output
    assert "replaced" in result.output and rows(pg, target) == ["base"]
