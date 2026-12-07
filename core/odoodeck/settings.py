"""User settings kept in state.db (key/value)."""

import sqlite3
from contextlib import closing

from odoodeck import state

PG_BIN = "pg_bin"


def get(key: str, conn: sqlite3.Connection | None = None) -> str | None:
    if conn is None:
        with closing(state.connect()) as own:
            return get(key, own)
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else None


def put(key: str, value: str, conn: sqlite3.Connection | None = None) -> None:
    if conn is None:
        with closing(state.connect()) as own:
            put(key, value, own)
            return
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
