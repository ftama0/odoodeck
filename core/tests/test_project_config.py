"""Configuration tab (T-34): project.toml changes are checked, saved only when asked, and previewed."""

import pytest
from test_db import AUTH, client_with, register
from typer.testing import CliRunner

from odoodeck import credentials
from odoodeck.cli.main import app as cli
from odoodeck.project_config import AUTO_PORT, ConfigError, ConfigPatch, apply
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ProjectToml, TomlDatabase, TomlPaths, TomlServer


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setattr(credentials, "pg_password", lambda user: "secret-pw")
    monkeypatch.setattr(credentials, "master_password", lambda: None)
    (tmp_path / "src" / "odoo" / "addons").mkdir(parents=True)
    folder = tmp_path / "work" / "proj"
    for name in ("my_addons", "more"):
        (folder / name).mkdir(parents=True)
    toml = folder / "project.toml"
    project_toml.write(
        ProjectToml(
            name="proj",
            odoo_version="18.0",
            paths=TomlPaths(odoo="../../src", addons=["my_addons"]),
            options={"db_user": "odoo"},
        ),
        toml,
    )
    return toml


def bad(toml, patch: ConfigPatch) -> str:
    with pytest.raises(ConfigError) as exc:
        apply(toml, project_toml.read(toml), patch)
    return exc.value.title


def test_database_and_server_are_checked(proj):
    assert "not a valid database name" in bad(proj, ConfigPatch(database=TomlDatabase(name="bad name")))
    assert "not a valid pattern" in bad(proj, ConfigPatch(database=TomlDatabase(filter="^(%d")))
    assert "not a usable port" in bad(proj, ConfigPatch(server=TomlServer(http_port=80)))
    assert "must differ" in bad(proj, ConfigPatch(server=TomlServer(http_port=8070, gevent_port=8070)))
    assert "from 0 to 64" in bad(proj, ConfigPatch(server=TomlServer(workers=65)))
    assert "Unknown dev flag: fast" in bad(proj, ConfigPatch(server=TomlServer(dev=["xml", "fast"])))
    out = apply(
        proj,
        project_toml.read(proj),
        ConfigPatch(
            database=TomlDatabase(name=" itr-dev ", filter=""), server=TomlServer(dev=["xml", "reload", "xml"])
        ),
    )
    assert (out.database.name, out.database.filter, out.server.dev) == ("itr-dev", None, ["xml", "reload"])


def test_addons_are_kept_in_order_relative_and_must_exist(proj):
    assert "Folder not found" in bad(proj, ConfigPatch(addons=["missing"]))
    more = proj.parent / "more"
    out = apply(proj, project_toml.read(proj), ConfigPatch(addons=[str(more), "my_addons", "./more"]))
    assert out.paths.addons == ["more", "my_addons"]


def test_options_refuse_secrets_and_keys_with_their_own_field(proj):
    for key, words in [
        ("db_password", "is a secret"),
        ("logfile", "sets logfile itself"),
        ("db_name", "has its own field"),
        ("Bad-Key", "not an odoo.conf option name"),
    ]:
        assert words in bad(proj, ConfigPatch(options={key: "x"}))
    assert "one line" in bad(proj, ConfigPatch(options={"limit_time_real": "1\n2"}))
    out = apply(proj, project_toml.read(proj), ConfigPatch(options={"limit_time_real": " 600 "}))
    assert out.options == {"limit_time_real": "600"}


def test_api_previews_saves_and_refuses(proj):
    pid = register(proj)
    with client_with() as c:
        r = c.get(f"/api/v1/projects/{pid}/config", headers=AUTH)
        assert r.status_code == 200
        body = r.json()
        assert body["project"]["schema"] == 1 and body["running"] is False
        assert f"http_port = {AUTO_PORT}" in body["conf_preview"]
        assert "db_password = ********" in body["conf_preview"] and "secret-pw" not in body["conf_preview"]
        assert body["command_flags"] == ["--without-demo=all"]

        patch = {"database": {"name": "itr_dev"}, "server": {"http_port": 8090, "dev": ["xml"]}}
        r = c.patch(f"/api/v1/projects/{pid}?dry_run=true", json=patch, headers=AUTH)
        assert r.status_code == 200
        assert "db_name = itr_dev" in r.json()["conf_preview"] and "http_port = 8090" in r.json()["conf_preview"]
        assert r.json()["command_flags"] == ["--without-demo=all", "--dev=xml"]
        assert project_toml.read(proj).database.name is None  # dry run saved nothing

        r = c.patch(f"/api/v1/projects/{pid}", json=patch, headers=AUTH)
        assert r.status_code == 200
        saved = project_toml.read(proj)
        assert (saved.database.name, saved.server.http_port, saved.options) == ("itr_dev", 8090, {"db_user": "odoo"})

        r = c.patch(f"/api/v1/projects/{pid}", json={"server": {"workers": 99}}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "CONFIG_INVALID")
        assert c.patch("/api/v1/projects/999", json={}, headers=AUTH).status_code == 404


def test_cli_config_set_and_show(proj):
    pid = register(proj)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["config", "set", str(pid), "--db", "cli_db", "--dev", "xml,reload", "--option", "limit_time_real=600"]
    )
    assert result.exit_code == 0, result.output
    saved = project_toml.read(proj)
    assert (saved.database.name, saved.server.dev, saved.options["limit_time_real"]) == (
        "cli_db",
        ["xml", "reload"],
        "600",
    )
    result = runner.invoke(
        cli, ["config", "set", str(pid), "--unset-option", "limit_time_real", "--db", "", "--dry-run"]
    )
    assert result.exit_code == 0 and "Dry run" in result.output
    assert project_toml.read(proj).database.name == "cli_db"
    result = runner.invoke(cli, ["config", "set", str(pid), "--workers", "100"])
    assert result.exit_code == 1 and "from 0 to 64" in result.output
    result = runner.invoke(cli, ["config", "show", str(pid)])
    assert "cli_db" in result.output and "xml,reload" in result.output
