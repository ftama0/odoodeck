"""Odoo versions (T-17): remote list, shallow clone, commits behind, fast-forward update."""

import time
from contextlib import closing
from pathlib import Path

import pytest
from gitfix import advance, commit, g, remote
from test_db import AUTH, client_with, make_project, register
from typer.testing import CliRunner

from odoodeck import git, settings, state, versions
from odoodeck.cli.main import app as cli
from odoodeck.workspace import project_toml

SERIES = ["15.0", "16.0", "17.0", "18.0", "saas-18.3", "master"]


def noop(_f: float, _m: str) -> None:
    pass


@pytest.fixture
def github(tmp_path) -> dict[str, Path]:
    odoo, odoo_work = remote(tmp_path / "gh", "odoo", SERIES)
    ent, ent_work = remote(tmp_path / "gh", "enterprise", ["17.0", "18.0"])
    settings.put(versions.ODOO_REMOTE, odoo.as_uri())
    settings.put(versions.ENTERPRISE_REMOTE, ent.as_uri())
    return {"odoo": odoo_work, "enterprise": ent_work}


def conn():
    return closing(state.connect())


def test_only_stable_series_from_16_are_offered():
    assert versions.supported(["15.0", "16.0", "saas-17.2", "master", "19.0", "17.0", "18.0-fix"]) == [
        "19.0",
        "17.0",
        "16.0",
    ]


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "GIT_AUTH_REQUIRED"),
        ("remote: Repository not found.\nfatal: repository 'x' not found", "GIT_AUTH_REQUIRED"),
        ("fatal: Not possible to fast-forward, aborting.", "GIT_NOT_FAST_FORWARD"),
        ("fatal: unable to access 'https://github.com/': Could not resolve host: github.com", "GIT_NETWORK"),
        ("fatal: something else", "GIT_FAILED"),
    ],
)
def test_git_errors_are_told_apart(output, code):
    assert git.classify(output, "fetch").code == code


def test_background_calls_never_prompt():
    env = git.environment()
    assert (env["GIT_TERMINAL_PROMPT"], env["GCM_INTERACTIVE"]) == ("0", "never")
    assert "GCM_INTERACTIVE" not in git.environment(interactive=True)


def test_remote_lists_series_and_enterprise_access(github):
    with conn() as c:
        out = versions.remote(c)
    assert [v.version for v in out.versions] == ["18.0", "17.0", "16.0"]
    assert out.enterprise_access == "ok"
    assert [v.enterprise_available for v in out.versions] == [True, True, False]


def test_remote_without_enterprise_access_still_lists_community(github, tmp_path):
    settings.put(versions.ENTERPRISE_REMOTE, (tmp_path / "nowhere.git").as_uri())
    with conn() as c:
        out = versions.remote(c)
    assert out.enterprise_access == "error"
    assert [v.version for v in out.versions] == ["18.0", "17.0", "16.0"]
    assert not any(v.enterprise_available for v in out.versions)


def test_download_community_then_enterprise(github, tmp_path):
    root = tmp_path / "ws"
    with conn() as c:
        out = versions.download(c, "18.0", "community", root, noop)
        assert Path(out.source_path) == root / "odoo" / "18.0"
        assert (root / "odoo" / "18.0" / "release.py").read_text() == "version = '18.0'\n"
        [v] = versions.list_versions(c)
        assert (v.version, v.edition, v.python) == ("18.0", "community", "3.12")
        [tree] = v.trees
        assert (tree.is_git, tree.shallow, tree.branch) == (True, True, "18.0")

        with pytest.raises(versions.VersionError) as again:
            versions.download(c, "18.0", "community", root, noop)
        assert again.value.code == "VERSION_EXISTS"

        out = versions.download(c, "18.0", "enterprise", root, noop)
        assert out.enterprise_path == str(root / "enterprise" / "18.0")
        [v] = versions.list_versions(c)
        assert v.edition == "enterprise"
        assert [t.kind for t in v.trees] == ["community", "enterprise"]


def test_enterprise_download_brings_community_along(github, tmp_path):
    root = tmp_path / "ws"
    with conn() as c:
        versions.download(c, "17.0", "enterprise", root, noop)
        [v] = versions.list_versions(c)
    assert (v.version, v.edition) == ("17.0", "enterprise")
    assert (root / "odoo" / "17.0").is_dir() and (root / "enterprise" / "17.0").is_dir()


def test_failed_enterprise_keeps_community_and_leaves_no_partial_clone(github, tmp_path):
    root = tmp_path / "ws"
    with conn() as c:
        with pytest.raises(git.GitError):
            versions.download(c, "16.0", "enterprise", root, noop)  # no 16.0 branch in the enterprise remote
        [v] = versions.list_versions(c)
    assert (v.version, v.edition) == ("16.0", "community")
    assert not (root / "enterprise").exists() or not list((root / "enterprise").iterdir())


def test_unsupported_and_occupied_targets_are_refused(github, tmp_path):
    root = tmp_path / "ws"
    (root / "odoo" / "17.0").mkdir(parents=True)
    (root / "odoo" / "17.0" / "mine.txt").write_text("x")
    with conn() as c:
        for version, code in (("15.0", "VERSION_UNSUPPORTED"), ("17.0", "VERSION_EXISTS")):
            with pytest.raises(versions.VersionError) as exc:
                versions.download(c, version, "community", root, noop)
            assert exc.value.code == code


def test_check_counts_commits_behind_then_update_fast_forwards(github, tmp_path):
    root = tmp_path / "ws"
    with conn() as c:
        out = versions.download(c, "18.0", "enterprise", root, noop)
        tip = advance(github["odoo"], "18.0", 3)
        advance(github["enterprise"], "18.0", 1)
        [v] = versions.check(c, noop)
        assert [t.behind for t in v.trees] == [3, 1]
        assert all(t.checked_at for t in v.trees)

        result = versions.update(c, out.id, noop)
        assert [u.split(":")[0] for u in result.updated] == ["community", "enterprise"]
        assert git.head(root / "odoo" / "18.0") == tip
        [v] = versions.list_versions(c)
        assert [t.behind for t in v.trees] == [0, 0]

        assert versions.update(c, out.id, noop).updated == []


def test_local_changes_or_commits_block_the_update(github, tmp_path):
    root = tmp_path / "ws"
    src = root / "odoo" / "18.0"
    with conn() as c:
        out = versions.download(c, "18.0", "community", root, noop)
        advance(github["odoo"], "18.0", 1)
        (src / "release.py").write_text("patched\n")
        with pytest.raises(git.GitError) as dirty:
            versions.update(c, out.id, noop)
        assert dirty.value.code == "GIT_NOT_FAST_FORWARD"
        assert "release.py" in (dirty.value.detail or "")

        g(src, "checkout", "--", "release.py")
        commit(src, "local.py", "mine = 1\n")
        with pytest.raises(git.GitError) as ahead:
            versions.update(c, out.id, noop)
        assert ahead.value.code == "GIT_NOT_FAST_FORWARD"


def test_a_full_clone_is_never_made_shallow(github, tmp_path):
    full = tmp_path / "full"
    g(tmp_path, "clone", "-q", "--branch", "17.0", settings.get(versions.ODOO_REMOTE) or "", str(full))
    with conn() as c, c:
        c.execute(
            "INSERT INTO versions (version, edition, source_path) VALUES ('17.0', 'community', ?)", (str(full),)
        )
    advance(github["odoo"], "17.0", 2)
    with conn() as c:
        [v] = versions.check(c, noop)
    assert v.trees[0].behind == 2
    assert not git.is_shallow(full)


def test_a_folder_inside_another_checkout_is_not_a_version_tree(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    g(outer, "init", "-q")
    commit(outer, "readme.md", "hi\n")
    inner = outer / "18" / "odoo"
    inner.mkdir(parents=True)
    (inner / "release.py").write_text("x\n")  # untracked inside the outer checkout
    assert git.toplevel(inner) is None
    assert not git.is_root(inner)
    with conn() as c, c:
        c.execute("INSERT INTO versions (version, edition, source_path) VALUES ('18.0', 'community', ?)", (str(inner),))
    with conn() as c:
        [v] = versions.check(c, noop)
        assert (v.trees[0].is_git, v.trees[0].behind) == (False, None)
        with pytest.raises(versions.VersionError) as exc:
            versions.update(c, v.id, noop)
        assert exc.value.code == "VERSION_NOT_GIT"


def test_projects_are_counted_per_source(github, tmp_path):
    with conn() as c:
        out = versions.download(c, "18.0", "community", tmp_path / "ws", noop)
    project_file = make_project(tmp_path, None)
    toml = project_toml.read(project_file)
    toml.paths.odoo = out.source_path
    project_toml.write(toml, project_file)
    register(project_file)
    with conn() as c:
        assert versions.list_versions(c)[0].projects == 1


def wait(c, job_id: str) -> dict:
    for _ in range(300):
        job = c.get(f"/api/v1/jobs/{job_id}", headers=AUTH).json()
        if job["state"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def test_api_versions(github, tmp_path):
    with client_with() as c:
        r = c.post("/api/v1/versions", json={"version": "18.0"}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "NO_ROOT")
        r = c.post("/api/v1/versions", json={"version": "15.0", "root": str(tmp_path)}, headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (422, "VERSION_UNSUPPORTED")

        remote_out = c.get("/api/v1/versions/remote", headers=AUTH).json()
        assert [v["version"] for v in remote_out["versions"]] == ["18.0", "17.0", "16.0"]

        r = c.post("/api/v1/versions", json={"version": "18.0", "root": str(tmp_path / "ws")}, headers=AUTH)
        assert r.status_code == 202
        assert wait(c, r.json()["id"])["state"] == "done"
        [v] = c.get("/api/v1/versions", headers=AUTH).json()
        assert v["version"] == "18.0"

        r = c.post("/api/v1/versions", json={"version": "18.0", "root": str(tmp_path / "ws")}, headers=AUTH)
        job = wait(c, r.json()["id"])
        assert (job["state"], job["error_code"]) == ("failed", "VERSION_EXISTS")

        advance(github["odoo"], "18.0", 2)
        assert wait(c, c.post("/api/v1/versions/check", headers=AUTH).json()["id"])["state"] == "done"
        assert c.get("/api/v1/versions", headers=AUTH).json()[0]["trees"][0]["behind"] == 2
        r = c.post(f"/api/v1/versions/{v['id']}/update", headers=AUTH)
        assert wait(c, r.json()["id"])["state"] == "done"
        assert c.get("/api/v1/versions", headers=AUTH).json()[0]["trees"][0]["behind"] == 0
        r = c.post("/api/v1/versions/999/update", headers=AUTH)
        assert (r.status_code, r.json()["code"]) == (404, "VERSION_NOT_FOUND")


def test_api_reports_missing_enterprise_access_as_a_job_code(github, monkeypatch):
    def denied(*_a, **_k):
        raise git.GitError("GIT_AUTH_REQUIRED", "GitHub access is needed")

    monkeypatch.setattr(git, "ls_remote_heads", denied)
    with client_with() as c:
        job = wait(c, c.post("/api/v1/versions/enterprise/connect", headers=AUTH).json()["id"])
    assert (job["state"], job["error_code"]) == ("failed", "GIT_AUTH_REQUIRED")


def test_cli_download_list_and_update(github, tmp_path):
    runner = CliRunner()
    r = runner.invoke(cli, ["versions", "download", "17.0", "--root", str(tmp_path / "ws")])
    assert r.exit_code == 0, r.output
    r = runner.invoke(cli, ["versions", "list", "--json"])
    assert '"17.0"' in r.output
    advance(github["odoo"], "17.0", 1)
    r = runner.invoke(cli, ["versions", "check"])
    assert r.exit_code == 0 and "1 behind" in r.output, r.output
    r = runner.invoke(cli, ["versions", "update", "17.0"])
    assert r.exit_code == 0 and "community:" in r.output, r.output
    r = runner.invoke(cli, ["versions", "update", "16.0"])
    assert r.exit_code == 2
