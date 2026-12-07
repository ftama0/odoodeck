"""Backup and restore (T-15). Tests marked `pg` need ODOODECK_TEST_PG; they only touch odoodeck_scratch_*."""

import json
import sys
import time
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
import test_db
from conftest import touch
from test_db import AUTH, client_with, make_project, pg_only, register, rows
from typer.testing import CliRunner

from odoodeck import db, state
from odoodeck.cli.main import app as cli
from odoodeck.db import backups, snapshots
from odoodeck.workspace import odoo_conf, project_toml

pg, scratch = test_db.pg, test_db.scratch  # fixtures shared with the database tests

# Stands in for `odoo-bin neutralize -c conf -d <db>`: leaves a mark the test can see.
FAKE_NEUTRALIZE = """
import os, sys
import psycopg
assert sys.argv[1] == "neutralize", sys.argv
host, port, user, password = os.environ["ODOODECK_TEST_PG"].split(":", 3)
name = sys.argv[sys.argv.index("-d") + 1]
if os.environ.get("FAKE_ODOO_FAIL"):
    print("THE DATABASE IS NOT NEUTRALIZED!", flush=True)
    sys.exit(1)
with psycopg.connect(host=host, port=port, user=user, password=password, dbname=name, autocommit=True) as pg:
    pg.execute("INSERT INTO ir_module_module VALUES ('neutralized', 'yes', NULL)")
"""


def noop(_f: float, _m: str) -> None:
    pass


def make_db(srv: db.Server, name: str) -> None:
    """A tiny database shaped like what OdooDeck reads from Odoo."""
    with db.connect(srv) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    with db.connect(srv, name) as conn:
        conn.execute("CREATE TABLE ir_module_module (name text, state text, latest_version text)")
        conn.execute("INSERT INTO ir_module_module VALUES ('base', 'installed', '18.0.1.3')")


# --- without a server ----------------------------------------------------------------------------------


def test_neutralize_goes_right_after_odoo_bin():
    cmd = ["py.exe", "odoo-bin", "-c", "odoo.conf"]
    assert backups.neutralize_command(cmd, "itr") == [
        "py.exe",
        "odoo-bin",
        "neutralize",
        "-c",
        "odoo.conf",
        "-d",
        "itr",
    ]


def test_default_name_is_the_file_name():
    assert backups.default_name(Path("C:/x/itr_2026-12-07_10-00-00.zip")) == "itr_2026-12-07_10-00-00"


def test_restore_rejects_files_that_are_not_backups(tmp_path):
    srv = db.Server("127.0.0.1", 1, "nobody", None)  # never reached: the file is checked first
    with pytest.raises(db.DbError) as err:
        backups.restore(srv, tmp_path / "missing.zip", "itr", tmp_path / "fs", noop)
    assert err.value.code == "BACKUP_NOT_FOUND"
    text = touch(tmp_path / "notes.dump", "hello")
    with pytest.raises(db.DbError) as err:
        backups.restore(srv, text, "itr", tmp_path / "fs", noop)
    assert err.value.code == "BACKUP_INVALID"
    with zipfile.ZipFile(tmp_path / "photos.zip", "w") as z:
        z.writestr("a.jpg", "x")
    with pytest.raises(db.DbError) as err:
        backups.restore(srv, tmp_path / "photos.zip", "itr", tmp_path / "fs", noop)
    assert err.value.code == "BACKUP_INVALID"


def test_filestore_entries_cannot_escape(tmp_path):
    with zipfile.ZipFile(tmp_path / "evil.zip", "w") as z:
        z.writestr("filestore/ab/ok", "fine")
        z.writestr("filestore/../../outside", "nope")
    with zipfile.ZipFile(tmp_path / "evil.zip") as z, pytest.raises(db.DbError) as err:
        backups._extract_filestore(z, tmp_path / "fs")
    assert err.value.code == "BACKUP_INVALID"
    assert not (tmp_path / "outside").exists()


def test_api_restore_checks_before_the_job(tmp_path):
    dump = touch(tmp_path / "itr.dump", "PGDMP")
    with client_with() as c:
        r = c.post("/api/v1/databases/restore", json={"file": str(tmp_path / "none.zip")}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (404, "BACKUP_NOT_FOUND")
        r = c.post("/api/v1/databases/restore", json={"file": str(dump)}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "NEUTRALIZE_NEEDS_PROJECT")
        r = c.post("/api/v1/databases/restore", json={"file": str(dump), "name": "bad name"}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "DB_NAME_INVALID")


def test_cli_restore_wants_a_project_to_neutralize(tmp_path):
    result = CliRunner().invoke(cli, ["db", "restore", str(touch(tmp_path / "itr.dump", "PGDMP"))])
    assert result.exit_code == 2 and "--no-neutralize" in result.output


# --- with a server -------------------------------------------------------------------------------------


@pytest.fixture
def fake_neutralize(tmp_path) -> list[str]:
    script = touch(tmp_path / "fake-neutralize", FAKE_NEUTRALIZE)
    return [sys.executable, str(script)]


@pg_only
def test_backup_then_restore_neutralized(pg, scratch, fake_neutralize, tmp_path):
    name, copy = scratch(), scratch()
    make_db(pg, name)
    store = tmp_path / "data" / "filestore" / name
    touch(store / "ab" / "abcdef", "attachment")

    out = backups.backup(pg, name, store, tmp_path / "backups", noop)
    archive = Path(out.path)
    assert archive.parent == tmp_path / "backups" and archive.name.startswith(name) and out.size > 0
    assert not list((tmp_path / "backups").glob("*.part"))
    with zipfile.ZipFile(archive) as z:
        assert {"dump.sql", "filestore/ab/abcdef", "manifest.json"} <= set(z.namelist())
        info = json.loads(z.read("manifest.json"))
    assert (info["odoo_dump"], info["db_name"], info["version"]) == ("1", name, "18.0")
    assert info["modules"] == {"base": "18.0.1.3"}

    copy_store = tmp_path / "data" / "filestore" / copy
    backups.restore(pg, archive, copy, copy_store, noop, neutralize=fake_neutralize)
    assert rows(pg, copy) == ["base", "neutralized"]
    assert (copy_store / "ab" / "abcdef").read_text() == "attachment"

    with pytest.raises(db.DbError) as err:
        backups.restore(pg, archive, copy, tmp_path / "other", noop)
    assert err.value.code == "DB_EXISTS"


@pg_only
def test_failed_neutralize_leaves_nothing(pg, scratch, fake_neutralize, tmp_path, monkeypatch):
    name, copy = scratch(), scratch()
    make_db(pg, name)
    archive = Path(backups.backup(pg, name, tmp_path / "none", tmp_path, noop).path)
    monkeypatch.setenv("FAKE_ODOO_FAIL", "1")
    with pytest.raises(db.DbError) as err:
        backups.restore(pg, archive, copy, tmp_path / "fs" / copy, noop, neutralize=fake_neutralize)
    assert err.value.code == "NEUTRALIZE_FAILED" and "NOT NEUTRALIZED" in (err.value.detail or "")
    with db.connect(pg) as conn:
        assert not db.exists(conn, copy)
    assert not (tmp_path / "fs" / copy).exists()


@pg_only
def test_restore_a_custom_format_dump(pg, scratch, tmp_path):
    name, copy = scratch(), scratch()
    make_db(pg, name)
    dump = tmp_path / f"{name}.dump"
    backups._run(
        [backups.pg_tool("pg_dump"), "-Fc", "--no-owner", f"--file={dump}", name],
        pg,
        "pg_dump",
        backups.procs.run_lines,
    )
    backups.restore(pg, dump, copy, tmp_path / "fs" / copy, noop)
    assert rows(pg, copy) == ["base"]


@pg_only
def test_restore_flow_links_snapshots_and_places_the_filestore(pg, scratch, tmp_path):
    name, copy = scratch(), scratch()
    make_db(pg, name)
    touch(tmp_path / "src_fs" / "ab" / "f", "x")
    archive = Path(backups.backup(pg, name, tmp_path / "src_fs", tmp_path, noop).path)
    project_file = make_project(tmp_path, None)
    pid = register(project_file)

    out = backups.restore_flow(pg, archive, copy, noop, (pid, project_file), neutralize=False)
    assert (out.linked, out.neutralized) == (True, False) and out.snapshot_id
    assert project_toml.read(project_file).database.name == copy
    data_dir = odoo_conf.data_dir(project_file, project_toml.read(project_file))
    assert (data_dir / "filestore" / copy / "ab" / "f").read_text() == "x"
    with closing(state.connect()) as conn:
        (snap,) = snapshots.list_snapshots(conn, copy, data_dir)
        assert (snap.label, snap.source, snap.has_filestore) == ("After restore", "automatic", True)
        listed = {d.name: d for d in db.list_databases(pg, conn)}
    assert listed[copy].project_id == pid and listed[copy].snapshots == 1

    # the CLI backs up into the linked project's folder
    result = CliRunner().invoke(cli, ["db", "backup", copy])
    assert result.exit_code == 0, result.output
    assert list((project_file.parent / "backups").glob(f"{copy}_*.zip"))
    snapshots.delete_all(pg, copy, data_dir)


def wait(c, job_id: str) -> dict:
    for _ in range(300):
        job = c.get(f"/api/v1/jobs/{job_id}", headers=AUTH).json()
        if job["state"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def test_job_results_need_the_right_kind_of_job():
    with client_with() as c:
        r = c.get("/api/v1/jobs/nope/backup", headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (404, "JOB_NOT_FOUND")


@pg_only
def test_api_backup_and_restore(pg, scratch, tmp_path):
    name, copy = scratch(), scratch()
    make_db(pg, name)
    with client_with() as c:
        job = c.post(f"/api/v1/databases/{name}/backup", headers=AUTH).json()
        assert wait(c, job["id"])["state"] == "done"
        out = c.get(f"/api/v1/jobs/{job['id']}/backup", headers=AUTH).json()
        assert Path(out["path"]).is_file()

        body = {"file": out["path"], "name": copy, "neutralize": False}
        job = c.post("/api/v1/databases/restore", json=body, headers=AUTH).json()
        assert wait(c, job["id"])["state"] == "done"
        result = c.get(f"/api/v1/jobs/{job['id']}/restore", headers=AUTH).json()
        assert (result["name"], result["linked"], result["neutralized"]) == (copy, False, False)
        assert c.get(f"/api/v1/jobs/{job['id']}/backup", headers=AUTH).status_code == 404
    assert rows(pg, copy) == ["base"]
    snapshots.delete_all(pg, copy, odoo_conf.default_data_dir())
