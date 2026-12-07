"""Snapshots: a template copy of the database inside PostgreSQL plus a copy of its filestore (spec: Databases).

Roll back never drops the current database first: it moves it aside, builds the new one from the snapshot,
and only then drops the old copy, so a failure part way leaves the database as it was.
"""

import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import psycopg
from psycopg import sql
from pydantic import BaseModel

from odoodeck import state
from odoodeck.db import SNAP_MARK, DbError, Server, connect, exists, terminate, tree_size

Source = Literal["manual", "automatic"]
Progress = Callable[[float, str], None]
PREFIX = 40  # PostgreSQL cuts names at 63 bytes; keep room for "__snap_<id>"

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class SnapshotOut(BaseModel):
    id: int
    db_name: str
    snapshot_db: str
    label: str | None
    source: str
    size: int
    created_at: str
    has_filestore: bool


def copy_dir(data_dir: Path, snapshot_id: int) -> Path:
    return data_dir / "snapshots" / str(snapshot_id)


def _lock(name: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(name, threading.Lock())


def _busy(name: str) -> DbError:
    return DbError("DB_BUSY", f"Another snapshot or roll back of {name} is running")


def clone(pg: psycopg.Connection, source: str, target: str) -> None:
    """CREATE DATABASE target TEMPLATE source. The source must have no other sessions, so close them first;
    Odoo's crons may reconnect in between, hence the retries."""
    for attempt in range(6):
        terminate(pg, source)
        try:
            pg.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(target), sql.Identifier(source)))
            return
        except psycopg.errors.ObjectInUse as exc:
            if attempt == 5:
                raise DbError(
                    "DB_BUSY", f"{source} keeps getting new connections", "Stop the instance using it and try again."
                ) from exc
            time.sleep(0.5)


def _row(conn: sqlite3.Connection, name: str, snapshot_id: int) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM snapshots WHERE id = ? AND db_name = ?", (snapshot_id, name)
    ).fetchone()
    if row is None:
        raise DbError("SNAPSHOT_NOT_FOUND", f"No snapshot {snapshot_id} of {name}")
    return row


def _out(row: sqlite3.Row, data_dir: Path) -> SnapshotOut:
    return SnapshotOut(
        id=row["id"],
        db_name=row["db_name"],
        snapshot_db=row["snapshot_db"],
        label=row["label"],
        source=row["source"],
        size=row["size_bytes"] or 0,
        created_at=row["created_at"],
        has_filestore=copy_dir(data_dir, row["id"]).is_dir(),
    )


def list_snapshots(conn: sqlite3.Connection, name: str, data_dir: Path) -> list[SnapshotOut]:
    rows = conn.execute("SELECT * FROM snapshots WHERE db_name = ? ORDER BY id DESC", (name,)).fetchall()
    return [_out(r, data_dir) for r in rows]


def take(
    srv: Server,
    name: str,
    data_dir: Path,
    progress: Progress,
    label: str | None = None,
    source: Source = "manual",
) -> SnapshotOut:
    lock = _lock(name)
    if not lock.acquire(blocking=False):
        raise _busy(name)
    try:
        with closing(state.connect()) as conn:
            with conn:
                snapshot_id = int(
                    conn.execute(  # type: ignore[arg-type]
                        "INSERT INTO snapshots (db_name, snapshot_db, label, source, created_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            name,
                            f"pending-{time.time_ns()}",
                            label,
                            source,
                            datetime.now(UTC).isoformat(timespec="seconds"),
                        ),
                    ).lastrowid
                )
            target = f"{name[:PREFIX]}{SNAP_MARK}{snapshot_id}"
            try:
                progress(0.1, "Copying the database")
                with connect(srv) as pg:
                    if not exists(pg, name):
                        raise DbError("DB_NOT_FOUND", f"No database {name}")
                    clone(pg, name, target)
                    size = int(pg.execute("SELECT pg_database_size(%s)", (target,)).fetchone()[0])  # type: ignore[index]
                store = data_dir / "filestore" / name
                if store.is_dir():
                    progress(0.6, "Copying the filestore")
                    shutil.copytree(store, copy_dir(data_dir, snapshot_id))
                    size += tree_size(copy_dir(data_dir, snapshot_id))
            except BaseException:
                with conn:
                    conn.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))
                _drop_quietly(srv, target)
                shutil.rmtree(copy_dir(data_dir, snapshot_id), ignore_errors=True)
                raise
            with conn:
                conn.execute(
                    "UPDATE snapshots SET snapshot_db = ?, size_bytes = ? WHERE id = ?", (target, size, snapshot_id)
                )
            progress(1.0, "Snapshot taken")
            return _out(_row(conn, name, snapshot_id), data_dir)
    finally:
        lock.release()


def rollback(srv: Server, name: str, snapshot_id: int, data_dir: Path, progress: Progress) -> None:
    """Make `name` (database and filestore) what it was when the snapshot was taken. The snapshot stays."""
    lock = _lock(name)
    if not lock.acquire(blocking=False):
        raise _busy(name)
    try:
        with closing(state.connect()) as conn:
            row = _row(conn, name, snapshot_id)
        aside = f"{name[:PREFIX]}{SNAP_MARK}undo"
        with connect(srv) as pg:
            if not exists(pg, row["snapshot_db"]):
                raise DbError("SNAPSHOT_MISSING", "The snapshot's database is gone", row["snapshot_db"])
            if exists(pg, aside):
                _drop(pg, aside)
            progress(0.1, "Moving the current database aside")
            if exists(pg, name):
                terminate(pg, name)
                _rename(pg, name, aside)
            try:
                progress(0.3, "Restoring the database")
                clone(pg, row["snapshot_db"], name)
            except BaseException:
                if exists(pg, aside) and not exists(pg, name):
                    _rename(pg, aside, name)
                raise
            _swap_filestore(data_dir, name, snapshot_id, progress)
            if exists(pg, aside):
                progress(0.9, "Dropping the replaced database")
                _drop(pg, aside)
        progress(1.0, "Rolled back")
    finally:
        lock.release()


def _swap_filestore(data_dir: Path, name: str, snapshot_id: int, progress: Progress) -> None:
    source = copy_dir(data_dir, snapshot_id)
    store = data_dir / "filestore" / name
    if not source.is_dir():
        return  # the database had no filestore then; leave today's in place
    progress(0.6, "Restoring the filestore")
    aside = store.with_name(f"{name}{SNAP_MARK}undo")
    shutil.rmtree(aside, ignore_errors=True)
    if store.exists():
        store.rename(aside)
    try:
        shutil.copytree(source, store)
    except BaseException:
        shutil.rmtree(store, ignore_errors=True)
        if aside.exists():
            aside.rename(store)
        raise
    shutil.rmtree(aside, ignore_errors=True)


def delete(srv: Server, name: str, snapshot_id: int, data_dir: Path) -> None:
    with closing(state.connect()) as conn:
        row = _row(conn, name, snapshot_id)
        _drop_quietly(srv, row["snapshot_db"])
        shutil.rmtree(copy_dir(data_dir, snapshot_id), ignore_errors=True)
        with conn:
            conn.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))


def delete_all(srv: Server, name: str, data_dir: Path) -> None:
    with closing(state.connect()) as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM snapshots WHERE db_name = ?", (name,))]
    for snapshot_id in ids:
        delete(srv, name, snapshot_id, data_dir)


def _rename(pg: psycopg.Connection, old: str, new: str) -> None:
    pg.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(old), sql.Identifier(new)))


def _drop(pg: psycopg.Connection, name: str) -> None:
    terminate(pg, name)
    pg.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))


def _drop_quietly(srv: Server, name: str) -> None:
    try:
        with connect(srv) as pg:
            _drop(pg, name)
    except (DbError, psycopg.Error):
        pass
