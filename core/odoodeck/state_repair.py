"""Check state.db when the core starts and rebuild it from what can still be read when it is damaged.

A damaged file is copied to `damaged/<time>/` next to it first, so nothing is lost. Rows are read from each table
and, when a table scan misses rows, from its indexes: an index keeps the indexed columns and the row id, which for
`projects` is all that matters (the id and the project.toml path).
"""

import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

SIDE_FILES = ("-wal", "-shm")


class RepairNotice(BaseModel):
    problems: list[str]
    backup: str
    recovered: dict[str, int]
    fresh: bool


def check(path: Path) -> list[str]:
    """What PRAGMA integrity_check reports; empty when the file is sound."""
    try:
        with closing(sqlite3.connect(path)) as conn:
            rows = [r[0] for r in conn.execute("PRAGMA integrity_check")]
    except sqlite3.DatabaseError as exc:
        return [str(exc)]
    return [] if rows == ["ok"] else rows


def _rows(conn: sqlite3.Connection, sql: str) -> list[tuple[object, ...]]:
    """Every row a query yields before an error stops it."""
    out: list[tuple[object, ...]] = []
    try:
        for row in conn.execute(sql):
            out.append(tuple(row))
    except sqlite3.DatabaseError:
        pass
    return out


def salvage(src: Path, dst: Path) -> dict[str, int]:
    """Copy the schema and every readable row of `src` into a new file `dst`. Returns rows per table."""
    with closing(sqlite3.connect(src)) as old, closing(sqlite3.connect(dst)) as new:
        objects = old.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type = 'table' DESC"
        ).fetchall()
        for _, _, sql in objects:
            new.execute(sql)
        counts: dict[str, int] = {}
        for kind, table, _ in objects:
            if kind != "table":
                continue
            cols = [r[1] for r in old.execute(f'PRAGMA table_info("{table}")')]
            names = ", ".join(f'"{c}"' for c in cols)
            marks = ", ".join("?" * len(cols))
            new.executemany(
                f'INSERT OR IGNORE INTO "{table}" ({names}) VALUES ({marks})',
                _rows(old, f'SELECT {names} FROM "{table}"'),
            )
            for index in _rows(old, f'PRAGMA index_list("{table}")'):
                keys = [r[2] for r in old.execute(f'PRAGMA index_info("{index[1]}")')]
                if not keys or None in keys:
                    continue
                key_names = ", ".join(f'"{k}"' for k in keys)
                found = _rows(
                    old, f'SELECT rowid, {key_names} FROM "{table}" INDEXED BY "{index[1]}" ORDER BY {key_names}'
                )
                new.executemany(
                    f'INSERT OR IGNORE INTO "{table}" (rowid, {key_names}) VALUES (?, {", ".join("?" * len(keys))})',
                    found,
                )
            counts[table] = new.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        new.commit()
    return counts


def repair_on_start(path: Path) -> RepairNotice | None:
    """Run before any connection is open. None when the file is missing or sound."""
    if not path.exists():
        return None
    problems = check(path)
    if not problems:
        return None

    backup = path.parent / "damaged" / datetime.now().strftime("%Y%m%d-%H%M%S")
    backup.mkdir(parents=True, exist_ok=True)
    files = [path, *(path.with_name(path.name + s) for s in SIDE_FILES)]
    for f in files:
        if f.exists():
            shutil.copy2(f, backup / f.name)

    rebuilt = path.with_name(path.name + ".rebuilt")
    rebuilt.unlink(missing_ok=True)
    # Read a throwaway copy: opening the backup itself would checkpoint its WAL and change it.
    with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
        for f in backup.iterdir():
            shutil.copy2(f, Path(scratch) / f.name)
        try:
            recovered = salvage(Path(scratch) / path.name, rebuilt)
            if check(rebuilt):
                raise sqlite3.DatabaseError("the rebuilt file is not sound")
        except sqlite3.DatabaseError:
            recovered = {}
            rebuilt.unlink(missing_ok=True)

    for f in files:
        f.unlink(missing_ok=True)
    if rebuilt.exists():
        rebuilt.replace(path)
    return RepairNotice(problems=problems[:10], backup=str(backup), recovered=recovered, fresh=not recovered)
