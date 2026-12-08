"""Local git repositories standing in for GitHub: no test reaches the network."""

import subprocess
from pathlib import Path

ID = ["-c", "user.name=OdooDeck Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]


def g(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *ID, *args], cwd=cwd, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL
    )
    assert done.returncode == 0, f"git {' '.join(args)}: {done.stdout}{done.stderr}"
    return done.stdout.strip()


def commit(work: Path, name: str, text: str, message: str | None = None) -> str:
    (work / name).parent.mkdir(parents=True, exist_ok=True)
    (work / name).write_text(text, encoding="utf-8")
    g(work, "add", name)
    g(work, "commit", "-q", "-m", message or f"Change {name}")
    return g(work, "rev-parse", "HEAD")


def remote(tmp: Path, name: str, branches: list[str]) -> tuple[Path, Path]:
    """A bare repository with one commit per branch, plus the work tree used to add commits later.
    Returns (bare, work); the bare repository's file URL is `bare.as_uri()`."""
    bare, work = tmp / f"{name}.git", tmp / f"{name}-work"
    bare.mkdir(parents=True)
    g(bare, "init", "-q", "--bare")
    work.mkdir()
    g(work, "init", "-q")
    g(work, "remote", "add", "origin", str(bare))
    for b in branches:
        g(work, "checkout", "-q", "--orphan", b)
        g(work, "rm", "-rqf", "--ignore-unmatch", ".")
        commit(work, "release.py", f"version = '{b}'\n", f"Start {b}")
        g(work, "push", "-q", "origin", b)
    return bare, work


def advance(work: Path, branch: str, n: int) -> str:
    g(work, "checkout", "-q", branch)
    head = ""
    for i in range(n):
        head = commit(work, f"change_{branch}_{i}.py", f"x = {i}\n")
    g(work, "push", "-q", "origin", branch)
    return head
