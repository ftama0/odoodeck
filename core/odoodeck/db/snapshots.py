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


def copy_dir(data_dir: Path, snapshot_db: str) -> Path:
    """Where a snapshot keeps its filestore copy. The Odoo data dir is shared by every OdooDeck home on the PC,
    so the folder is named after the snapshot's database, which is unique on the server, not after its id."""
    return data_dir / "snapshots" / snapshot_db


def _copy_of(data_dir: Path, row: sqlite3.Row) -> Path | None:
    """The snapshot's filestore copy, if it has one. Snapshots taken before 0.1.11 (copy_dir NULL) used
    snapshots/<id>; an empty copy_dir means the database had no filestore."""
    name = row["copy_dir"]
    if name == "":
        return None
    folder = data_dir / "snapshots" / (str(row["id"]) if name is None else name)
    return folder if folder.is_dir() else None


def _free_name(pg: psycopg.Connection, data_dir: Path, name: str, snapshot_id: int) -> str:
    """A snapshot database name that neither the server nor the data dir has yet: another home may have used it."""
    base = f"{name[:PREFIX]}{SNAP_MARK}{snapshot_id}"
    candidate, n = base, 1
    while exists(pg, candidate) or copy_dir(data_dir, candidate).exists():
        n += 1
        candidate = f"{base}_{n}"
    return candidate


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
        has_filestore=_copy_of(data_dir, row) is not None,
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
                        "INSERT INTO snapshots (db_name, snapshot_db, label, source, created_at, copy_dir) "
                        "VALUES (?, ?, ?, ?, ?, '')",
                        (
                            name,
                            f"pending-{time.time_ns()}",
                            label,
                            source,
                            datetime.now(UTC).isoformat(timespec="seconds"),
                        ),
                    ).lastrowid
                )
            target, made_db, made_dir = "", False, False
            try:
                progress(0.1, "Copying the database")
                with connect(srv) as pg:
                    if not exists(pg, name):
                        raise DbError("DB_NOT_FOUND", f"No database {name}")
                    target = _free_name(pg, data_dir, name, snapshot_id)
                    clone(pg, name, target)
                    made_db = True
                    size = int(pg.execute("SELECT pg_database_size(%s)", (target,)).fetchone()[0])  # type: ignore[index]
                store = data_dir / "filestore" / name
                if store.is_dir():
                    progress(0.6, "Copying the filestore")
                    made_dir = True  # _free_name saw no folder there, so whatever copytree leaves is ours
                    shutil.copytree(store, copy_dir(data_dir, target))
                    size += tree_size(copy_dir(data_dir, target))
            except BaseException:
                with conn:
                    conn.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))
                # remove only what this call made: the names may belong to another OdooDeck home
                if made_db:
                    _drop_quietly(srv, target)
                if made_dir:
                    shutil.rmtree(copy_dir(data_dir, target), ignore_errors=True)
                raise
            with conn:
                conn.execute(
                    "UPDATE snapshots SET snapshot_db = ?, size_bytes = ?, copy_dir = ? WHERE id = ?",
                    (target, size, target if made_dir else "", snapshot_id),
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
            _swap_filestore(data_dir, name, _copy_of(data_dir, row), progress)
            if exists(pg, aside):
                progress(0.9, "Dropping the replaced database")
                _drop(pg, aside)
        progress(1.0, "Rolled back")
    finally:
        lock.release()


def _swap_filestore(data_dir: Path, name: str, source: Path | None, progress: Progress) -> None:
    store = data_dir / "filestore" / name
    if source is None:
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
        folder = _copy_of(data_dir, row)
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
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
