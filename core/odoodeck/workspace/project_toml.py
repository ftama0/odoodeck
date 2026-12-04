"""Read and write `project.toml`, and turn an existing odoo.conf into one (spec: project.toml rules)."""

import ntpath
import os
import tomllib
from pathlib import Path
from typing import Any

import tomli_w

from odoodeck.workspace.models import ProjectToml, TomlDatabase, TomlServer
from odoodeck.workspace.odoo_files import OdooConf

FILE_NAME = "project.toml"

SECRET_KEYS = frozenset({"admin_passwd", "db_password", "smtp_password"})

# Keys that project.toml owns in [paths], [server] or [database], or that OdooDeck sets itself.
OWNED_KEYS = frozenset(
    {
        "addons_path",
        "data_dir",
        "http_port",
        "xmlrpc_port",
        "gevent_port",
        "longpolling_port",
        "workers",
        "dev_mode",
        "db_name",
        "dbfilter",
        "logfile",
        "pidfile",
        "config",
    }
)

# Values Odoo 16.0-19.0 use by default; `odoo-bin --save` writes them all, so they are dropped on import.
ODOO_DEFAULTS = {
    "csv_internal_sep": ",",
    "db_host": "False",
    "db_maxconn": "64",
    "db_port": "False",
    "db_sslmode": "prefer",
    "db_template": "template0",
    "demo": "{}",
    "email_from": "False",
    "http_enable": "True",
    "list_db": "True",
    "log_db": "False",
    "log_db_level": "warning",
    "log_handler": ":INFO",
    "log_level": "info",
    "max_cron_threads": "2",
    "osv_memory_age_limit": "False",
    "osv_memory_count_limit": "False",
    "proxy_mode": "False",
    "reportgz": "False",
    "server_wide_modules": "base,web",
    "smtp_port": "25",
    "smtp_server": "localhost",
    "smtp_ssl": "False",
    "smtp_user": "False",
    "syslog": "False",
    "test_enable": "False",
    "transient_age_limit": "1.0",
    "translate_modules": "['all']",
    "unaccent": "False",
    "without_demo": "False",
}


def conf_options(conf: OdooConf) -> dict[str, str]:
    """The conf keys that go to [options]: not owned, not secret, not empty, not an Odoo default."""
    return {
        key: value
        for key, value in sorted(conf.options.items())
        if key not in OWNED_KEYS
        and key not in SECRET_KEYS
        and value not in ("", "None")
        and ODOO_DEFAULTS.get(key) != value
    }


def conf_secrets(conf: OdooConf) -> list[str]:
    return sorted(k for k in SECRET_KEYS if conf.options.get(k, "") not in ("", "False", "None"))


def server_from_conf(conf: OdooConf, keep_ports: bool) -> TomlServer:
    server = TomlServer()
    if keep_ports:
        http_port = conf.int_option("http_port") or conf.int_option("xmlrpc_port")
        gevent_port = conf.int_option("gevent_port") or conf.int_option("longpolling_port")
        server.http_port = http_port or "auto"
        server.gevent_port = gevent_port or "auto"
    server.workers = conf.int_option("workers") or 0
    dev = conf.str_option("dev_mode")
    server.dev = [d.strip() for d in dev.split(",") if d.strip()] if dev else []
    return server


def database_from_conf(conf: OdooConf) -> TomlDatabase:
    return TomlDatabase(name=conf.str_option("db_name"), filter=conf.str_option("dbfilter"))


def rel_or_abs(target: Path, base: Path) -> str:
    """`target` relative to `base` with forward slashes when on the same drive, else absolute."""
    if ntpath.splitdrive(str(target))[0].lower() != ntpath.splitdrive(str(base))[0].lower():
        return str(target)
    try:
        return Path(os.path.relpath(target, base)).as_posix()
    except ValueError:
        return str(target)


def dumps(project: ProjectToml) -> str:
    data: dict[str, Any] = project.model_dump(by_alias=True, exclude_none=True)
    for section in ("database", "options"):
        if not data.get(section):
            data.pop(section, None)
    return tomli_w.dumps(data)


def write(project: ProjectToml, path: Path) -> None:
    path.write_text(dumps(project), encoding="utf-8", newline="\n")


def read(path: Path) -> ProjectToml:
    with path.open("rb") as fh:
        return ProjectToml.model_validate(tomllib.load(fh))


def resolve(project_file: Path, value: str) -> Path:
    """A path from project.toml, made absolute against the file's folder."""
    candidate = Path(value)
    return candidate if candidate.is_absolute() else (project_file.parent / candidate).resolve()
