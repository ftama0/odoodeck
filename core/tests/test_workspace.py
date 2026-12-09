from pathlib import Path

import pytest
from conftest import touch

from odoodeck import envs, state
from odoodeck.workspace import UnknownProjects, apply, project_toml, scan
from odoodeck.workspace.models import ImportPlan, ProjectFound
from odoodeck.workspace.odoo_files import git_head, read_conf, read_release


def by_id(plan: ImportPlan) -> dict[str, ProjectFound]:
    return {p.id: p for p in plan.projects}


def issue_codes(plan: ImportPlan, pid: str) -> set[str]:
    return {i.code for i in plan.issues if pid in i.subjects}


def test_finds_versions_and_projects(ws: Path) -> None:
    plan = scan(ws)
    assert sorted(v.id for v in plan.versions) == [
        "15.0",
        "16.0",
        "17.0",
        "18.0@18/odoo",
        "18.0@18/odoo/community",
        "19.0",
    ]
    assert sorted(by_id(plan)) == [
        "15.0/old",
        "16.0/attendance",
        "16.0/ebkm",
        "17.0/solo",
        "18.0/itr",
        "18.0/mmj",
        "18.0/plain",
        "19.0/multi",
        "20.0/future",
    ]


def test_confs_inside_odoo_sources_are_ignored(ws: Path) -> None:
    assert all("debian" not in c.path for c in scan(ws).confs)


def test_nested_sources_use_the_inner_one_and_warn(ws: Path) -> None:
    plan = scan(ws)
    projects = by_id(plan)
    for pid in ("18.0/itr", "18.0/mmj", "18.0/plain"):
        assert projects[pid].version_id == "18.0@18/odoo/community"
    assert any(i.code == "multiple_sources" for i in plan.issues)


def test_active_and_shared_conf(ws: Path) -> None:
    projects = by_id(scan(ws))
    ebkm, attendance = projects["16.0/ebkm"], projects["16.0/attendance"]
    assert ebkm.conf_link == "active"
    assert ebkm.project.database.name == "ebkm-dev"
    assert attendance.conf_link == "shared"
    assert attendance.project.database.name is None
    assert projects["18.0/mmj"].conf_link == "shared"


def test_secrets_and_defaults_stay_out_of_project_toml(ws: Path) -> None:
    ebkm = by_id(scan(ws))["16.0/ebkm"]
    text = project_toml.dumps(ebkm.project)
    assert "s3cret-pw" not in text and "admin-pw" not in text
    assert ebkm.conf_secrets == ["admin_passwd", "db_password"]
    assert ebkm.project.options == {"db_user": "odoo", "proxy_mode": "True"}


def test_shared_port_becomes_automatic(ws: Path) -> None:
    plan = scan(ws)
    projects = by_id(plan)
    conflict = next(i for i in plan.issues if i.code == "port_conflict")
    assert "16.0/ebkm" in conflict.subjects and "18.0/itr" in conflict.subjects
    assert projects["16.0/ebkm"].project.server.http_port == "auto"
    solo = projects["17.0/solo"].project.server
    assert (solo.http_port, solo.gevent_port) == (8070, 8073)


def test_enterprise_paths(ws: Path) -> None:
    projects = by_id(scan(ws))
    itr = projects["18.0/itr"]
    assert itr.edition == "enterprise"
    assert itr.project.paths.enterprise == "../../odoo/enterprise/addons"
    assert projects["17.0/solo"].edition == "enterprise"
    assert "enterprise_missing" in issue_codes(scan(ws), "17.0/solo")


def test_status_and_issues(ws: Path) -> None:
    plan = scan(ws)
    projects = by_id(plan)
    assert projects["16.0/ebkm"].status == "ready"
    assert projects["19.0/multi"].status == "needs_setup"
    assert "venv_python_too_old" in issue_codes(plan, "19.0/multi")
    assert "no_conf" in issue_codes(plan, "19.0/multi")
    assert projects["15.0/old"].status == "unsupported"
    future = next(p for p in plan.projects if p.name == "future")
    assert future.status == "unsupported"
    assert future.project.odoo_version == "20.0"


def test_one_project_per_repo_with_all_addons_folders(ws: Path) -> None:
    multi = by_id(scan(ws))["19.0/multi"]
    assert multi.modules == ["m_one", "m_two"]
    assert multi.project.paths.addons == ["addons", "extra"]


def test_venv_prefers_the_plain_name(ws: Path) -> None:
    itr = by_id(scan(ws))["18.0/itr"]
    assert itr.venv_path is not None and itr.venv_path.endswith("venv")
    assert itr.project.paths.venv == "../../venv"


def test_scan_writes_nothing(ws: Path) -> None:
    before = sorted(str(p) for p in ws.rglob("*"))
    scan(ws)
    assert sorted(str(p) for p in ws.rglob("*")) == before


def test_apply_writes_registers_and_round_trips(ws: Path, tmp_path: Path) -> None:
    plan = scan(ws)
    conn = state.connect(tmp_path / "state.db")
    result = apply(plan, conn, ["16.0/ebkm", "15.0/old"])
    toml = ws / "16" / "projects" / "ebkm" / "project.toml"
    assert result.written == [str(toml)]
    assert result.skipped == ["15.0/old: unsupported Odoo version"]
    assert project_toml.read(toml) == by_id(plan)["16.0/ebkm"].project
    assert conn.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
    assert conn.execute("SELECT version, python FROM versions").fetchone()[:] == ("16.0", "3.10.0")
    assert conn.execute("SELECT root FROM workspaces").fetchone()[0] == plan.root
    assert envs.status(toml) == "ready"  # the existing venv is taken as it is, not re-synced on first start


def test_apply_keeps_existing_files_unless_overwrite(ws: Path, tmp_path: Path) -> None:
    toml = ws / "16" / "projects" / "ebkm" / "project.toml"
    touch(toml, "# mine\n")
    conn = state.connect(tmp_path / "state.db")
    plan = scan(ws)
    assert by_id(plan)["16.0/ebkm"].already_imported
    assert apply(plan, conn, ["16.0/ebkm"]).written == []
    assert toml.read_text(encoding="utf-8") == "# mine\n"
    apply(plan, conn, ["16.0/ebkm"], overwrite=True)
    assert toml.read_text(encoding="utf-8").startswith("schema = 1")


def test_apply_rejects_unknown_ids(ws: Path, tmp_path: Path) -> None:
    with pytest.raises(UnknownProjects):
        apply(scan(ws), state.connect(tmp_path / "state.db"), ["nope/x"])


def test_read_release_saas_and_garbage(tmp_path: Path) -> None:
    saas = touch(tmp_path / "a.py", "version_info = ('saas~17', 4, 0, 'final', 0, '')\n")
    release = read_release(saas)
    assert release is not None and (release.series, release.major) == ("saas~17.4", 17)
    assert read_release(touch(tmp_path / "b.py", "def (:\n")) is None


def test_git_head_from_packed_refs(tmp_path: Path) -> None:
    touch(tmp_path / ".git" / "HEAD", "ref: refs/heads/main\n")
    touch(tmp_path / ".git" / "packed-refs", "# pack-refs\ndef456 refs/heads/main\n")
    assert git_head(tmp_path) == "def456"


def test_non_odoo_conf_is_ignored(tmp_path: Path) -> None:
    assert read_conf(touch(tmp_path / "nginx.conf", "server { listen 80; }\n")) is None


def test_rel_or_abs_keeps_other_drives_absolute() -> None:
    assert project_toml.rel_or_abs(Path("C:/data/x"), Path("D:/ws/p")) == str(Path("C:/data/x"))
    assert project_toml.rel_or_abs(Path("D:/ws/odoo"), Path("D:/ws/p")) == "../odoo"
