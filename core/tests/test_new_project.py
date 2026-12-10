"""New project wizard (T-35): POST /projects makes the folder, writes project.toml and registers it."""

from contextlib import closing
from pathlib import Path

import pytest
from test_db import AUTH, client_with, register
from typer.testing import CliRunner

from odoodeck import state, versions
from odoodeck.cli.main import app as cli
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ProjectToml, TomlPaths


@pytest.fixture
def odoo18(tmp_path: Path) -> int:
    src = tmp_path / "18" / "odoo" / "community"
    ent = tmp_path / "18" / "odoo" / "enterprise"
    (src / "odoo").mkdir(parents=True)
    ent.mkdir(parents=True)
    with closing(state.connect()) as conn, conn:
        return int(
            conn.execute(
                "INSERT INTO versions (version, edition, source_path, enterprise_path) VALUES (?, ?, ?, ?)",
                ("18.0", "enterprise", str(src), str(ent)),
            ).lastrowid
        )


def test_defaults_come_from_projects_of_the_same_series(tmp_path, odoo18):
    venv = tmp_path / "18" / "venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = x\n")
    old = tmp_path / "18" / "projects" / "old" / "project.toml"
    old.parent.mkdir(parents=True)
    # Imported from another copy of the source: not this version's path, same series.
    project_toml.write(
        ProjectToml(name="old", odoo_version="18.0", paths=TomlPaths(odoo="../../elsewhere", venv="../../venv")), old
    )
    register(old)
    with closing(state.connect()) as conn:
        v = next(v for v in versions.list_versions(conn) if v.id == odoo18)
    assert v.projects == 0
    assert Path(v.projects_root) == tmp_path / "18" / "projects"
    assert [Path(p) for p in v.venvs] == [venv]


def test_api_creates_the_folder_and_registers_it(tmp_path, odoo18):
    parent = tmp_path / "18" / "projects"
    with client_with() as c:
        body = {
            "name": "shop",
            "version_id": odoo18,
            "edition": "enterprise",
            "parent": str(parent),
            "database": "shop_dev",
        }
        r = c.post("/api/v1/projects?dry_run=true", json=body, headers=AUTH)
        assert (r.json()["id"], r.json()["created_folder"]) == (0, True)
        assert not parent.exists()
        r = c.post("/api/v1/projects", json=body, headers=AUTH)
        assert r.status_code == 201, r.text
        out = r.json()
        assert out["created_folder"] is True
        toml = Path(out["toml_path"])
        p = project_toml.read(toml)
        assert (p.name, p.odoo_version, p.edition, p.database.name) == ("shop", "18.0", "enterprise", "shop_dev")
        assert p.paths.odoo == "../../odoo/community" and p.paths.enterprise == "../../odoo/enterprise"
        assert p.paths.addons == ["."] and p.paths.venv is None
        listed = c.get("/api/v1/projects", headers=AUTH).json()
        assert [x["name"] for x in listed] == ["shop"]

        r = c.post("/api/v1/projects", json=body, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (409, "PROJECT_EXISTS")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"name": "bad name"}, "NAME_INVALID"),
        ({"version_id": 999}, "VERSION_NOT_FOUND"),
        ({"addons": [".", "nope"]}, "ADDONS_MISSING"),
        ({"venv": "C:/no/such/venv"}, "VENV_INVALID"),
        ({"database": "bad name"}, "DB_NAME_INVALID"),
    ],
)
def test_api_refuses_bad_input_and_writes_nothing(tmp_path, odoo18, change, code):
    parent = tmp_path / "18" / "projects"
    with client_with() as c:
        r = c.post(
            "/api/v1/projects",
            json={"name": "shop", "version_id": odoo18, "parent": str(parent)} | change,
            headers=AUTH,
        )
        assert r.json()["code"] == code
    assert not parent.exists()


def test_community_source_only_refuses_enterprise(tmp_path):
    src = tmp_path / "src"
    (src / "odoo").mkdir(parents=True)
    with closing(state.connect()) as conn, conn:
        vid = conn.execute(
            "INSERT INTO versions (version, edition, source_path) VALUES ('17.0', 'community', ?)", (str(src),)
        ).lastrowid
    with client_with() as c:
        r = c.post("/api/v1/projects", json={"name": "x", "version_id": vid, "edition": "enterprise"}, headers=AUTH)
        assert r.json()["code"] == "ENTERPRISE_MISSING"


def test_cli_new_in_an_existing_addons_folder_with_a_shared_venv(tmp_path, odoo18):
    venv = tmp_path / "18" / "venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = x\n")
    folder = tmp_path / "18" / "projects" / "repo"
    (folder / "addons").mkdir(parents=True)  # a cloned repository, no project.toml yet
    r = CliRunner().invoke(
        cli,
        [
            "project",
            "new",
            "repo",
            "-v",
            "18.0",
            "--parent",
            str(folder.parent),
            "--addons",
            "addons",
            "--venv",
            str(venv),
        ],
    )
    assert r.exit_code == 0, r.output
    p = project_toml.read(folder / "project.toml")
    assert p.paths.addons == ["addons"] and p.paths.venv == "../../venv" and p.edition == "community"
    assert "Created repo" in r.output
