from pathlib import Path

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
