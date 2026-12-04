from odoodeck import state


def test_schema_is_created_once(tmp_path):
    db = tmp_path / "state.db"
    state.connect(db).close()
    conn = state.connect(db)
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {
        "workspaces",
        "versions",
        "projects",
        "instances",
        "snapshots",
        "upgrade_baselines",
        "jobs",
        "settings",
    } <= tables
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "1"
