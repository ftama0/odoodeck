"""Environment checks and the fixes the user can run from them (spec: Health)."""

import glob
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

MIN_FREE_BYTES = 5 * 1024**3


class Status(StrEnum):
    OK = "ok"
    WARNING = "warning"
    ERROR = "error"


# Fixes the core can carry out. The rest (show_steps, reinstall) only tell the user what to do.
RUNNABLE = frozenset({"winget", "pick_folder", "open_services"})
PG_TOOLS = ("psql", "pg_dump", "pg_restore")

# winget exit codes that mean "nothing to do": the package is already there.
WINGET_NOTHING_TO_DO = {0x8A15002B, 0x8A150061}


@dataclass
class Fix:
    action: str
    label: str
    command: str | None = None
    package: str | None = None


@dataclass
class CheckResult:
    id: str
    label: str
    status: Status
    detail: str
    fix: Fix | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = str(self.status)
        return data


class Probe:
    """Everything the checks read from the machine; tests replace it."""

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    def glob(self, pattern: str) -> list[str]:
        return sorted(glob.glob(pattern))

    def run(self, args: list[str], timeout: float = 10) -> tuple[int, str]:
        try:
            done = subprocess.run(
                args,
                # The core's own stdin is the pipe the app watches; a child sharing it blocks on Windows.
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return 127, ""
        return done.returncode, (done.stdout + done.stderr).strip()

    def port_open(self, host: str, port: int, timeout: float = 1.0) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def long_paths_enabled(self) -> bool | None:
        if sys.platform != "win32":
            return None
        import winreg

        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem")
            value, _ = winreg.QueryValueEx(key, "LongPathsEnabled")
        except OSError:
            return False
        return bool(value == 1)

    def free_bytes(self, path: Path) -> int:
        return shutil.disk_usage(path).free

    def run_lines(self, args: list[str], on_line: Callable[[str], None]) -> int:
        """Run a command to the end, passing each output line (split on CR too, for progress bars)."""
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert proc.stdout is not None
        buf = b""
        while chunk := proc.stdout.read1(4096):  # type: ignore[attr-defined]
            buf += chunk
            *lines, buf = re.split(rb"[\r\n]", buf)
            for line in lines:
                on_line(line.decode("utf-8", "replace"))
        if buf:
            on_line(buf.decode("utf-8", "replace"))
        return proc.wait() & 0xFFFFFFFF

    def open(self, target: str) -> None:
        os.startfile(target)

    def refresh_path(self) -> None:
        """Add PATH entries an installer just wrote to the registry, so new tools are found without a restart."""
        if sys.platform != "win32":
            return
        import winreg

        keys = (
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            (winreg.HKEY_CURRENT_USER, "Environment"),
        )
        current = os.environ.get("PATH", "").split(os.pathsep)
        seen = {c.lower() for c in current}
        for root, sub in keys:
            try:
                with winreg.OpenKey(root, sub) as key:
                    value, _ = winreg.QueryValueEx(key, "Path")
            except OSError:
                continue
            for entry in os.path.expandvars(value).split(os.pathsep):
                if entry and entry.lower() not in seen:
                    current.append(entry)
                    seen.add(entry.lower())
        os.environ["PATH"] = os.pathsep.join(current)


def _first_line(text: str) -> str:
    return text.splitlines()[0].strip() if text else ""


def check_git(p: Probe) -> CheckResult:
    git = p.which("git")
    if not git:
        return CheckResult(
            "git",
            "Git",
            Status.ERROR,
            "git was not found in PATH.",
            Fix("winget", "Install Git", "winget install Git.Git", "Git.Git"),
        )
    _, version = p.run([git, "--version"])
    code, _ = p.run([git, "credential-manager", "--version"])
    if code != 0:
        return CheckResult(
            "git",
            "Git",
            Status.WARNING,
            f"{_first_line(version)}; Git Credential Manager not found, Enterprise downloads "
            "will not be able to sign in.",
            Fix("winget", "Install Git with Credential Manager", "winget install Git.Git", "Git.Git"),
        )
    return CheckResult("git", "Git", Status.OK, f"{_first_line(version)} with Credential Manager")


def _has_tool(folder: str | Path, tool: str) -> bool:
    return Path(folder, f"{tool}.exe").exists() or Path(folder, tool).exists()


def find_pg_bin(p: Probe, saved: str | None = None) -> str | None:
    """The folder the user picked wins; then PATH; then the newest Program Files\\PostgreSQL\\*\\bin."""
    if saved and Path(saved).is_dir():
        return saved
    psql = p.which("psql")
    if psql:
        return str(Path(psql).parent)
    candidates = p.glob(os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "PostgreSQL", "*", "bin"))

    def major(path: str) -> float:
        match = re.search(r"PostgreSQL[\\/](\d+(?:\.\d+)?)", path)
        return float(match.group(1)) if match else 0.0

    candidates = [c for c in candidates if _has_tool(c, "psql")]
    return max(candidates, key=major) if candidates else None


def check_pg_tools(p: Probe, saved: str | None = None) -> CheckResult:
    bin_dir = find_pg_bin(p, saved)
    if not bin_dir:
        return CheckResult(
            "pg_tools",
            "PostgreSQL tools",
            Status.ERROR,
            "psql, pg_dump and pg_restore were not found.",
            Fix("winget", "Install PostgreSQL", "winget install PostgreSQL.PostgreSQL.16", "PostgreSQL.PostgreSQL.16"),
        )
    missing = [t for t in PG_TOOLS if not _has_tool(bin_dir, t)]
    if missing:
        return CheckResult(
            "pg_tools",
            "PostgreSQL tools",
            Status.ERROR,
            f"Missing in {bin_dir}: {', '.join(missing)}.",
            Fix("pick_folder", "Point to the PostgreSQL bin folder"),
        )
    _, version = p.run([str(Path(bin_dir, "psql")), "--version"])
    return CheckResult("pg_tools", "PostgreSQL tools", Status.OK, f"{_first_line(version)} in {bin_dir}")


def check_postgres_port(p: Probe, host: str = "127.0.0.1", port: int = 5432) -> CheckResult:
    if p.port_open(host, port):
        return CheckResult("postgres", "PostgreSQL server", Status.OK, f"Listening on :{port}")
    return CheckResult(
        "postgres",
        "PostgreSQL server",
        Status.ERROR,
        f"Nothing is listening on {host}:{port}. Start the PostgreSQL service.",
        Fix("open_services", "Open Windows Services"),
    )


def check_wkhtmltopdf(p: Probe) -> CheckResult:
    exe = p.which("wkhtmltopdf")
    if not exe:
        default = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "wkhtmltopdf", "bin", "wkhtmltopdf.exe")
        exe = str(default) if default.exists() else None
    fix = Fix("winget", "Install wkhtmltopdf 0.12.6", "winget install wkhtmltopdf.wkhtmltox", "wkhtmltopdf.wkhtmltox")
    if not exe:
        return CheckResult("wkhtmltopdf", "wkhtmltopdf", Status.ERROR, "Not found. Odoo cannot print PDF reports.", fix)
    _, out = p.run([exe, "--version"])
    line = _first_line(out)
    if "0.12.6" in line and "patched qt" in line.lower():
        return CheckResult("wkhtmltopdf", "wkhtmltopdf", Status.OK, line)
    return CheckResult(
        "wkhtmltopdf",
        "wkhtmltopdf",
        Status.WARNING,
        f"{line or 'Unknown version'}; Odoo needs 0.12.6 with patched qt for correct headers and footers.",
        fix,
    )


def check_uv(p: Probe) -> CheckResult:
    uv = os.environ.get("ODOODECK_UV") or p.which("uv")
    if not uv:
        return CheckResult(
            "uv",
            "uv",
            Status.ERROR,
            "uv was not found; it should ship with OdooDeck.",
            Fix("reinstall", "Reinstall OdooDeck"),
        )
    _, out = p.run([uv, "--version"])
    return CheckResult("uv", "uv", Status.OK, _first_line(out) or uv)


LONG_PATHS_COMMAND = (
    "New-ItemProperty -Path HKLM:\\SYSTEM\\CurrentControlSet\\Control\\FileSystem "
    "-Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force"
)


def check_long_paths(p: Probe) -> CheckResult:
    enabled = p.long_paths_enabled()
    if enabled is None:
        return CheckResult("long_paths", "Long paths", Status.OK, "Not applicable on this platform")
    if enabled:
        return CheckResult("long_paths", "Long paths", Status.OK, "Enabled")
    return CheckResult(
        "long_paths",
        "Long paths",
        Status.WARNING,
        "Windows long paths are off; deep addon folders may fail to install.",
        Fix("show_steps", "Show how to enable (needs admin)", LONG_PATHS_COMMAND),
    )


def check_disk(p: Probe, path: Path) -> CheckResult:
    free = p.free_bytes(path)
    gb = free / 1024**3
    if free >= MIN_FREE_BYTES:
        return CheckResult("disk", "Disk space", Status.OK, f"{gb:.0f} GB free on {path.anchor or path}")
    return CheckResult(
        "disk",
        "Disk space",
        Status.WARNING,
        f"Only {gb:.1f} GB free on {path.anchor or path}; at least 5 GB is recommended.",
    )


def _checks(p: Probe, workspace: Path | None, pg_bin: str | None) -> dict[str, Callable[[], CheckResult]]:
    target = workspace or Path.home()
    return {
        "postgres": lambda: check_postgres_port(p),
        "pg_tools": lambda: check_pg_tools(p, pg_bin),
        "git": lambda: check_git(p),
        "wkhtmltopdf": lambda: check_wkhtmltopdf(p),
        "uv": lambda: check_uv(p),
        "long_paths": lambda: check_long_paths(p),
        "disk": lambda: check_disk(p, target),
    }


def run_all(probe: Probe | None = None, workspace: Path | None = None, pg_bin: str | None = None) -> list[CheckResult]:
    return [check() for check in _checks(probe or Probe(), workspace, pg_bin).values()]


def run_check(
    check_id: str, probe: Probe | None = None, workspace: Path | None = None, pg_bin: str | None = None
) -> CheckResult | None:
    check = _checks(probe or Probe(), workspace, pg_bin).get(check_id)
    return check() if check else None


class FixError(Exception):
    def __init__(self, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.title, self.detail = code, title, detail


def validate_pg_bin(folder: str) -> str:
    """The folder the user picked, if it holds psql, pg_dump and pg_restore."""
    path = Path(folder)
    if not path.is_absolute() or not path.is_dir():
        raise FixError("FOLDER_NOT_FOUND", "Choose an existing folder", folder)
    missing = [t for t in PG_TOOLS if not _has_tool(path, t)]
    if missing:
        raise FixError(
            "PG_TOOLS_MISSING", "That folder is not a PostgreSQL bin folder", f"Missing {', '.join(missing)}"
        )
    return str(path)


def winget_args(package: str) -> list[str]:
    # The PostgreSQL installer asks for the superuser password, so it runs with its own window.
    mode = "--interactive" if package.startswith("PostgreSQL.") else "--silent"
    return [
        "winget", "install", "--id", package, "--exact", mode,
        "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity",
    ]  # fmt: skip


def install_package(p: Probe, package: str, progress: Callable[[float, str], None]) -> str:
    """Install `package` with winget; returns the last line winget printed."""
    winget = p.which("winget")
    if not winget:
        raise FixError(
            "WINGET_MISSING",
            "winget is not available",
            "Install App Installer from the Microsoft Store, or run the command yourself.",
        )
    args = [winget, *winget_args(package)[1:]]
    lines: list[str] = []

    def on_line(line: str) -> None:
        text = line.strip()
        if not re.search(r"[A-Za-z]{3}", text):  # spinner frames and progress bars carry no words
            return
        lines.append(text)
        # winget downloads, then prints "Starting package install..." and runs the installer.
        progress(0.7 if any("starting package install" in x.lower() for x in lines) else 0.4, text)

    progress(0.1, f"Running winget install {package}")
    code = p.run_lines(args, on_line)
    p.refresh_path()
    last = lines[-1] if lines else ""
    if code == 0 or code in WINGET_NOTHING_TO_DO:
        return last or f"{package} is installed"
    raise FixError(
        "WINGET_FAILED", f"winget could not install {package}", "\n".join(lines[-5:]) or f"exit code {code:#x}"
    )
