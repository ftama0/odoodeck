"""Smart upgrade plan (T-20): classifier on hand-checked cases, baselines and plans on real git repos."""

import json
import sys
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
from odoodeck.upgrade import UpgradeError, modules, plan, save_baseline
from odoodeck.upgrade.classify import classify, manifest_files, python_change
from odoodeck.upgrade.run import Choice, Hooks, UpgradeFailed, UpgradeIn, execute, failed_module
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


# --- running an upgrade (T-21) --------------------------------------------------------------------------------

FAKE_UPGRADE = """
import json, os, sys
with open(os.environ["FAKE_ARGS"], "w") as f:
    json.dump(sys.argv[1:], f)
print("2026-12-09 10:00:00,000 1 INFO db odoo.modules.loading: loading 40 modules...", flush=True)
if os.environ.get("FAKE_ODOO_FAIL"):
    folder = os.environ["FAKE_ODOO_FAIL"]
    print("2026-12-09 10:00:01,000 1 ERROR db odoo.modules.registry: Failed to load registry", flush=True)
    print(f"odoo.tools.convert.ParseError: while parsing {folder}\\\\views\\\\thing.xml:3", flush=True)
    sys.exit(255)
"""


class FakeCore:
    def __init__(self, tmp_path: Path, running: bool) -> None:
        self.running = running
        self.calls: list[str] = []
        self.args_file = tmp_path / "args.json"
        self.script = touch(tmp_path / "fake-upgrade", FAKE_UPGRADE)

    def hooks(self):
        def stop() -> bool:
            self.calls.append("stop")
            was, self.running = self.running, False
            return was

        def start(progress) -> None:
            self.calls.append("start")
            self.running = True

        def snapshot(progress) -> int:
            self.calls.append("snapshot")
            return 7

        def command(progress):
            self.calls.append("odoo")
            return [sys.executable, str(self.script), "-c", "odoo.conf"], self.script.parent

        return Hooks(command=command, snapshot=snapshot, stop=stop, start=start, is_running=lambda: self.running)

    def args(self) -> list[str]:
        return json.loads(self.args_file.read_text())


def run_upgrade(p: dict, core: FakeCore, body: UpgradeIn | None = None):
    with closing(state.connect()) as conn:
        current = plan(conn, p["id"], p["toml"])
        return execute(conn, p["id"], p["toml"], current, body or UpgradeIn(), core.hooks(), lambda f, m: None)


@pytest.fixture
def fake_core(tmp_path, monkeypatch) -> FakeCore:
    core = FakeCore(tmp_path, running=True)
    monkeypatch.setenv("FAKE_ARGS", str(core.args_file))
    monkeypatch.delenv("FAKE_ODOO_FAIL", raising=False)
    return core


def test_upgrade_snapshots_stops_upgrades_starts_and_moves_the_baseline(project, fake_core):
    make_plan(project)
    commit(project["repo"], "my_mod/views/thing.xml", "<odoo><a/></odoo>\n")
    (project["repo"] / "other_mod" / "static" / "src" / "app.js").write_text("9;\n")
    out = run_upgrade(project, fake_core, UpgradeIn(test=True))
    assert fake_core.calls == ["snapshot", "stop", "odoo", "start"]
    assert fake_core.args() == [
        "-c", "odoo.conf", "-d", "proj_db", "-u", "my_mod", "--stop-after-init", "--no-http", "--test-enable"
    ]  # fmt: skip
    assert (out.upgraded, out.refresh, out.snapshot_id, out.started) == (["my_mod"], ["other_mod"], 7, True)
    assert "loading 40 modules" in Path(out.log_path).read_text()
    assert make_plan(project).modules == []


def test_a_stopped_instance_stays_stopped_and_no_snapshot_when_off(project, fake_core):
    fake_core.running = False
    make_plan(project)
    commit(project["repo"], "my_mod/views/thing.xml", "<odoo><b/></odoo>\n")
    out = run_upgrade(project, fake_core, UpgradeIn(snapshot=False))
    assert fake_core.calls == ["stop", "odoo"]
    assert (out.snapshot_id, out.started) == (None, False)


def test_a_failed_upgrade_names_the_module_and_keeps_the_baseline(project, fake_core, monkeypatch):
    make_plan(project)
    commit(project["repo"], "my_mod/views/thing.xml", "<odoo><c/></odoo>\n")
    commit(project["repo"], "other_mod/__manifest__.py", "{'name': 'Other', 'version': '3'}\n")
    monkeypatch.setenv("FAKE_ODOO_FAIL", str(project["repo"] / "my_mod"))
    with pytest.raises(UpgradeFailed) as exc:
        run_upgrade(project, fake_core)
    assert exc.value.title == "Upgrade failed in my_mod"
    assert exc.value.data["snapshot_id"] == 7 and exc.value.data["modules"] == ["my_mod", "other_mod"]
    assert "ParseError" in exc.value.detail
    assert fake_core.calls == ["snapshot", "stop", "odoo"]  # not started again
    assert actions(make_plan(project)) == {"my_mod": "upgrade", "other_mod": "upgrade"}


def test_restart_only_restarts_a_running_instance(project, fake_core):
    make_plan(project)
    commit(project["repo"], "my_mod/models/thing.py", MODEL.replace("return 1", "return 5"))
    out = run_upgrade(project, fake_core)
    assert fake_core.calls == ["stop", "start"] and out.restarted and out.upgraded == []
    assert make_plan(project).modules == []


def test_restart_only_with_the_instance_stopped_does_nothing(project, fake_core):
    fake_core.running = False
    make_plan(project)
    commit(project["repo"], "my_mod/models/thing.py", MODEL.replace("return 1", "return 6"))
    out = run_upgrade(project, fake_core)
    assert fake_core.calls == [] and not out.restarted


def test_left_out_modules_come_back_in_the_next_plan(project, fake_core):
    make_plan(project)
    commit(project["repo"], "my_mod/views/thing.xml", "<odoo><d/></odoo>\n")
    commit(project["repo"], "other_mod/__manifest__.py", "{'name': 'Other', 'version': '4'}\n")
    body = UpgradeIn(modules=[Choice(name="my_mod", action="upgrade")])  # other_mod unchecked
    out = run_upgrade(project, fake_core, body)
    assert out.upgraded == ["my_mod"] and out.left_out == ["other_mod"]
    assert "-u my_mod " in " ".join(fake_core.args()) + " "
    later = make_plan(project)
    assert actions(later) == {"other_mod": "upgrade"}
    assert later.modules[0].files[0].reason == "left out of the last upgrade"
    run_upgrade(project, fake_core)
    assert make_plan(project).modules == []


def test_plan_counts_every_module_on_the_addons_path(project):
    assert make_plan(project).total_modules == 2  # tools/deep_mod is not directly in an addons folder


def test_failed_module_reads_windows_paths_and_names():
    lines = [
        "INFO db odoo.modules.loading: loading 3 modules...",
        "ERROR db odoo.modules.registry: Failed to load registry",
        r"ParseError: while parsing D:\work\addons\sale_x\views\a.xml:3",
    ]
    assert failed_module(lines, ["sale_x", "stock_y"], {"sale_x": r"D:\work\addons\sale_x"}) == "sale_x"
    assert failed_module(["ERROR db x: module stock_y: boom"], ["sale_x", "stock_y"], {}) == "stock_y"
    assert failed_module(["ERROR db x: boom"], ["sale_x"], {}) is None


def test_upgrade_route_checks_the_project():
    with client_with() as c:
        assert c.post("/api/v1/projects/999/upgrade", json={}, headers=AUTH).status_code == 404


def test_line_ending_warnings_do_not_end_up_in_paths(project):
    repo = project["repo"]
    g(repo, "config", "core.autocrlf", "true")  # git warns "LF will be replaced by CRLF" on stderr
    make_plan(project)
    (repo / "my_mod" / "views" / "thing.xml").write_bytes(b"<odoo>\n<lf/>\n</odoo>\n")
    (repo / "my_mod" / "models" / "thing.py").write_bytes(MODEL.replace("return 1", "return 4").encode())
    assert actions(make_plan(project)) == {"my_mod": "upgrade"}
    with closing(state.connect()) as conn:
        save_baseline(conn, project["id"], "proj_db", repo)
        paths = [r["path"] for r in conn.execute("SELECT path FROM upgrade_baseline_files")]
    assert sorted(paths) == ["my_mod/models/thing.py", "my_mod/views/thing.xml"]
    assert make_plan(project).modules == []


# Modules tab (T-32): list with database states, install/upgrade through the same run.


def test_modules_list_every_module_on_the_path_with_its_state(project):
    touch(project["toml"].parent.parent / "src" / "odoo" / "addons" / "base" / "__manifest__.py", "{'name': 'Base'}\n")
    states = {"my_mod": ("installed", "18.0.1.0"), "base": ("installed", "18.0.1.3")}
    out = modules.listing(project["toml"], states)
    found = {m.name: (m.kind, m.state, m.title) for m in out.modules}
    assert found == {
        "base": ("core", "installed", "Base"),
        "my_mod": ("project", "installed", "Mine"),
        "other_mod": ("project", None, "Other"),
    }
    assert (out.database, out.database_reachable) == ("proj_db", True)
    assert not modules.listing(project["toml"], None).database_reachable


def test_install_runs_odoo_with_i_and_leaves_the_upgrade_baseline(project, fake_core):
    make_plan(project)
    commit(project["repo"], "my_mod/views/thing.xml", "<odoo><i/></odoo>\n")
    body = modules.ModulesIn(modules=["other_mod", "my_mod"])
    out = modules.execute(project["toml"], "install", body, fake_core.hooks(), lambda f, m: None)
    assert fake_core.calls == ["snapshot", "stop", "odoo", "start"]
    assert fake_core.args()[4:8] == ["-i", "my_mod,other_mod", "--stop-after-init", "--no-http"]
    assert (out.modules, out.snapshot_id, out.started) == (["my_mod", "other_mod"], 7, True)
    assert actions(make_plan(project)) == {"my_mod": "upgrade"}  # the smart upgrade still sees the change


def test_a_failed_module_upgrade_names_the_module(project, fake_core, monkeypatch):
    monkeypatch.setenv("FAKE_ODOO_FAIL", str(project["repo"] / "my_mod"))
    with pytest.raises(UpgradeFailed) as exc:
        modules.execute(project["toml"], "upgrade", modules.ModulesIn(modules=["my_mod"]), fake_core.hooks(), print)
    assert exc.value.title == "Upgrade failed in my_mod"
    assert fake_core.args()[4:6] == ["-u", "my_mod"]
    assert fake_core.calls == ["snapshot", "stop", "odoo"]


def test_modules_check_names_and_database(project):
    with pytest.raises(modules.ModulesError) as exc:
        modules.check(project["toml"], modules.ModulesIn(modules=["my_mod", "nope"]))
    assert (exc.value.status, exc.value.code) == (422, "MODULE_NOT_FOUND")
    project_toml.write(
        project_toml.read(project["toml"]).model_copy(update={"database": TomlDatabase()}), project["toml"]
    )
    with pytest.raises(modules.ModulesError) as exc:
        modules.check(project["toml"], modules.ModulesIn(modules=["my_mod"]))
    assert exc.value.code == "NO_DATABASE"


def test_modules_api_and_cli(project):
    with client_with() as c:
        r = c.get(f"/api/v1/projects/{project['id']}/modules", headers=AUTH)
        assert r.status_code == 200
        assert {m["name"] for m in r.json()["modules"]} == {"my_mod", "other_mod"}
        bad = c.post(f"/api/v1/projects/{project['id']}/modules/install", json={"modules": ["nope"]}, headers=AUTH)
        assert (bad.status_code, bad.json()["code"]) == (422, "MODULE_NOT_FOUND")
        assert c.post("/api/v1/projects/999/modules/upgrade", json={"modules": ["x"]}, headers=AUTH).status_code == 404
        assert (
            c.post(
                f"/api/v1/projects/{project['id']}/modules/remove", json={"modules": ["my_mod"]}, headers=AUTH
            ).status_code
            == 422
        )
    result = CliRunner().invoke(cli, ["modules", "list", str(project["id"])])
    assert result.exit_code == 0, result.output
    assert "my_mod" in result.output and "other_mod" in result.output
