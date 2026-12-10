"""Settings screen (spec: T-36): the PostgreSQL login, pg_bin, port pools and the Odoo remotes in one place.

Values live in state.db (`settings`), passwords in Windows Credential Manager; a password is never returned.
An empty string resets a value to its default. Everything is checked before anything is written.
"""

import getpass
import re
import sqlite3

from pydantic import BaseModel, Field

from odoodeck import credentials, db, health, ports, settings, versions

USER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.@-]{0,62}$")
HOST = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,253}$")
POOL = re.compile(r"^\s*(\d{1,5})\s*-\s*(\d{1,5})\s*$")
REMOTE = re.compile(r"^(https?://\S+|ssh://\S+|git@[^\s:]+:\S+|file://\S+|[A-Za-z]:[\\/]\S*)$")


def _pool_text(kind: ports.Kind) -> str:
    r = ports.pool(kind)
    return f"{r.start}-{r.stop - 1}"


class SettingsDefaults(BaseModel):
    pg_host: str = "localhost"
    pg_port: int = 5432
    pg_user: str = Field(default_factory=getpass.getuser)
    http_pool: str = "{}-{}".format(*ports.DEFAULT_POOLS["http"])
    gevent_pool: str = "{}-{}".format(*ports.DEFAULT_POOLS["gevent"])
    odoo_remote: str = versions.ODOO_URL
    enterprise_remote: str = versions.ENTERPRISE_URL


class SettingsOut(BaseModel):
    pg_host: str
    pg_port: int
    pg_user: str
    pg_password_saved: bool
    master_password_saved: bool
    pg_bin: str | None = Field(description="The PostgreSQL bin folder picked by hand; None means found on PATH")
    http_pool: str
    gevent_pool: str
    odoo_remote: str
    enterprise_remote: str
    defaults: SettingsDefaults


class SettingsIn(BaseModel):
    """Only the fields sent change. An empty string resets one to its default (a password: keeps it)."""

    pg_host: str | None = None
    pg_port: int | None = None
    pg_user: str | None = None
    pg_password: str | None = None
    master_password: str | None = None
    pg_bin: str | None = None
    http_pool: str | None = None
    gevent_pool: str | None = None
    odoo_remote: str | None = None
    enterprise_remote: str | None = None


class PgTestIn(BaseModel):
    """Try a login before saving it; fields left out use the saved ones."""

    pg_host: str | None = None
    pg_port: int | None = None
    pg_user: str | None = None
    pg_password: str | None = None


class PgTestOut(BaseModel):
    host: str
    port: int
    user: str
    server_version: str


class SettingsError(Exception):
    def __init__(self, field: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.field, self.code, self.title, self.detail = field, "SETTINGS_INVALID", title, detail


def read(conn: sqlite3.Connection) -> SettingsOut:
    user = credentials.default_pg_user()
    odoo, enterprise = versions.urls(conn)
    return SettingsOut(
        pg_host=settings.get(db.PG_HOST, conn) or "localhost",
        pg_port=int(settings.get(db.PG_PORT, conn) or 5432),
        pg_user=user,
        pg_password_saved=credentials.pg_password(user) is not None,
        master_password_saved=credentials.master_password() is not None,
        pg_bin=settings.get(settings.PG_BIN, conn),
        http_pool=_pool_text("http"),
        gevent_pool=_pool_text("gevent"),
        odoo_remote=odoo,
        enterprise_remote=enterprise,
        defaults=SettingsDefaults(),
    )


def _pool(field: str, value: str) -> tuple[int, int]:
    m = POOL.match(value)
    if not m:
        raise SettingsError(field, f"{value!r} is not a port range", "Write it as 8069-8199.")
    low, high = int(m[1]), int(m[2])
    if not (1024 <= low <= high <= 65535):
        raise SettingsError(field, f"{value} is not a usable range", "Both ends between 1024 and 65535, low first.")
    return low, high


def plan(conn: sqlite3.Connection, body: SettingsIn) -> dict[str, str | None]:
    """The settings rows to write (None deletes one), or a SettingsError naming the first bad field."""
    now = read(conn)
    out: dict[str, str | None] = {}

    def text(value: str | None) -> str | None:
        return None if value is None else value.strip()

    host = text(body.pg_host)
    if host is not None:
        if host and not HOST.match(host):
            raise SettingsError("pg_host", f"{host!r} is not a host name")
        out[db.PG_HOST] = host or None
    if body.pg_port is not None:
        if not 1 <= body.pg_port <= 65535:
            raise SettingsError("pg_port", f"{body.pg_port} is not a port")
        out[db.PG_PORT] = None if body.pg_port == 5432 else str(body.pg_port)
    user = text(body.pg_user)
    if user is not None:
        if user and not USER.match(user):
            raise SettingsError("pg_user", f"{user!r} is not a PostgreSQL user name")
        out[credentials.PG_USER] = user or None
    folder = text(body.pg_bin)
    if folder is not None:
        if folder:
            try:
                folder = health.validate_pg_bin(folder)
            except health.FixError as exc:
                raise SettingsError("pg_bin", exc.title, exc.detail) from exc
        out[settings.PG_BIN] = folder or None

    pools: dict[ports.Kind, tuple[int, int]] = {
        "http": _pool("http_pool", now.http_pool),
        "gevent": _pool("gevent_pool", now.gevent_pool),
    }
    asked: tuple[tuple[ports.Kind, str | None], ...] = (
        ("http", text(body.http_pool)),
        ("gevent", text(body.gevent_pool)),
    )
    for kind, value in asked:
        if value is None:
            continue
        pools[kind] = _pool(f"{kind}_pool", value) if value else ports.DEFAULT_POOLS[kind]
        out[f"{kind}_pool"] = "{}-{}".format(*pools[kind]) if value else None
    (a, b), (c, d) = pools["http"], pools["gevent"]
    if a <= d and c <= b:
        raise SettingsError("gevent_pool", "The HTTP and gevent port ranges overlap", f"{a}-{b} and {c}-{d}")

    for field, key in (("odoo_remote", versions.ODOO_REMOTE), ("enterprise_remote", versions.ENTERPRISE_REMOTE)):
        value = text(getattr(body, field))
        if value is None:
            continue
        if value and not REMOTE.match(value):
            raise SettingsError(field, f"{value!r} is not a git remote", "Use an https:// or git@host:path address.")
        default = versions.ODOO_URL if field == "odoo_remote" else versions.ENTERPRISE_URL
        out[key] = None if not value or value == default else value
    return out


def save(conn: sqlite3.Connection, body: SettingsIn) -> SettingsOut:
    rows = plan(conn, body)
    with conn:
        for key, value in rows.items():
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                settings.put(key, value, conn)
    user = credentials.default_pg_user()
    if body.pg_password:
        credentials.set_pg_password(user, body.pg_password)
    if body.master_password:
        credentials.set_master_password(body.master_password)
    return read(conn)


def test_pg(conn: sqlite3.Connection, body: PgTestIn) -> PgTestOut:
    saved = db.server(conn, body.pg_user or None)
    srv = db.Server(
        host=(body.pg_host or "").strip() or saved.host,
        port=body.pg_port or saved.port,
        user=saved.user,
        password=body.pg_password or saved.password,
    )
    with db.connect(srv) as pg:
        row = pg.execute("SHOW server_version").fetchone()
    return PgTestOut(host=srv.host, port=srv.port, user=srv.user, server_version=str(row[0]) if row else "")
