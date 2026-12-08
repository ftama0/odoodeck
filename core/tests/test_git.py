"""Addon repositories of a project (T-18): status, fetch, pull --ff-only, switch."""

from pathlib import Path

import pytest
from gitfix import advance, commit, g, remote
from test_db import AUTH, client_with, register
from typer.testing import CliRunner

from odoodeck import git
from odoodeck.cli.main import app as cli
from odoodeck.git import repos
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ProjectToml, TomlPaths


@pytest.fixture
def project(tmp_path) -> dict[str, Path]:
    """A project with two addon repositories (one holding two addons folders) and one plain folder."""
    sale_bare, sale_work = remote(tmp_path / "gh", "sale_addons", ["main", "feature"])
    hr_bare, hr_work = remote(tmp_path / "gh", "hr_addons", ["main"])
    for sub in ("core", "extra"):
        commit(hr_work, f"{sub}/hr_{sub}/__manifest__.py", "{'name': 'x'}\n")
    g(hr_work, "push", "-q", "origin", "main")
    root = tmp_path / "proj"
    root.mkdir()
    g(root, "clone", "-q", "--branch", "main", str(sale_bare), "sale_addons")
    g(root, "clone", "-q", "--branch", "main", str(hr_bare), "hr_addons")
    (root / "loose" / "my_module").mkdir(parents=True)
    toml = root / "project.toml"
    project_toml.write(
        ProjectToml(
            name="proj",
            odoo_version="18.0",
            paths=TomlPaths(odoo="../src", addons=["sale_addons", "hr_addons/core", "hr_addons/extra", "loose"]),
        ),
        toml,
    )
    return {"toml": toml, "root": root, "sale": sale_work, "hr": hr_work}


def test_status_groups_folders_by_repository(project):
    out = repos.project_status(project["toml"])
    by_name = {r.name: r for r in out.repos}
    assert sorted(by_name) == ["hr_addons", "sale_addons"]
    assert len(by_name["hr_addons"].folders) == 2
    assert out.not_git == [str(project["root"] / "loose")]
    sale = by_name["sale_addons"]
    assert (sale.branch, sale.upstream, sale.ahead, sale.behind, sale.changed) == ("main", "origin/main", 0, 0, 0)
    assert sale.branches == ["main", "feature"]  # local first, then remote-only
    assert sale.last_commit == "Start main"


def test_fetch_shows_behind_and_pull_fast_forwards(project):
    tip = advance(project["sale"], "main", 2)
    assert repos.fetch(project["toml"], "sale_addons").behind == 2
    pulled = repos.pull(project["toml"], "sale_addons")
    assert (pulled.behind, pulled.head) == (0, tip)


def test_pull_never_merges_local_commits(project):
    advance(project["sale"], "main", 1)
    repo = project["root"] / "sale_addons"
    mine = commit(repo, "mine.py", "x = 1\n")
    repos.fetch(project["toml"], "sale_addons")
    with pytest.raises(git.GitError) as exc:
        repos.pull(project["toml"], "sale_addons")
    assert exc.value.code == "GIT_NOT_FAST_FORWARD"
    assert "1 local commit" in exc.value.title
    assert git.head(repo) == mine


def test_pull_stops_on_local_changes_in_the_way(project):
    g(project["sale"], "checkout", "-q", "main")
    commit(project["sale"], "release.py", "version = 'new'\n")
    g(project["sale"], "push", "-q", "origin", "main")
    (project["root"] / "sale_addons" / "release.py").write_text("my edit\n")
    with pytest.raises(git.GitError) as exc:
        repos.pull(project["toml"], "sale_addons")
    assert exc.value.code == "GIT_NOT_FAST_FORWARD"
    assert (project["root"] / "sale_addons" / "release.py").read_text() == "my edit\n"


def test_pull_needs_a_branch_with_an_upstream(project):
    repo = project["root"] / "sale_addons"
    g(repo, "switch", "-q", "-c", "local-only")
    with pytest.raises(git.GitError) as no_upstream:
        repos.pull(project["toml"], "sale_addons")
    assert no_upstream.value.code == "GIT_NO_UPSTREAM"
    g(repo, "switch", "-q", "--detach", "HEAD")
    with pytest.raises(git.GitError) as detached:
        repos.pull(project["toml"], "sale_addons")
    assert detached.value.code == "GIT_DETACHED"


def test_switch_tracks_a_remote_branch(project):
    out = repos.switch(project["toml"], "sale_addons", "feature")
    assert (out.branch, out.upstream) == ("feature", "origin/feature")
    for bad in ("nope", "--orphan=x"):
        with pytest.raises(git.GitError) as exc:
            repos.switch(project["toml"], "sale_addons", bad)
        assert exc.value.code == "GIT_BRANCH_NOT_FOUND"


def test_switch_stops_on_local_changes(project):
    (project["root"] / "sale_addons" / "release.py").write_text("my edit\n")
    with pytest.raises(git.GitError) as exc:
        repos.switch(project["toml"], "sale_addons", "feature")
    assert exc.value.code == "GIT_DIRTY"


def test_unknown_repository(project):
    with pytest.raises(git.GitError) as exc:
        repos.fetch(project["toml"], "loose")
    assert exc.value.code == "GIT_REPO_NOT_FOUND"


def test_api_git(project):
    pid = register(project["toml"])
    advance(project["hr"], "main", 1)
    with client_with() as c:
        out = c.get(f"/api/v1/projects/{pid}/git", headers=AUTH).json()
        assert [r["name"] for r in out["repos"]] == ["sale_addons", "hr_addons"]
        r = c.post(f"/api/v1/projects/{pid}/git/hr_addons/fetch", headers=AUTH)
        assert (r.status_code, r.json()["behind"]) == (200, 1)
        r = c.post(f"/api/v1/projects/{pid}/git/hr_addons/pull", headers=AUTH)
        assert (r.status_code, r.json()["behind"]) == (200, 0)
        r = c.post(f"/api/v1/projects/{pid}/git/sale_addons/switch", json={"branch": "feature"}, headers=AUTH)
        assert (r.status_code, r.json()["branch"]) == (200, "feature")
        r = c.post(f"/api/v1/projects/{pid}/git/nope/fetch", headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (404, "GIT_REPO_NOT_FOUND")
        r = c.post(f"/api/v1/projects/{pid}/git/sale_addons/switch", json={"branch": "zzz"}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (404, "GIT_BRANCH_NOT_FOUND")
        assert c.get("/api/v1/projects/999/git", headers=AUTH).status_code == 404


def test_cli_git(project):
    register(project["toml"])
    runner = CliRunner()
    advance(project["sale"], "main", 1)
    r = runner.invoke(cli, ["git", "fetch", "proj"])
    assert r.exit_code == 0 and "1 behind" in r.output, r.output
    r = runner.invoke(cli, ["git", "pull", "proj", "sale_addons"])
    assert r.exit_code == 0 and "in sync" in r.output, r.output
    r = runner.invoke(cli, ["git", "switch", "proj", "sale_addons", "feature"])
    assert r.exit_code == 0 and "feature" in r.output, r.output
    r = runner.invoke(cli, ["git", "status", "proj"])
    assert r.exit_code == 0 and "Not in git" in r.output, r.output
    r = runner.invoke(cli, ["git", "switch", "proj", "sale_addons", "zzz"])
    assert r.exit_code == 1 and "No branch zzz" in r.output
