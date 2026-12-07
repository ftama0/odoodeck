import sys
from pathlib import Path

import pytest

from odoodeck import health
from odoodeck.health import Status


class FakeProbe(health.Probe):
    def __init__(self, which=None, outputs=None, port=True, long_paths=True, free=50 * 1024**3, globbed=()):
        self._which = which or {}
        self._outputs = outputs or {}
        self._port = port
        self._long_paths = long_paths
        self._free = free
        self._glob = list(globbed)

    def which(self, name):
        return self._which.get(name)

    def glob(self, pattern):
        return self._glob

    def run(self, args, timeout=10):
        key = " ".join(Path(args[0]).stem if i == 0 else a for i, a in enumerate(args))
        return self._outputs.get(key, (127, ""))

    def port_open(self, host, port, timeout=1.0):
        return self._port

    def long_paths_enabled(self):
        return self._long_paths

    def free_bytes(self, path):
        return self._free


def test_git_with_credential_manager_is_ok():
    p = FakeProbe(
        which={"git": "git"},
        outputs={
            "git --version": (0, "git version 2.52.0.windows.1"),
            "git credential-manager --version": (0, "2.6.0"),
        },
    )
    assert health.check_git(p).status == Status.OK


def test_git_without_credential_manager_warns():
    p = FakeProbe(which={"git": "git"}, outputs={"git --version": (0, "git version 2.52.0")})
    result = health.check_git(p)
    assert result.status == Status.WARNING
    assert "Credential Manager" in result.detail


def test_missing_git_offers_winget():
    result = health.check_git(FakeProbe())
    assert result.status == Status.ERROR
    assert result.fix.command == "winget install Git.Git"


def test_wkhtmltopdf_needs_patched_qt(monkeypatch):
    monkeypatch.setenv("ProgramFiles", "Z:\\nowhere")
    ok = FakeProbe(
        which={"wkhtmltopdf": "wkhtmltopdf"},
        outputs={"wkhtmltopdf --version": (0, "wkhtmltopdf 0.12.6 (with patched qt)")},
    )
    assert health.check_wkhtmltopdf(ok).status == Status.OK
    unpatched = FakeProbe(
        which={"wkhtmltopdf": "wkhtmltopdf"}, outputs={"wkhtmltopdf --version": (0, "wkhtmltopdf 0.12.5")}
    )
    assert health.check_wkhtmltopdf(unpatched).status == Status.WARNING
    assert health.check_wkhtmltopdf(FakeProbe()).status == Status.ERROR


def test_pg_tools_picks_highest_version(tmp_path):
    dirs = []
    for major in ("16", "18"):
        bin_dir = tmp_path / "PostgreSQL" / major / "bin"
        bin_dir.mkdir(parents=True)
        for tool in ("psql", "pg_dump", "pg_restore"):
            (bin_dir / f"{tool}.exe").write_text("")
        dirs.append(str(bin_dir))
    p = FakeProbe(globbed=dirs, outputs={"psql --version": (0, "psql (PostgreSQL) 18.6")})
    result = health.check_pg_tools(p)
    assert result.status == Status.OK
    assert str(Path("PostgreSQL", "18", "bin")) in result.detail


def test_postgres_port_closed_is_an_error():
    assert health.check_postgres_port(FakeProbe(port=False)).status == Status.ERROR


def test_long_paths_off_warns_and_low_disk_warns(tmp_path):
    assert health.check_long_paths(FakeProbe(long_paths=False)).status == Status.WARNING
    assert health.check_disk(FakeProbe(free=2 * 1024**3), tmp_path).status == Status.WARNING


def test_run_does_not_share_the_core_stdin(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(kwargs)
        return health.subprocess.CompletedProcess(args, 0, "out", "")

    monkeypatch.setattr(health.subprocess, "run", fake_run)
    assert health.Probe().run(["git", "--version"]) == (0, "out")
    assert seen["stdin"] is health.subprocess.DEVNULL


class WingetProbe(FakeProbe):
    def __init__(self, lines, code, winget="winget.exe"):
        super().__init__(which={"winget": winget} if winget else {})
        self.lines, self.code, self.args, self.refreshed = lines, code, None, False

    def run_lines(self, args, on_line):
        self.args = args
        for line in self.lines:
            on_line(line)
        return self.code

    def refresh_path(self):
        self.refreshed = True


def test_install_package_reports_progress_and_refreshes_path():
    p = WingetProbe(["  -  ", "Found Git [Git.Git]", "  ██████  10.0 MB / 60.0 MB", "Successfully installed"], 0)
    seen = []
    assert health.install_package(p, "Git.Git", lambda f, m: seen.append((f, m))) == "Successfully installed"
    assert p.args[:4] == ["winget.exe", "install", "--id", "Git.Git"]
    assert "--silent" in p.args
    assert [m for _, m in seen][1:] == ["Found Git [Git.Git]", "Successfully installed"]
    assert p.refreshed


def test_install_package_treats_already_installed_as_done():
    assert health.install_package(WingetProbe(["No newer package versions"], 0x8A15002B), "Git.Git", lambda f, m: None)


def test_install_package_failure_and_missing_winget():
    with pytest.raises(health.FixError) as err:
        health.install_package(WingetProbe(["Installer failed"], 1), "Git.Git", lambda f, m: None)
    assert err.value.code == "WINGET_FAILED"
    assert "Installer failed" in err.value.detail
    with pytest.raises(health.FixError) as err:
        health.install_package(WingetProbe([], 0, winget=None), "Git.Git", lambda f, m: None)
    assert err.value.code == "WINGET_MISSING"


def test_postgres_installs_interactively():
    assert "--interactive" in health.winget_args("PostgreSQL.PostgreSQL.16")


def pg_bin(folder, tools=health.PG_TOOLS):
    folder.mkdir(parents=True)
    for tool in tools:
        (folder / f"{tool}.exe").write_text("")
    return str(folder)


def test_saved_pg_bin_wins_and_is_validated(tmp_path):
    saved = pg_bin(tmp_path / "custom")
    assert health.find_pg_bin(FakeProbe(), saved) == saved
    assert health.validate_pg_bin(saved) == saved
    with pytest.raises(health.FixError) as err:
        health.validate_pg_bin(pg_bin(tmp_path / "half", ("psql",)))
    assert err.value.code == "PG_TOOLS_MISSING"
    with pytest.raises(health.FixError):
        health.validate_pg_bin(str(tmp_path / "nope"))


def test_run_check_by_id():
    assert health.run_check("postgres", FakeProbe(port=False)).status == Status.ERROR
    assert health.run_check("nope", FakeProbe()) is None


def test_run_lines_splits_progress_bars():
    seen = []
    code = health.Probe().run_lines([sys.executable, "-c", r"print('10%', end='\r'); print('done')"], seen.append)
    assert (code, [s for s in seen if s]) == (0, ["10%", "done"])
