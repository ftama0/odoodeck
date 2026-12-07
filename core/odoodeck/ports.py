"""Port allocation (spec: Ports). `auto` gives a project a stable port, stored in state.db."""

import socket
import sqlite3
import sys
from typing import Literal

import psutil

from odoodeck import settings
from odoodeck.workspace.models import Port

Kind = Literal["http", "gevent"]
DEFAULT_POOLS: dict[Kind, tuple[int, int]] = {"http": (8069, 8199), "gevent": (8269, 8399)}
COLUMN: dict[Kind, str] = {"http": "http_port", "gevent": "gevent_port"}


class PortInUse(Exception):
    def __init__(self, port: int, owner: str | None) -> None:
        super().__init__(f"Port {port} is in use")
        self.port, self.owner = port, owner


class NoFreePort(Exception):
    def __init__(self, kind: Kind, pool: range) -> None:
        super().__init__(f"No free {kind} port in {pool.start}-{pool.stop - 1}")
        self.kind = kind


def pool(kind: Kind) -> range:
    """The pool from settings (`http_pool` / `gevent_pool` = "8069-8199"), else the default."""
    low, high = DEFAULT_POOLS[kind]
    value = settings.get(f"{kind}_pool")
    if value and "-" in value:
        a, _, b = value.partition("-")
        if a.strip().isdigit() and b.strip().isdigit() and int(a) <= int(b):
            low, high = int(a), int(b)
    return range(low, high + 1)


def bindable(port: int) -> bool:
    """Free on both 127.0.0.1 and 0.0.0.0. Exclusive binds, so a listener on either address counts."""
    for host in ("127.0.0.1", "0.0.0.0"):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sys.platform == "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind((host, port))
            except OSError:
                return False
    return True


def owner(port: int) -> str | None:
    """`python.exe (PID 11820)` for the process listening on `port`, when Windows tells us."""
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN and c.pid:
                return f"{psutil.Process(c.pid).name()} (PID {c.pid})"
    except (psutil.Error, OSError):
        return None
    return None


def resolve(
    conn: sqlite3.Connection, project_id: int, http: Port, gevent: Port, check_free: bool = True
) -> tuple[int, int]:
    """The ports the project starts on. Fixed ports must be free; auto ports keep their stored value while it
    is free and not assigned elsewhere, else take the first free one in the pool. Both are stored.
    `check_free=False` skips the bind test, for showing the ports of a project that may be running."""
    chosen: dict[Kind, int] = {}
    wanted_ports: tuple[tuple[Kind, Port], ...] = (("http", http), ("gevent", gevent))
    for kind, wanted in wanted_ports:
        chosen[kind] = _pick(conn, project_id, kind, wanted, set(chosen.values()), check_free)
    with conn:
        conn.execute(
            "UPDATE projects SET http_port = ?, gevent_port = ? WHERE id = ?",
            (chosen["http"], chosen["gevent"], project_id),
        )
    return chosen["http"], chosen["gevent"]


def _pick(conn: sqlite3.Connection, project_id: int, kind: Kind, wanted: Port, used: set[int], check_free: bool) -> int:
    free = bindable if check_free else (lambda _port: True)
    if isinstance(wanted, int):
        if wanted in used or not free(wanted):
            raise PortInUse(wanted, owner(wanted))
        return wanted
    taken = set(used)
    for row in conn.execute("SELECT http_port, gevent_port FROM projects WHERE id != ?", (project_id,)):
        taken.update(p for p in (row["http_port"], row["gevent_port"]) if p)
    row = conn.execute(f"SELECT {COLUMN[kind]} AS port FROM projects WHERE id = ?", (project_id,)).fetchone()
    stored = row["port"] if row else None
    if stored and stored not in taken and free(stored):
        return int(stored)
    candidates = pool(kind)
    for port in candidates:
        if port not in taken and free(port):
            return port
    raise NoFreePort(kind, candidates)
