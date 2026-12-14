"""Databases (T-13) and snapshots (T-14).

Tests marked `pg` need a server: ODOODECK_TEST_PG=host:port:user:password (CI starts one).

They only ever create and drop databases named odoodeck_scratch_*.
"""

import json
import os
import shutil
import sys
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from conftest import touch
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from odoodeck import credentials, db, settings, state
from odoodeck.api import create_app
from odoodeck.cli.main import app as cli
from odoodeck.db import snapshots
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager
from odoodeck.runner import InstanceInfo
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ProjectToml, TomlDatabase, TomlPaths

TOKEN = "t0k3n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PG = os.environ.get("ODOODECK_TEST_PG")
pg_only = pytest.mark.skipif(not PG, reason="needs ODOODECK_TEST_PG=host:port:user:password")

# Stands in for odoo-bin: creates the database and the one row OdooDeck reads, like `-i base` would.
FAKE_ODOO = """
import os, sys
import psycopg
host, port, user, password = os.environ["ODOODECK_TEST_PG"].split(":", 3)
name = sys.argv[sys.argv.index("-d") + 1]
print("2026-12-07 10:00:00,000 1 INFO ? odoo.modules.loading: loading 1 modules...", flush=True)
with psycopg.connect(host=host, port=port, user=user, password=password, dbname="postgres", autocommit=True) as pg:
    pg.execute(f'CREATE DATABASE "{name}"')
with psycopg.connect(host=host, port=port, user=user, password=password, dbname=name, autocommit=True) as pg:
    pg.execute("CREATE TABLE ir_module_module (name text, state text, latest_version text)")
    pg.execute("INSERT INTO ir_module_module VALUES ('base', 'installed', '18.0.1.3')")
if os.environ.get("FAKE_ODOO_FAIL"):
    print("psycopg2.errors.SomethingBroke: boom", flush=True)
    sys.exit(3)
"""


def register(project_file: Path) -> int:
    with closing(state.connect()) as conn, conn:
        return int(conn.execute("INSERT INTO projects (toml_path) VALUES (?)", (str(project_file),)).lastrowid)


def make_project(tmp_path: Path, database: str | None, version: str = "18.0") -> Path:
    path = tmp_path / f"proj_{uuid.uuid4().hex[:6]}" / "project.toml"
    path.parent.mkdir(parents=True)
    project_toml.write(
        ProjectToml(
            name=path.parent.name,
            odoo_version=version,
            paths=TomlPaths(odoo="../src", data_dir="data"),
            database=TomlDatabase(name=database),
        ),
        path,
    )
    return path


def set_state(project_id: int, state_: str) -> None:
    with closing(state.connect()) as conn, conn:
        conn.execute("INSERT INTO instances (project_id, state) VALUES (?, ?)", (project_id, state_))


# --- without a server ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["itr_dev", "odoo-18.copy", "A1"])
def test_good_names(name):
    db.check_name(name)


@pytest.mark.parametrize("name", ["", ".hidden", "with space", "a;drop", "x" * 64, "itr__snap_1"])
def test_bad_names(name):
    with pytest.raises(db.DbError) as err:
        db.check_name(name)
    assert err.value.code == "DB_NAME_INVALID"


def test_series_and_demo_args():
    assert db.series("18.0.1.3") == "18.0"
    assert db.series("saas~17.4.1.0") == "saas~17.4"
    assert db.series(None) is None
    assert db.demo_args(18, demo=False) == ["--without-demo=all"]
    assert db.demo_args(18, demo=True) == []
    assert db.demo_args(19, demo=False) == []
    assert db.demo_args(19, demo=True) == ["--with-demo"]


def test_tree_size(tmp_path):
    touch(tmp_path / "fs" / "ab" / "1", "x" * 10)
    touch(tmp_path / "fs" / "cd" / "2", "y" * 5)
    assert db.tree_size(tmp_path / "fs") == 15
    assert db.tree_size(tmp_path / "missing") == 0


def test_unreachable_server():
    with pytest.raises(db.DbError) as err:
        db.connect(db.Server("127.0.0.1", 1, "nobody", None))
    assert err.value.code == "PG_UNREACHABLE"


def test_links_and_in_use(tmp_path):
    pid = register(make_project(tmp_path, "itr_dev"))
    register(make_project(tmp_path, None))
    with closing(state.connect()) as conn:
        link = db.links(conn)["itr_dev"]
        assert link.project_id == pid and link.data_dir.name == "data"
        assert db.filestore("itr_dev", link) == link.data_dir / "filestore" / "itr_dev"
        assert db.in_use_by(conn, "itr_dev") is None
    set_state(pid, "running")
    with closing(state.connect()) as conn:
        assert db.in_use_by(conn, "itr_dev").project_id == pid  # type: ignore[union-attr]


class BusyRunner:
    """Every project reports a running instance."""

    def info(self, project_id: int) -> InstanceInfo:
        return InstanceInfo(project_id=project_id, state="running")

    def stop_all(self) -> None:
        pass


def client_with(runner=None) -> TestClient:
    bus = EventBus()
    app = create_app(TOKEN, bus, JobManager(bus), {"127.0.0.1:8765"}, runner=runner)
    return TestClient(app, base_url="http://127.0.0.1:8765")


def test_api_drop_needs_confirmation_and_a_stopped_project(tmp_path):
    register(make_project(tmp_path, "itr_dev"))
    with client_with(BusyRunner()) as c:
        r = c.delete("/api/v1/databases/itr_dev", headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "CONFIRM_MISMATCH")
        r = c.delete("/api/v1/databases/itr_dev?confirm=itr_dev", headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (409, "DB_IN_USE")


def test_api_reports_an_unreachable_server():
    settings.put(db.PG_HOST, "127.0.0.1")
    settings.put(db.PG_PORT, "1")
    with client_with() as c:
        r = c.get("/api/v1/databases", headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (503, "PG_UNREACHABLE")


def test_api_rejects_a_bad_name_before_the_job(tmp_path):
    pid = register(make_project(tmp_path, None))
    with client_with() as c:
        r = c.post("/api/v1/databases", json={"name": "bad name", "project_id": pid}, headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (422, "DB_NAME_INVALID")


def test_cli_drop_refuses_a_database_in_use(tmp_path):
    pid = register(make_project(tmp_path, "itr_dev"))
    set_state(pid, "running")
    result = CliRunner().invoke(cli, ["db", "drop", "itr_dev", "--yes"])
    assert result.exit_code == 1 and "Stop it first" in result.output


# --- with a server -------------------------------------------------------------------------------------


@pytest.fixture
def pg():
    host, port, user, password = PG.split(":", 3)  # type: ignore[union-attr]
    settings.put(db.PG_HOST, host)
    settings.put(db.PG_PORT, port)
    settings.put(credentials.PG_USER, user)
    credentials.set_pg_password(user, password)
    return db.server()


@pytest.fixture
def scratch(pg):
    names: list[str] = []

    def make() -> str:
        names.append(f"odoodeck_scratch_{uuid.uuid4().hex[:10]}")
        return names[-1]

    yield make
    with db.connect(pg) as conn:
        for row in conn.execute("SELECT datname FROM pg_database WHERE datname LIKE 'odoodeck_scratch_%'"):
            if any(row[0].startswith(n) for n in names):
                db._drop(conn, row[0])


@pytest.fixture
def fake_odoo(tmp_path) -> list[str]:
    script = touch(tmp_path / "fake-odoo-bin", FAKE_ODOO)
    return [sys.executable, str(script)]


@pg_only
def test_create_list_and_drop(pg, scratch, fake_odoo, tmp_path):
    name = scratch()
    project_file = make_project(tmp_path, name)
    pid = register(project_file)
    messages: list[str] = []
    db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: messages.append(m))
    assert "loading 1 modules..." in messages

    store = project_file.parent / "data" / "filestore" / name
    touch(store / "ab" / "file", "x" * 100)
    with closing(state.connect()) as conn:
        row = next(d for d in db.list_databases(pg, conn) if d.name == name)
    assert (row.odoo_version, row.project_id, row.mismatch, row.filestore_size) == ("18.0", pid, False, 100)
    assert row.size > 0

    with pytest.raises(db.DbError) as err:
        db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    assert err.value.code == "DB_EXISTS"

    db.drop(pg, name, store)
    assert not store.exists()
    with db.connect(pg) as conn:
        assert not db.exists(conn, name)


@pg_only
def test_failed_create_leaves_nothing(pg, scratch, fake_odoo, tmp_path, monkeypatch):
    name = scratch()
    monkeypatch.setenv("FAKE_ODOO_FAIL", "1")
    with pytest.raises(db.DbError) as err:
        db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    assert err.value.code == "CREATE_FAILED" and "SomethingBroke" in (err.value.detail or "")
    with db.connect(pg) as conn:
        assert not db.exists(conn, name)


@pg_only
def test_version_mismatch_is_flagged(pg, scratch, fake_odoo, tmp_path):
    name = scratch()
    register(make_project(tmp_path, name, version="17.0"))
    db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    with closing(state.connect()) as conn:
        row = next(d for d in db.list_databases(pg, conn) if d.name == name)
    assert row.mismatch and (row.odoo_version, row.project_version) == ("18.0", "17.0")


@pg_only
def test_wrong_password_is_named(pg):
    with pytest.raises(db.DbError) as err:
        db.connect(db.Server(pg.host, pg.port, pg.user, "definitely-wrong"))
    assert err.value.code == "PG_AUTH_FAILED"


# --- snapshots (T-14) ----------------------------------------------------------------------------------


def test_api_snapshot_of_a_running_database_needs_force(tmp_path):
    register(make_project(tmp_path, "itr_dev"))
    with client_with(BusyRunner()) as c:
        r = c.post("/api/v1/databases/itr_dev/snapshots", json={}, headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (409, "DB_IN_USE")
    assert r.json()["fix"]["action"] == "force"


def test_api_rollback_of_an_unknown_snapshot_is_404(tmp_path):
    register(make_project(tmp_path, "itr_dev"))
    with client_with() as c:
        assert c.get("/api/v1/databases/itr_dev/snapshots", headers=AUTH).json() == []
        r = c.post("/api/v1/databases/itr_dev/snapshots/99/rollback?confirm=itr_dev", headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (404, "SNAPSHOT_NOT_FOUND")
        r = c.delete("/api/v1/databases/itr_dev/snapshots/99", headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (404, "SNAPSHOT_NOT_FOUND")


def test_cli_snapshot_and_rollback_refuse_a_database_in_use(tmp_path):
    pid = register(make_project(tmp_path, "itr_dev"))
    set_state(pid, "running")
    result = CliRunner().invoke(cli, ["db", "snapshot", "itr_dev"])
    assert result.exit_code == 3 and "--force" in result.output
    result = CliRunner().invoke(cli, ["db", "rollback", "itr_dev", "1", "--yes"])
    assert result.exit_code == 1 and "Stop it first" in result.output


def rows(srv: db.Server, name: str) -> list[str]:
    with db.connect(srv, name) as conn:
        return [r[0] for r in conn.execute("SELECT name FROM ir_module_module ORDER BY name")]


@pg_only
def test_snapshot_rollback_and_delete(pg, scratch, fake_odoo, tmp_path):
    name = scratch()
    project_file = make_project(tmp_path, name)
    register(project_file)
    db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    data_dir = project_file.parent / "data"
    store = data_dir / "filestore" / name
    touch(store / "ab" / "kept", "before")

    snap = snapshots.take(pg, name, data_dir, lambda f, m: None, "before sale")
    assert (snap.label, snap.source, snap.has_filestore) == ("before sale", "manual", True)
    assert snap.size > 0 and snap.snapshot_db.startswith(name)
    with closing(state.connect()) as conn:
        listed = {d.name: d for d in db.list_databases(pg, conn)}
        assert [s.id for s in snapshots.list_snapshots(conn, name, data_dir)] == [snap.id]
    assert listed[name].snapshots == 1 and snap.snapshot_db not in listed

    # change both halves, then roll back
    with db.connect(pg, name) as conn:
        conn.execute("INSERT INTO ir_module_module VALUES ('sale', 'installed', '18.0.1.0')")
    touch(store / "ab" / "kept", "after")
    touch(store / "cd" / "new", "x")
    assert rows(pg, name) == ["base", "sale"]

    steps: list[str] = []
    snapshots.rollback(pg, name, snap.id, data_dir, lambda f, m: steps.append(m))
    assert rows(pg, name) == ["base"]
    assert (store / "ab" / "kept").read_text() == "before" and not (store / "cd").exists()
    assert steps[-1] == "Rolled back"
    assert not (data_dir / "filestore" / f"{name}__snap_undo").exists()
    with db.connect(pg) as conn:
        assert not db.exists(conn, f"{name}__snap_undo") and db.exists(conn, snap.snapshot_db)

    # a second roll back from the same snapshot works too
    snapshots.rollback(pg, name, snap.id, data_dir, lambda f, m: None)
    assert rows(pg, name) == ["base"]

    snapshots.delete(pg, name, snap.id, data_dir)
    with db.connect(pg) as conn:
        assert not db.exists(conn, snap.snapshot_db)
    assert not snapshots.copy_dir(data_dir, snap.snapshot_db).exists()
    with closing(state.connect()) as conn:
        assert snapshots.list_snapshots(conn, name, data_dir) == []


@pg_only
def test_snapshot_leaves_folders_and_databases_it_did_not_make(pg, scratch, fake_odoo, tmp_path):
    """The Odoo data dir is shared by every OdooDeck home on the PC, and snapshot ids restart in each one: a
    snapshot must step around what another home made, never fail on it or delete it."""
    name = scratch()
    project_file = make_project(tmp_path, name)
    register(project_file)
    db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    data_dir = project_file.parent / "data"
    touch(data_dir / "filestore" / name / "ab" / "kept", "ours")
    # what another home left behind: its snapshot 1 (old folder layout) and a database with our first name
    foreign_folder = touch(data_dir / "snapshots" / "1" / "ab" / "theirs", "theirs").parent.parent
    foreign_db = f"{name}{db.SNAP_MARK}1"
    with db.connect(pg) as conn:
        snapshots.clone(conn, name, foreign_db)
    touch(data_dir / "snapshots" / f"{name}{db.SNAP_MARK}1" / "x", "theirs too")

    snap = snapshots.take(pg, name, data_dir, lambda f, m: None)

    assert snap.id == 1 and snap.has_filestore
    assert snap.snapshot_db not in (foreign_db, f"{name}{db.SNAP_MARK}1")
    assert (foreign_folder / "ab" / "theirs").read_text() == "theirs"
    assert (data_dir / "snapshots" / f"{name}{db.SNAP_MARK}1" / "x").read_text() == "theirs too"
    with db.connect(pg) as conn:
        assert db.exists(conn, foreign_db) and db.exists(conn, snap.snapshot_db)
    assert (snapshots.copy_dir(data_dir, snap.snapshot_db) / "ab" / "kept").read_text() == "ours"

    snapshots.delete(pg, name, snap.id, data_dir)
    assert (foreign_folder / "ab" / "theirs").exists()
    with db.connect(pg) as conn:
        assert db.exists(conn, foreign_db)


@pg_only
def test_snapshots_before_0_1_11_keep_their_folder_and_new_ones_without_a_filestore_ignore_it(
    pg, scratch, fake_odoo, tmp_path
):
    name = scratch()
    project_file = make_project(tmp_path, name)
    register(project_file)
    db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    data_dir = project_file.parent / "data"
    store = data_dir / "filestore" / name
    touch(store / "ab" / "kept", "before")

    # an older snapshot: folder snapshots/<id>, copy_dir NULL
    old = snapshots.take(pg, name, data_dir, lambda f, m: None)
    snapshots.copy_dir(data_dir, old.snapshot_db).rename(data_dir / "snapshots" / str(old.id))
    with closing(state.connect()) as conn, conn:
        conn.execute("UPDATE snapshots SET copy_dir = NULL WHERE id = ?", (old.id,))
        assert snapshots.list_snapshots(conn, name, data_dir)[0].has_filestore
    touch(store / "ab" / "kept", "after")
    snapshots.rollback(pg, name, old.id, data_dir, lambda f, m: None)
    assert (store / "ab" / "kept").read_text() == "before"
    snapshots.delete(pg, name, old.id, data_dir)
    assert not (data_dir / "snapshots" / str(old.id)).exists()

    # a new snapshot of a database with no filestore never reads another home's snapshots/<id>
    shutil.rmtree(store)
    new = snapshots.take(pg, name, data_dir, lambda f, m: None)
    foreign = touch(data_dir / "snapshots" / str(new.id) / "ab" / "kept", "theirs")
    with closing(state.connect()) as conn:
        assert not snapshots.list_snapshots(conn, name, data_dir)[0].has_filestore
    snapshots.rollback(pg, name, new.id, data_dir, lambda f, m: None)
    assert not store.exists()
    snapshots.delete(pg, name, new.id, data_dir)
    assert foreign.read_text() == "theirs"


@pg_only
def test_failed_snapshot_removes_only_what_it_made(pg, scratch, fake_odoo, tmp_path, monkeypatch):
    name = scratch()
    project_file = make_project(tmp_path, name)
    register(project_file)
    db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    data_dir = project_file.parent / "data"
    touch(data_dir / "filestore" / name / "ab" / "kept", "ours")
    foreign = touch(data_dir / "snapshots" / "1" / "theirs", "theirs")

    def broken_copy(src, dst):
        Path(dst).mkdir(parents=True)
        raise OSError("disk full")

    monkeypatch.setattr(snapshots.shutil, "copytree", broken_copy)
    with pytest.raises(OSError):
        snapshots.take(pg, name, data_dir, lambda f, m: None)

    assert foreign.read_text() == "theirs"
    assert [p.name for p in (data_dir / "snapshots").iterdir()] == ["1"]
    with db.connect(pg) as conn:
        left = [r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname LIKE %s", (f"{name}%",))]
    assert left == [name]
    with closing(state.connect()) as conn:
        assert snapshots.list_snapshots(conn, name, data_dir) == []


@pg_only
def test_snapshot_of_a_missing_database_leaves_nothing(pg, scratch, tmp_path):
    name = scratch()
    with pytest.raises(db.DbError) as err:
        snapshots.take(pg, name, tmp_path, lambda f, m: None)
    assert err.value.code == "DB_NOT_FOUND"
    with closing(state.connect()) as conn:
        assert snapshots.list_snapshots(conn, name, tmp_path) == []


@pg_only
def test_cli_snapshot_list_and_drop_removes_snapshots(pg, scratch, fake_odoo, tmp_path):
    name = scratch()
    project_file = make_project(tmp_path, name)
    register(project_file)
    db.create(pg, name, fake_odoo, tmp_path, 18, lambda f, m: None)
    touch(project_file.parent / "data" / "filestore" / name / "ab" / "f", "x")

    result = CliRunner().invoke(cli, ["db", "snapshot", name, "-m", "first"])
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(cli, ["db", "snapshots", name, "--json"])
    (snap,) = json.loads(result.output)
    assert snap["label"] == "first"
    result = CliRunner().invoke(cli, ["db", "rollback", name, str(snap["id"]), "--yes"])
    assert result.exit_code == 0, result.output

    result = CliRunner().invoke(cli, ["db", "drop", name, "--yes"])
    assert result.exit_code == 0, result.output
    with db.connect(pg) as conn:
        assert not db.exists(conn, snap["snapshot_db"])
    assert not (project_file.parent / "data" / "snapshots" / str(snap["id"])).exists()


def test_server_logs_in_as_a_projects_own_db_user(monkeypatch):
    monkeypatch.setattr(credentials, "pg_password", lambda user: f"pw-{user}")
    srv = db.server(user="odoo")
    assert (srv.user, srv.password) == ("odoo", "pw-odoo")
