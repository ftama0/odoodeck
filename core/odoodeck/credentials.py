"""Secrets in Windows Credential Manager through keyring (spec: Security and privacy, Secrets).

The PostgreSQL password is kept per database user, the Odoo master password once. Neither is ever written to
project.toml or state.db; they appear only in the generated .odoodeck/odoo.conf.
"""

import getpass

import keyring
from keyring.errors import KeyringError

from odoodeck import settings

SERVICE = "OdooDeck"
PG_USER = "pg_user"


class CredentialsError(Exception):
    pass


def default_pg_user() -> str:
    """The database user projects use when their options name none."""
    return settings.get(PG_USER) or getpass.getuser()


def pg_password(user: str) -> str | None:
    return _get(f"postgres/{user}")


def master_password() -> str | None:
    return _get("odoo-master")


def set_pg_password(user: str, password: str) -> None:
    _set(f"postgres/{user}", password)


def set_master_password(password: str) -> None:
    _set("odoo-master", password)


def _get(name: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, name)
    except KeyringError:
        return None


def _set(name: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE, name, value)
    except KeyringError as exc:
        raise CredentialsError(f"Windows Credential Manager refused the secret: {exc}") from exc
