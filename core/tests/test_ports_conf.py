import socket
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from conftest import touch
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from odoodeck import credentials, ports, settings, state, workspace
from odoodeck.api import create_app
from odoodeck.cli.main import app as cli
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager
from odoodeck.workspace import odoo_conf, project_toml
from odoodeck.workspace.models import ProjectToml, TomlDatabase, TomlPaths, TomlServer

TOKEN = "t0k3n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BASE = 47069  # a quiet range, away from real Odoo instances


@pytest.fixture
def conn():
    settings.put("http_pool", f"{BASE}-{BASE + 4}")
    settings.put("gevent_pool", f"{BASE + 200}-{BASE + 204}")
    with closing(state.connect()) as c:
        yield c


def add_project(conn, http=None, gevent=None) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO projects (toml_path, http_port, gevent_port) VALUES (?, ?, ?)",
            (f"C:/p{uuid.uuid4().hex}/project.toml", http, gevent),
        )
    return int(cur.lastrowid)


def test_auto_ports_are_stable_and_skip_other_projects(conn):
    other = add_project(conn, http=BASE, gevent=BASE + 200)
    pid = add_project(conn)
    assert ports.resolve(conn, pid, "auto", "auto") == (BASE + 1, BASE + 201)
    assert ports.resolve(conn, pid, "auto", "auto") == (BASE + 1, BASE + 201)
    assert ports.resolve(conn, other, "auto", "auto") == (BASE, BASE + 200)


def test_auto_skips_a_port_something_listens_on(conn):
    pid = add_project(conn)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", BASE))
        sock.listen()
        assert ports.resolve(conn, pid, "auto", "auto")[0] == BASE + 1


def test_fixed_port_in_use_names_it(conn):
    pid = add_project(conn)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", BASE + 3))
        sock.listen()
        with pytest.raises(ports.PortInUse) as err:
            ports.resolve(conn, pid, BASE + 3, "auto")
    assert err.value.port == BASE + 3


def test_no_free_port(conn):
    for i in range(5):
        add_project(conn, http=BASE + i)
    with pytest.raises(ports.NoFreePort):
        ports.resolve(conn, add_project(conn), "auto", "auto")


def make_toml(tmp_path: Path, edition: str = "enterprise", **options: str) -> tuple[Path, ProjectToml]:
    project_file = tmp_path / "proj" / "project.toml"
    project = ProjectToml(
        name="proj",
        odoo_version="18.0",
        edition=edition,
        paths=TomlPaths(odoo="../src", enterprise="../ent", addons=["addons/a", "../b"], data_dir="data"),
        server=TomlServer(workers=2),
        database=TomlDatabase(name="proj_dev", filter="^proj_dev$"),
        options={"limit_time_real": "600", "logfile": "C:/x.log", "smtp_user": "False", **options},
    )
    touch(project_file)
    return project_file, project


def test_conf_order_values_and_secrets(tmp_path, memory_keyring):
    settings.put(credentials.PG_USER, "odoo")
    credentials.set_pg_password("odoo", "pg-secret")
    credentials.set_master_password("master-secret")
    project_file, project = make_toml(tmp_path)
    (tmp_path / "src" / "addons").mkdir(parents=True)
    (tmp_path / "src" / "odoo" / "addons").mkdir(parents=True)
    conf = odoo_conf.build(project_file, project, 8070, 8270)
    src, root = (tmp_path / "src").resolve(), tmp_path.resolve()
    assert conf.options["addons_path"].split(",") == [
        str(src / "addons"),
        str(src / "odoo" / "addons"),
        str(root / "ent"),
        str(root / "proj" / "addons" / "a"),
        str(root / "b"),
    ]
    assert conf.options["http_port"] == "8070" and conf.options["gevent_port"] == "8270"
    assert conf.options["dbfilter"] == "^proj_dev$" and conf.options["limit_time_real"] == "600"
    assert "logfile" not in conf.options and "smtp_user" not in conf.options
    assert (conf.options["db_user"], conf.options["db_password"]) == ("odoo", "pg-secret")
    masked = conf.text(masked=True)
    assert "pg-secret" not in masked and "master-secret" not in masked
    assert "db_password = ********" in masked
    path = odoo_conf.write(conf)
    assert path == project_file.parent / ".odoodeck" / "odoo.conf"
    assert "admin_passwd = master-secret" in path.read_text()


def test_a_core_addons_folder_the_source_lacks_is_left_out(tmp_path):
    # A packaged source (the Enterprise tarball layout) has odoo/addons but no top-level addons/.
    project_file, project = make_toml(tmp_path)
    (tmp_path / "src" / "odoo" / "addons").mkdir(parents=True)
    conf = odoo_conf.build(project_file, project, 8070, 8270)
    folders = conf.options["addons_path"].split(",")
    assert folders[0] == str((tmp_path / "src" / "odoo" / "addons").resolve())
    assert str((tmp_path / "src" / "addons").resolve()) not in folders


def test_community_leaves_enterprise_out_and_no_secret_no_line(tmp_path):
    project_file, project = make_toml(tmp_path, edition="community", db_user="alice")
    conf = odoo_conf.build(project_file, project, 8070, 8270)
    assert "ent" not in [Path(p).name for p in conf.options["addons_path"].split(",")]
    assert conf.options["db_user"] == "alice"
    assert "db_password" not in conf.options and "admin_passwd" not in conf.options


def test_import_copies_conf_secrets_once(ws: Path, memory_keyring):
    plan = workspace.scan(ws)
    with closing(state.connect()) as c:
        result = workspace.apply(plan, c, ["16.0/ebkm"])
    assert result.secrets_saved == ["postgres/odoo", "odoo-master"]
    assert credentials.pg_password("odoo") == "s3cret-pw"
    assert credentials.master_password() == "admin-pw"
    assert settings.get(credentials.PG_USER) == "odoo"
    credentials.set_master_password("changed")
    with closing(state.connect()) as c:
        assert workspace.apply(plan, c, ["16.0/ebkm"]).secrets_saved == []
    assert credentials.master_password() == "changed"


def test_credentials_api_never_returns_secrets():
    bus = EventBus()
    with TestClient(create_app(TOKEN, bus, JobManager(bus), {"127.0.0.1:8765"}), base_url="http://127.0.0.1:8765") as c:
        r = c.put("/api/v1/settings/credentials", json={"pg_user": "odoo", "pg_password": "pw1"}, headers=AUTH)
        assert r.json() == {"pg_user": "odoo", "pg_password_saved": True, "master_password_saved": False}
        assert "pw1" not in r.text
    assert credentials.pg_password("odoo") == "pw1"


def test_cli_conf_prints_masked(tmp_path, conn):
    credentials.set_pg_password(credentials.default_pg_user(), "pg-secret")
    project_file, project = make_toml(tmp_path)
    project_toml.write(project, project_file)
    with conn:
        conn.execute("INSERT INTO projects (toml_path) VALUES (?)", (str(project_file),))
    result = CliRunner().invoke(cli, ["conf", str(project_file)])
    assert result.exit_code == 0, result.output
    assert f"http_port = {BASE}" in result.output
    assert "db_password = ********" in result.output and "pg-secret" not in result.output
