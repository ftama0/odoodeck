"""Settings screen (T-36): one place for the PostgreSQL login, pg_bin, port pools and remotes."""

from contextlib import closing

import pytest
from test_db import AUTH, PG, client_with, pg_only
from typer.testing import CliRunner

from odoodeck import credentials, ports, preferences, settings, state, versions
from odoodeck.cli.main import app as cli


def test_defaults_then_save_and_reset(memory_keyring):
    with client_with() as c:
        out = c.get("/api/v1/settings", headers=AUTH).json()
        assert (out["pg_host"], out["pg_port"], out["http_pool"], out["gevent_pool"]) == (
            "localhost",
            5432,
            "8069-8199",
            "8269-8399",
        )
        assert out["odoo_remote"] == versions.ODOO_URL and out["pg_bin"] is None
        assert out["pg_password_saved"] is False

        body = {
            "pg_user": "odoo",
            "pg_password": "pw",
            "pg_port": 5433,
            "http_pool": " 9000 - 9010 ",
            "odoo_remote": "git@github.com:me/odoo.git",
        }
        r = c.patch("/api/v1/settings", json=body, headers=AUTH)
        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["pg_user"], out["pg_port"], out["http_pool"]) == ("odoo", 5433, "9000-9010")
        assert out["pg_password_saved"] is True and "pw" not in r.text
        assert credentials.pg_password("odoo") == "pw"
        assert ports.pool("http") == range(9000, 9011)
        assert versions.urls()[0] == "git@github.com:me/odoo.git"

        out = c.patch(
            "/api/v1/settings", json={"http_pool": "", "odoo_remote": "", "pg_port": 5432}, headers=AUTH
        ).json()
        assert (out["http_pool"], out["odoo_remote"], out["pg_port"]) == ("8069-8199", versions.ODOO_URL, 5432)
    with closing(state.connect()) as conn:
        keys = {r["key"] for r in conn.execute("SELECT key FROM settings")}
    assert keys == {credentials.PG_USER}


@pytest.mark.parametrize(
    ("body", "title"),
    [
        ({"pg_user": "bad user"}, "is not a PostgreSQL user name"),
        ({"pg_port": 70000}, "is not a port"),
        ({"pg_host": "a host"}, "is not a host name"),
        ({"pg_bin": "C:/no/such/folder"}, "Choose an existing folder"),
        ({"http_pool": "8069"}, "is not a port range"),
        ({"http_pool": "9000-8000"}, "is not a usable range"),
        ({"gevent_pool": "8100-8300"}, "ranges overlap"),
        ({"enterprise_remote": "not a remote"}, "is not a git remote"),
    ],
)
def test_bad_values_are_refused_and_nothing_is_written(memory_keyring, body, title):
    with client_with() as c:
        r = c.patch("/api/v1/settings", json={"pg_user": "odoo", "pg_password": "pw"} | body, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "SETTINGS_INVALID")
        assert title in r.json()["title"]
    assert settings.get(credentials.PG_USER) is None
    assert credentials.pg_password("odoo") is None


def test_pg_bin_must_hold_the_tools(tmp_path, memory_keyring):
    with closing(state.connect()) as conn, pytest.raises(preferences.SettingsError) as exc:
        preferences.plan(conn, preferences.SettingsIn(pg_bin=str(tmp_path)))
    assert exc.value.field == "pg_bin" and "not a PostgreSQL bin folder" in exc.value.title


def test_test_pg_reports_an_unreachable_server(memory_keyring):
    with client_with() as c:
        r = c.post("/api/v1/settings/test-pg", json={"pg_host": "127.0.0.1", "pg_port": 1}, headers=AUTH)
        assert r.json()["code"] == "PG_UNREACHABLE"
    assert settings.get("pg_port") is None  # a test saves nothing


@pg_only
def test_test_pg_logs_in(memory_keyring):
    host, port, user, password = (PG or "").split(":", 3)
    with client_with() as c:
        body = {"pg_host": host, "pg_port": int(port), "pg_user": user, "pg_password": password}
        r = c.post("/api/v1/settings/test-pg", json=body, headers=AUTH)
        assert r.status_code == 200, r.text
        assert r.json()["user"] == user and r.json()["server_version"]


def test_cli_set_and_show(memory_keyring):
    r = CliRunner().invoke(cli, ["settings", "set", "--gevent-pool", "8400-8410", "--pg-user", "odoo"])
    assert r.exit_code == 0, r.output
    r = CliRunner().invoke(cli, ["settings", "show", "--json"])
    assert '"gevent_pool": "8400-8410"' in r.output and '"pg_user": "odoo"' in r.output
    r = CliRunner().invoke(cli, ["settings", "set", "--http-pool", "x"])
    assert r.exit_code == 1 and "not a port range" in r.output
