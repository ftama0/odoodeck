from pathlib import Path

import pytest
from conftest import source, touch, venv

from odoodeck import envs
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ProjectToml, TomlPaths


@pytest.fixture(autouse=True)
def fake_uv(monkeypatch):
    monkeypatch.setenv("ODOODECK_UV", "uv.exe")


def make_project(tmp_path: Path, major: int, venv_path: str | None = "venv", addon_reqs: str | None = "") -> Path:
    src = tmp_path / "src"
    source(src, major)
    touch(src / "requirements.txt", "lxml==5.2.1\n")
    addons = tmp_path / "repo"
    touch(addons / "mod" / "__manifest__.py", "{}")
    if addon_reqs is not None:
        touch(addons / "requirements.txt", addon_reqs)
    project_file = tmp_path / "proj" / "project.toml"
    project_file.parent.mkdir()
    project_toml.write(
        ProjectToml(
            name="proj",
            odoo_version=f"{major}.0",
            paths=TomlPaths(odoo="../src", addons=["../repo"], venv=f"../{venv_path}" if venv_path else None),
        ),
        project_file,
    )
    return project_file


class FakeUv:
    """Records uv calls; `venv` creates a pyvenv.cfg like uv would."""

    def __init__(self, python: str = "3.12.4", fail_on: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.python, self.fail_on = python, fail_on

    def __call__(self, args, on_line, env=None, cwd=None):
        self.calls.append(args[1:])
        assert env and env["UV_PYTHON_PREFERENCE"] == "only-managed"
        if args[1] == self.fail_on:
            on_line("error: no matching distribution")
            return 2
        if args[1] == "venv":
            venv(Path(args[-1]), self.python)
        on_line(f"ran {args[1]}")
        return 0


def test_plan_reads_requirements_and_python(tmp_path):
    p = envs.plan(make_project(tmp_path, 18, addon_reqs="phonenumbers\n"))
    assert p.python == "3.12"
    assert [r.parent.name for r in p.requirements] == ["src", "repo"]
    assert (p.overrides, p.extras) == (None, [])


def test_sixteen_gets_the_windows_overrides(tmp_path):
    p = envs.plan(make_project(tmp_path, 16))
    assert p.python == "3.10"
    assert p.overrides is not None and "libsass==0.22.0" in p.overrides.read_text()
    assert p.extras == ["setuptools<81"]


def test_sync_creates_installs_and_marks_ready(tmp_path, isolated_home):
    project_file = make_project(tmp_path, 16)
    assert envs.status(project_file) == "missing"
    uv = FakeUv("3.10.11")
    seen: list[str] = []
    result = envs.sync(project_file, lambda f, m: seen.append(m), runner=uv)
    assert [c[:2] for c in uv.calls] == [["python", "install"], ["venv", "--python"], ["pip", "install"]]
    install = uv.calls[-1]
    assert install[install.index("--overrides") + 1].endswith("16.0-overrides.txt")
    assert install[-1] == "setuptools<81"
    assert result.created and result.python == "3.10.11"
    assert envs.status(project_file) == "ready"
    assert "ran pip" in seen


def test_changed_requirements_make_it_outdated_and_sync_skips_creation(tmp_path):
    project_file = make_project(tmp_path, 18)
    envs.sync(project_file, lambda f, m: None, runner=FakeUv())
    touch(tmp_path / "repo" / "requirements.txt", "phonenumbers\n")
    assert envs.status(project_file) == "outdated"
    uv = FakeUv()
    assert not envs.sync(project_file, lambda f, m: None, runner=uv).created
    assert [c[0] for c in uv.calls] == ["pip"]
    assert envs.status(project_file) == "ready"


def test_an_imported_venv_is_adopted_as_it_is(tmp_path):
    project_file = make_project(tmp_path, 18)
    venv(tmp_path / "venv", "3.12.4")
    assert envs.status(project_file) == "outdated"
    assert envs.adopt(project_file)
    assert envs.status(project_file) == "ready"
    assert not envs.adopt(project_file)  # already stamped: nothing to do
    touch(tmp_path / "repo" / "requirements.txt", "phonenumbers\n")
    assert envs.status(project_file) == "outdated"  # later changes still call for a sync


def test_adopt_needs_an_existing_venv(tmp_path):
    project_file = make_project(tmp_path, 18)
    assert not envs.adopt(project_file)
    assert envs.status(project_file) == "missing"


def test_a_venv_too_old_is_only_replaced_when_asked(tmp_path):
    project_file = make_project(tmp_path, 18)
    touch(
        tmp_path / "src" / "odoo" / "release.py", "version_info = (18, 0, 0, FINAL, 0, '')\nMIN_PY_VERSION = (3, 10)\n"
    )
    venv(tmp_path / "venv", "3.8.10")
    with pytest.raises(envs.EnvError) as err:
        envs.sync(project_file, lambda f, m: None, runner=FakeUv())
    assert err.value.code == "VENV_PYTHON_TOO_OLD"
    assert (tmp_path / "venv" / "pyvenv.cfg").is_file()
    assert envs.sync(project_file, lambda f, m: None, recreate=True, runner=FakeUv()).created


def test_a_project_without_venv_gets_dot_venv_written_back(tmp_path):
    project_file = make_project(tmp_path, 17, venv_path=None)
    envs.sync(project_file, lambda f, m: None, runner=FakeUv())
    assert project_toml.read(project_file).paths.venv == ".venv"
    assert (project_file.parent / ".venv" / "pyvenv.cfg").is_file()


def test_refuses_a_folder_that_is_not_a_venv(tmp_path):
    project_file = make_project(tmp_path, 18)
    touch(tmp_path / "venv" / "notes.txt", "mine")
    with pytest.raises(envs.EnvError) as err:
        envs.sync(project_file, lambda f, m: None, runner=FakeUv())
    assert err.value.code == "VENV_NOT_EMPTY"


def test_uv_failure_carries_its_output(tmp_path):
    with pytest.raises(envs.EnvError) as err:
        envs.sync(make_project(tmp_path, 18), lambda f, m: None, runner=FakeUv(fail_on="pip"))
    assert err.value.code == "UV_FAILED"
    assert "no matching distribution" in (err.value.detail or "")


def test_missing_source_and_missing_uv(tmp_path, monkeypatch):
    project_file = make_project(tmp_path, 18)
    (tmp_path / "src" / "odoo" / "release.py").unlink()
    with pytest.raises(envs.EnvError) as err:
        envs.plan(project_file)
    assert err.value.code == "ODOO_SOURCE_MISSING"
    assert envs.status(project_file) == "missing"
    monkeypatch.delenv("ODOODECK_UV")
    monkeypatch.setattr("odoodeck.paths.shutil.which", lambda name: None)
    with pytest.raises(envs.EnvError) as err:
        envs.uv_exe()
    assert err.value.code == "UV_MISSING"
