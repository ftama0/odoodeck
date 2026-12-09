"""Smart upgrade plan (T-20): classifier on hand-checked cases, baselines and plans on real git repos."""

from contextlib import closing
from pathlib import Path

import pytest
from conftest import touch
from gitfix import commit, g
from test_db import AUTH, client_with, register
from typer.testing import CliRunner

from odoodeck import state
from odoodeck.cli.main import app as cli
from odoodeck.events import EventBus
from odoodeck.upgrade import UpgradeError, plan, save_baseline
from odoodeck.upgrade.classify import classify, manifest_files, python_change
from odoodeck.upgrade.watch import ChangeWatcher
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ProjectToml, TomlDatabase, TomlPaths

MODEL = """from odoo import api, fields, models


class Thing(models.Model):
    _name = "x.thing"
    _description = "Thing"

    name = fields.Char(string="Name")
    qty = fields.Integer()

    def act(self):
        return 1
"""

LISTED = {"views/thing.xml", "security/ir.model.access.csv", "data/seq.xml"}


# --- classifier: hand-checked cases (spec: Smart upgrade table) ---------------------------------------------


@pytest.mark.parametrize(
    ("path", "status", "action"),
    [
        ("__manifest__.py", "modified", "upgrade"),
        ("views/thing.xml", "modified", "upgrade"),
        ("data/seq.xml", "added", "upgrade"),
        ("wizard/unused.xml", "modified", "nothing"),
        ("security/ir.model.access.csv", "modified", "upgrade"),
        ("security/rules.xml", "added", "upgrade"),
        ("i18n/id.po", "modified", "upgrade"),
        ("models/new.py", "added", "upgrade"),
        ("models/old.py", "deleted", "upgrade"),
        ("static/src/js/widget.js", "modified", "refresh"),
        ("static/src/xml/widget.xml", "modified", "refresh"),
        ("static/description/icon.png", "modified", "refresh"),
        ("tests/test_thing.py", "modified", "nothing"),
        ("tests/test_new.py", "added", "nothing"),
        ("README.md", "modified", "nothing"),
        ("doc/index.rst", "modified", "nothing"),
        ("logo.png", "added", "nothing"),
    ],
)
def test_files_without_python_comparison(path, status, action):
    assert classify(path, status, LISTED)[0] == action


@pytest.mark.parametrize(
    ("change", "action"),
    [
        (("        return 1", "        return 2"), "restart"),  # method body only
        (("    def act(self):", "    @api.model\n    def act(self):"), "restart"),  # decorator on a method
        (('    name = fields.Char(string="Name")', '    name = fields.Char(string="Label")'), "upgrade"),
        (("    qty = fields.Integer()", "    qty = fields.Integer()\n    note = fields.Text()"), "upgrade"),
        (("    qty = fields.Integer()", ""), "upgrade"),  # field removed
        (('    _name = "x.thing"', '    _name = "x.thing"\n    _inherit = ["mail.thread"]'), "upgrade"),
        (
            (
                '    _description = "Thing"',
                "    _description = \"Thing\"\n    _sql_constraints = [('u', 'unique(name)', 'x')]",
            ),
            "upgrade",
        ),
        (
            ('    _description = "Thing"', '    _description = "Thing"\n    _u = models.Constraint("unique(name)")'),
            "upgrade",
        ),
        (('    _description = "Thing"', '    _description = "A thing"'), "restart"),  # not a schema attribute
        (("        return 1", "        return 1\n\n\nclass Other(models.Model):\n    _name = 'x.other'"), "upgrade"),
        (("        return 1", "        return (("), "upgrade"),  # does not parse
    ],
)
def test_python_changes_compared_by_ast(change, action):
    old, new = change
    after = MODEL.replace(old, new)
    assert after != MODEL
    assert python_change(MODEL, after)[0] == action


def test_python_outside_model_classes_needs_a_restart():
    old = "from odoo import http\n\nclass Main(http.Controller):\n    def page(self):\n        return 'a'\n"
    assert python_change(old, old.replace("'a'", "'b'"))[0] == "restart"
    assert classify("controllers/main.py", "modified", set(), old, old.replace("'a'", "'b'"))[0] == "restart"


def test_manifest_files_are_read_safely():
    source = "{'name': 'X', 'data': ['views\\\\a.xml', 'security/b.csv'], 'demo': ['demo/d.xml'], 'qweb': 1}"
    assert manifest_files(source) == {"views/a.xml", "security/b.csv", "demo/d.xml"}
    assert manifest_files("__import__('os').system('x')") == set()
    assert manifest_files("[1, 2]") == set()


# --- plans on a real repository -------------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path) -> dict:
    repo = tmp_path / "proj" / "my_addons"
    repo.mkdir(parents=True)
    g(repo, "init", "-q")
    touch(repo / "my_mod" / "__manifest__.py", "{'name': 'Mine', 'data': ['views/thing.xml']}\n")
    touch(repo / "my_mod" / "models" / "thing.py", MODEL)
    touch(repo / "my_mod" / "views" / "thing.xml", "<odoo/>\n")
    touch(repo / "other_mod" / "__manifest__.py", "{'name': 'Other'}\n")
    touch(repo / "other_mod" / "static" / "src" / "app.js", "1;\n")
    touch(repo / "tools" / "deep_mod" / "__manifest__.py", "{'name': 'Not on the addons path'}\n")
    touch(repo / "README.md", "hi\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", "init")
    toml = tmp_path / "proj" / "project.toml"
    project_toml.write(
        ProjectToml(
            name="proj",
            odoo_version="18.0",
            paths=TomlPaths(odoo="../src", addons=["my_addons"]),
            database=TomlDatabase(name="proj_db"),
        ),
        toml,
    )
    return {"toml": toml, "repo": repo, "id": register(toml)}


def make_plan(p: dict, installed: set[str] | None = None):
    with closing(state.connect()) as conn:
        return plan(conn, p["id"], p["toml"], installed)


def actions(result) -> dict[str, str]:
    return {m.name: m.action for m in result.modules}


def test_first_plan_starts_the_baseline(project):
    first = make_plan(project)
    assert [r.started_now for r in first.repos] == [True]
    assert first.modules == []
    assert make_plan(project).repos[0].started_now is False


def test_plan_maps_committed_uncommitted_and_untracked_changes(project):
    make_plan(project)
    repo = project["repo"]
    (repo / "my_mod" / "models" / "thing.py").write_text(
        MODEL.replace("qty = fields.Integer()", "qty = fields.Float()")
    )
    g(repo, "commit", "-qam", "Float qty")
    (repo / "other_mod" / "static" / "src" / "app.js").write_text("2;\n")  # uncommitted
    touch(repo / "my_mod" / "tests" / "test_thing.py", "x = 1\n")  # untracked
    touch(repo / "tools" / "deep_mod" / "models.py", "x = 1\n")  # module not on the addons path
    (repo / "README.md").write_text("changed\n")  # outside any module

    result = make_plan(project)
    assert actions(result) == {"my_mod": "upgrade", "other_mod": "refresh"}
    my_mod = next(m for m in result.modules if m.name == "my_mod")
    assert {f.path: f.action for f in my_mod.files} == {"models/thing.py": "upgrade", "tests/test_thing.py": "nothing"}
    assert result.counts == {"upgrade": 1, "restart": 0, "refresh": 1, "nothing": 0}


def test_saved_baseline_includes_uncommitted_files(project):
    make_plan(project)
    repo = project["repo"]
    app_js = repo / "other_mod" / "static" / "src" / "app.js"
    app_js.write_text("2;\n")
    commit(repo, "my_mod/models/thing.py", MODEL.replace("return 1", "return 2"))
    assert actions(make_plan(project)) == {"my_mod": "restart", "other_mod": "refresh"}

    with closing(state.connect()) as conn:
        save_baseline(conn, project["id"], "proj_db", repo)
    assert make_plan(project).modules == []
    app_js.write_text("3;\n")
    assert actions(make_plan(project)) == {"other_mod": "refresh"}


def test_modules_not_installed_need_nothing(project):
    make_plan(project)
    commit(project["repo"], "other_mod/__manifest__.py", "{'name': 'Other', 'version': '2'}\n")
    commit(project["repo"], "my_mod/views/thing.xml", "<odoo><data/></odoo>\n")
    result = make_plan(project, installed={"my_mod"})
    assert actions(result) == {"my_mod": "upgrade", "other_mod": "nothing"}
    assert next(m for m in result.modules if m.name == "other_mod").installed is False


def test_a_lost_baseline_commit_falls_back_to_head(project):
    make_plan(project)
    with closing(state.connect()) as conn, conn:
        conn.execute("UPDATE upgrade_baselines SET commit_sha = ?", ("0" * 40,))
    (project["repo"] / "my_mod" / "views" / "thing.xml").write_text("<odoo><x/></odoo>\n")
    result = make_plan(project)
    assert result.repos[0].baseline_missing
    assert actions(result) == {"my_mod": "upgrade"}


def test_baselines_are_per_database(project):
    make_plan(project)
    commit(project["repo"], "my_mod/views/thing.xml", "<odoo><y/></odoo>\n")
    toml = project_toml.read(project["toml"])
    toml.database.name = "other_db"
    project_toml.write(toml, project["toml"])
    assert make_plan(project).repos[0].started_now  # a new database starts its own baseline


def test_a_project_without_database_has_no_plan(project):
    toml = project_toml.read(project["toml"])
    toml.database.name = None
    project_toml.write(toml, project["toml"])
    with pytest.raises(UpgradeError) as exc:
        make_plan(project)
    assert exc.value.code == "NO_DATABASE"


def test_api_and_cli_plan(project):
    make_plan(project)
    commit(project["repo"], "my_mod/models/thing.py", MODEL.replace("return 1", "return 3"))
    with client_with() as c:
        out = c.get(f"/api/v1/projects/{project['id']}/upgrade/plan", headers=AUTH).json()
        assert [(m["name"], m["action"]) for m in out["modules"]] == [("my_mod", "restart")]
        assert c.get("/api/v1/projects/999/upgrade/plan", headers=AUTH).status_code == 404
    r = CliRunner().invoke(cli, ["upgrade", "proj", "--plan"])
    assert r.exit_code == 0 and "my_mod" in r.output and "restart" in r.output, r.output


def test_watcher_reports_changes_after_the_first_look(project):
    published: list[tuple[str, dict]] = []
    bus = EventBus()
    bus.publish = lambda t, d: published.append((t, d))  # type: ignore[method-assign]
    watcher = ChangeWatcher(bus, lambda: [(project["id"], Path(project["toml"]))])
    assert watcher.tick() == []
    assert watcher.tick() == []
    (project["repo"] / "my_mod" / "views" / "thing.xml").write_text("<odoo><z/></odoo>\n")
    assert watcher.tick() == [project["id"]]
    assert published == [("upgrade.changes", {"project_id": project["id"]})]
