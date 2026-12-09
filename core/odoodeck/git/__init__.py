"""The system git, run as a child process (spec: Git; decision: reuse Git Credential Manager).

Background calls never prompt. Only an explicit sign-in (Connect Enterprise) lets Git Credential Manager show
its window; OdooDeck never reads or stores the token itself.
"""

import os
import re
import shutil
import stat
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, Field

from odoodeck import procs

Progress = Callable[[float, str], None]

# Slow or stalled transfers end instead of hanging a job forever.
NETWORK = ["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=120"]

AUTH = re.compile(
    r"Authentication failed|could not read Username|terminal prompts disabled|Repository not found"
    r"|returned error: 40[13]|Permission denied|Invalid username or (password|token)",
    re.I,
)
NOT_FF = re.compile(
    r"Not possible to fast-forward|not possible to fast-forward|Diverging branches|would be overwritten"
    r"|Please commit your changes or stash them|non-fast-forward",
    re.I,
)
NETWORK_DOWN = re.compile(
    r"Could not resolve host|unable to access|Failed to connect|timed out|Operation too slow", re.I
)


class GitError(Exception):
    def __init__(self, code: str, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.code, self.title, self.detail = code, title, detail


def exe() -> str:
    found = shutil.which("git")
    if not found:
        raise GitError("GIT_MISSING", "git was not found", "Install it from the Health screen.")
    return found


def environment(interactive: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"  # git itself never waits on a console nobody sees
    env["LC_ALL"] = env["LANGUAGE"] = "C"  # English messages, so errors can be told apart
    env["GIT_OPTIONAL_LOCKS"] = "0"  # status and diff never rewrite the index of the user's repository
    if interactive:
        env.pop("GCM_INTERACTIVE", None)
    else:
        env["GCM_INTERACTIVE"] = "never"
    return env


def classify(output: str, what: str) -> GitError:
    tail = "\n".join(line for line in output.strip().splitlines()[-8:] if line.strip())
    if AUTH.search(output):
        return GitError("GIT_AUTH_REQUIRED", "GitHub access is needed", tail or None)
    if NOT_FF.search(output):
        return GitError("GIT_NOT_FAST_FORWARD", "Local changes block the update", tail or None)
    if NETWORK_DOWN.search(output):
        return GitError("GIT_NETWORK", "Can't reach the git server", tail or None)
    return GitError("GIT_FAILED", f"git {what} failed", tail or None)


def run(
    args: list[str],
    cwd: Path | None = None,
    *,
    interactive: bool = False,
    on_line: Callable[[str], None] | None = None,
    runner: procs.Runner = procs.run_lines,
) -> str:
    """Run `git <args>`; return its output, or raise a classified GitError.

    Without `on_line`, the output is stdout alone: warnings on stderr (say, about line endings) would otherwise
    end up inside paths and hashes the callers parse. Stderr still classifies a failure."""
    what = next((a for a in args if not a.startswith("-") and "=" not in a), "command")
    if on_line is None and runner is procs.run_lines:
        proc = subprocess.run(
            [exe(), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=environment(interactive),
            cwd=str(cwd) if cwd else None,
            creationflags=procs.NO_WINDOW,
            check=False,
        )
        stdout = proc.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
        if proc.returncode != 0:
            raise classify(proc.stderr.decode("utf-8", "replace") + "\n" + stdout, what)
        return stdout
    lines: list[str] = []

    def collect(line: str) -> None:
        lines.append(line)
        if on_line:
            on_line(line)

    code = runner([exe(), *args], collect, env=environment(interactive), cwd=str(cwd) if cwd else None)
    output = "\n".join(lines)
    if code != 0:
        what = next((a for a in args if not a.startswith("-") and "=" not in a), "command")
        raise classify(output, what)
    return output


def out(args: list[str], cwd: Path | None = None) -> str:
    return run(args, cwd).strip()


def toplevel(folder: Path) -> Path | None:
    """The repository `folder` belongs to, if git tracks anything in it. A folder that only sits inside some
    unrelated repository (say, an untracked folder in a parent checkout) does not count."""
    if not folder.is_dir():
        return None
    try:
        top = Path(out(["rev-parse", "--show-toplevel"], folder))
    except GitError:
        return None
    if top.resolve() == folder.resolve():
        return top
    try:
        tracked = out(["ls-files", "--", "."], folder)
    except GitError:
        return None
    return top if tracked else None


def is_root(folder: Path) -> bool:
    """`folder` is itself the top of a repository (version trees must be, not a folder inside one)."""
    top = toplevel(folder)
    return top is not None and top.resolve() == folder.resolve()


def branch(repo: Path) -> str | None:
    try:
        return out(["symbolic-ref", "--quiet", "--short", "HEAD"], repo) or None
    except GitError:
        return None  # detached HEAD


def head(repo: Path) -> str | None:
    try:
        return out(["rev-parse", "HEAD"], repo)
    except GitError:
        return None


def is_shallow(repo: Path) -> bool:
    try:
        return out(["rev-parse", "--is-shallow-repository"], repo) == "true"
    except GitError:
        return False


def changed_files(repo: Path) -> list[str]:
    """Tracked files with local changes (untracked files never block a fast-forward of their own)."""
    # Not out(): stripping would eat the leading space of the first " M path" line.
    lines = run(["status", "--porcelain=v1", "--untracked-files=no"], repo).splitlines()
    return [line[3:] for line in lines if len(line) > 3]


def ls_remote_heads(url: str, interactive: bool = False) -> list[str]:
    output = run([*NETWORK, "ls-remote", "--heads", url], interactive=interactive)
    return [line.split("refs/heads/", 1)[1] for line in output.splitlines() if "refs/heads/" in line]


def fetch_branch(repo: Path, name: str, on_line: Callable[[str], None] | None = None) -> None:
    """Fetch `name` from origin into FETCH_HEAD. A shallow clone only deepens back to a day before HEAD,
    enough to connect the new commits to it; a full clone is never made shallow."""
    args = [*NETWORK, "fetch", "--no-tags", "--progress", "origin", name]
    if is_shallow(repo):
        stamp = int(out(["log", "-1", "--format=%ct", "HEAD"], repo))
        since = datetime.fromtimestamp(stamp, UTC) - timedelta(days=1)
        args.insert(len(NETWORK) + 1, f"--shallow-since={since:%Y-%m-%d %H:%M:%S} +0000")
    run(args, repo, on_line=on_line)


def count(repo: Path, revs: str) -> int:
    return int(out(["rev-list", "--count", revs], repo))


PHASES = (("Receiving objects", 0.0, 0.75), ("Resolving deltas", 0.75, 0.9), ("Updating files", 0.9, 1.0))
PERCENT = re.compile(r"^(?:remote: )?([A-Za-z ]+):\s+(\d+)%")


def progress_line(progress: Progress, start: float, span: float) -> Callable[[str], None]:
    """Turn git's --progress lines into one fraction between `start` and `start + span`."""

    def on_line(line: str) -> None:
        m = PERCENT.match(line.strip())
        if not m:
            return
        for name, lo, hi in PHASES:
            if m.group(1).strip() == name:
                within = lo + (hi - lo) * int(m.group(2)) / 100
                progress(start + span * within, f"{name} {m.group(2)}%")
                return

    return on_line


def clone(url: str, branch_name: str, dest: Path, progress: Progress, start: float = 0.0, span: float = 1.0) -> None:
    """Shallow single-branch clone into `dest`, through `<dest>.part` so a failed clone leaves nothing."""
    part = dest.with_name(dest.name + ".part")
    if part.exists():
        remove_tree(part)
    part.parent.mkdir(parents=True, exist_ok=True)
    args = [*NETWORK, "clone", "--progress", "--depth", "1", "--single-branch", "--branch", branch_name, url, str(part)]
    try:
        run(args, on_line=progress_line(progress, start, span))
        part.rename(dest)
    except BaseException:
        remove_tree(part)
        raise


def remove_tree(path: Path) -> None:
    """rmtree that also removes git's read-only object files."""

    def retry(func: Callable[..., object], name: str, _exc: BaseException) -> None:
        os.chmod(name, stat.S_IWRITE)
        func(name)

    if path.exists():
        shutil.rmtree(path, onexc=retry)


class RepoStatus(BaseModel):
    """One addon repository, from `git status --porcelain=v2 --branch`."""

    name: str
    path: str
    folders: list[str] = Field(description="addons_path entries that live in this repository")
    branch: str | None = Field(description="None when HEAD is detached")
    head: str | None
    upstream: str | None
    ahead: int = 0
    behind: int = 0
    changed: int = Field(default=0, description="Tracked files with local changes")
    untracked: int = 0
    conflicts: int = 0
    last_commit: str | None = None
    last_commit_at: str | None = None
    branches: list[str] = Field(default_factory=list, description="Local branches, then remote-only ones")


def status(repo: Path, name: str, folders: list[str]) -> RepoStatus:
    s = RepoStatus(name=name, path=str(repo), folders=folders, branch=None, head=None, upstream=None)
    for line in out(["status", "--porcelain=v2", "--branch"], repo).splitlines():
        if line.startswith("# branch.oid "):
            oid = line.split()[2]
            s.head = None if oid == "(initial)" else oid
        elif line.startswith("# branch.head "):
            name_ = line.split(maxsplit=2)[2]
            s.branch = None if name_ == "(detached)" else name_
        elif line.startswith("# branch.upstream "):
            s.upstream = line.split(maxsplit=2)[2]
        elif line.startswith("# branch.ab "):
            _, _, a, b = line.split()
            s.ahead, s.behind = int(a), abs(int(b))
        elif line[:2] in ("1 ", "2 "):
            s.changed += 1
        elif line.startswith("u "):
            s.conflicts += 1
        elif line.startswith("? "):
            s.untracked += 1
    if s.head:
        subject, _, when = out(["log", "-1", "--format=%s%x00%cI"], repo).partition("\x00")
        s.last_commit, s.last_commit_at = subject, when
    s.branches = branches(repo)
    return s


def branches(repo: Path) -> list[str]:
    local = out(["for-each-ref", "--format=%(refname:short)", "refs/heads"], repo).splitlines()
    remote = out(["for-each-ref", "--format=%(refname:short)", "refs/remotes"], repo).splitlines()
    extra = []
    for ref in remote:
        _, _, short = ref.partition("/")
        if short and short != "HEAD" and short not in local and short not in extra:
            extra.append(short)
    return sorted(local) + sorted(extra)
