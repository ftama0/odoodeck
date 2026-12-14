"""Local runtime state in SQLite (see spec: Workspace layout and data)."""

import sqlite3
from pathlib import Path

from odoodeck import paths

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workspaces (
    id INTEGER PRIMARY KEY, root TEXT NOT NULL UNIQUE, last_opened TEXT
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY, version TEXT NOT NULL, edition TEXT NOT NULL,
    source_path TEXT NOT NULL UNIQUE, enterprise_path TEXT, git_head TEXT, python TEXT
);
CREATE TABLE IF NOT EXISTS version_checks (
    path TEXT PRIMARY KEY, behind INTEGER, checked_at TEXT NOT NULL, error_code TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY, toml_path TEXT NOT NULL UNIQUE, http_port INTEGER, gevent_port INTEGER
);
CREATE TABLE IF NOT EXISTS instances (
    project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    pid INTEGER, http_port INTEGER, gevent_port INTEGER, started_at TEXT, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY, db_name TEXT NOT NULL, snapshot_db TEXT NOT NULL UNIQUE, label TEXT,
    source TEXT NOT NULL, size_bytes INTEGER, created_at TEXT NOT NULL, copy_dir TEXT
);
CREATE TABLE IF NOT EXISTS upgrade_baselines (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    db_name TEXT NOT NULL, repo_path TEXT NOT NULL, commit_sha TEXT NOT NULL,
    PRIMARY KEY (project_id, db_name, repo_path)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0,
    message TEXT, log_path TEXT, created_at TEXT NOT NULL, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or paths.state_db(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # 0.1.11: snapshots name their filestore folder (NULL marks the older snapshots/<id> layout)
    if "copy_dir" not in {r[1] for r in conn.execute("PRAGMA table_info(snapshots)")}:
        conn.execute("ALTER TABLE snapshots ADD COLUMN copy_dir TEXT")
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.commit()
