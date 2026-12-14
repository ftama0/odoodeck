import sqlite3

from fastapi.testclient import TestClient

from odoodeck import state, state_repair
from odoodeck.api import create_app
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager

TOML = [rf"D:\work\p{i}\project.toml" for i in (1, 2, 3)]


def _seed(db):
    conn = state.connect(db)
    conn.executemany(
        "INSERT INTO projects (id, toml_path, http_port) VALUES (?, ?, ?)",
        [(i + 4, t, 8069 + i) for i, t in enumerate(TOML)],
    )
    conn.execute(
        "INSERT INTO snapshots (db_name, snapshot_db, label, source, size_bytes, created_at) "
        "VALUES ('itr', 'itr__snap_1', 'Before upgrade', 'automatic', 10, '2026-12-11T06:07:33+00:00')"
    )
    conn.commit()
    conn.close()


def _empty_projects_table(db):
    """The damage seen in the field: the projects table reads empty while its UNIQUE index still lists every row."""
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE husk (id INTEGER PRIMARY KEY, toml_path TEXT, http_port INTEGER, gevent_port INTEGER)")
    root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'husk'").fetchone()[0]
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute("UPDATE sqlite_master SET rootpage = ? WHERE name = 'projects'", (root,))
    conn.execute("DELETE FROM sqlite_master WHERE name = 'husk'")
    conn.commit()
    conn.close()


def test_check_finds_no_problem_in_a_healthy_file(tmp_path):
    db = tmp_path / "state.db"
    _seed(db)
    assert state_repair.check(db) == []


def test_check_finds_a_table_that_lost_its_rows(tmp_path):
    db = tmp_path / "state.db"
    _seed(db)
    _empty_projects_table(db)
    assert state_repair.check(db)


def test_check_finds_a_file_that_is_not_a_database(tmp_path):
    db = tmp_path / "state.db"
    db.write_bytes(b"not a database " * 300)
    assert state_repair.check(db)


def test_repair_leaves_a_healthy_file_alone(tmp_path):
    db = tmp_path / "state.db"
    _seed(db)
    before = db.read_bytes()
    assert state_repair.repair_on_start(db) is None
    assert db.read_bytes() == before
    assert not (tmp_path / "damaged").exists()


def test_repair_does_nothing_without_a_file(tmp_path):
    assert state_repair.repair_on_start(tmp_path / "state.db") is None


def test_repair_keeps_a_backup_and_recovers_rows_from_the_index(tmp_path):
    db = tmp_path / "state.db"
    _seed(db)
    _empty_projects_table(db)

    notice = state_repair.repair_on_start(db)

    assert notice is not None and not notice.fresh
    assert notice.problems
    assert notice.recovered["projects"] == 3
    backup = tmp_path / "damaged"
    assert notice.backup.startswith(str(backup))
    assert (next(backup.iterdir()) / "state.db").is_file()
    assert state_repair.check(db) == []
    conn = state.connect(db)
    assert [tuple(r) for r in conn.execute("SELECT id, toml_path FROM projects ORDER BY id")] == [
        (i + 4, t) for i, t in enumerate(TOML)
    ]
    assert conn.execute("SELECT snapshot_db FROM snapshots").fetchall()[0][0] == "itr__snap_1"
    conn.close()


def test_repair_starts_fresh_when_nothing_can_be_read(tmp_path):
    db = tmp_path / "state.db"
    db.write_bytes(b"not a database " * 300)

    notice = state_repair.repair_on_start(db)

    assert notice is not None and notice.fresh
    assert notice.recovered == {}
    assert (next((tmp_path / "damaged").iterdir()) / "state.db").read_bytes().startswith(b"not a database")
    conn = state.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
    conn.close()


def _client(notice):
    bus = EventBus()
    app = create_app("t", bus, JobManager(bus), {"127.0.0.1:8765"}, state_notice=notice)
    return TestClient(app, base_url="http://127.0.0.1:8765")


def test_api_reports_no_repair_by_default():
    with _client(None) as client:
        r = client.get("/api/v1/state/repair", headers={"Authorization": "Bearer t"})
    assert r.status_code == 200
    assert r.json() is None


def test_api_reports_the_repair_made_at_start():
    notice = state_repair.RepairNotice(
        problems=["wrong # of entries"], backup=r"C:\x\damaged\1", recovered={"projects": 8}, fresh=False
    )
    with _client(notice) as client:
        r = client.get("/api/v1/state/repair", headers={"Authorization": "Bearer t"})
    assert r.json() == {
        "problems": ["wrong # of entries"],
        "backup": r"C:\x\damaged\1",
        "recovered": {"projects": 8},
        "fresh": False,
    }
