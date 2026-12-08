"""The addon repositories of a project (spec: Git): status, fetch, pull --ff-only and switch."""

from pathlib import Path

from pydantic import BaseModel, Field

from odoodeck.git import NETWORK, GitError, RepoStatus, branches, run, status, toplevel
from odoodeck.workspace import project_toml


class ProjectGitOut(BaseModel):
    repos: list[RepoStatus]
    not_git: list[str] = Field(description="Addon folders that are not in a git repository")


def repos(project_file: Path) -> list[tuple[str, Path, list[str]]]:
    """(name, repository root, addon folders in it) for each repository behind the project's addons paths.
    Two folders in one repository make one entry; names are the root folder's, made unique."""
    project = project_toml.read(project_file)
    found: dict[str, tuple[Path, list[str]]] = {}
    for value in project.paths.addons:
        folder = project_toml.resolve(project_file, value)
        top = toplevel(folder)
        if top is None:
            continue
        key = str(top.resolve()).lower()
        found.setdefault(key, (top, []))[1].append(str(folder))
    out: list[tuple[str, Path, list[str]]] = []
    used: set[str] = set()
    for top, folders in found.values():
        name, n = top.name, 2
        while name.lower() in used:
            name, n = f"{top.name}-{n}", n + 1
        used.add(name.lower())
        out.append((name, top, folders))
    return out


def project_status(project_file: Path) -> ProjectGitOut:
    found = repos(project_file)
    in_repo = {f for _, _, folders in found for f in folders}
    project = project_toml.read(project_file)
    folders = [str(project_toml.resolve(project_file, v)) for v in project.paths.addons]
    return ProjectGitOut(
        repos=[status(top, name, fs) for name, top, fs in found],
        not_git=[f for f in folders if f not in in_repo],
    )


def find(project_file: Path, name: str) -> tuple[Path, list[str]]:
    for repo_name, top, folders in repos(project_file):
        if repo_name.lower() == name.lower():
            return top, folders
    raise GitError("GIT_REPO_NOT_FOUND", f"No addon repository {name} in this project")


def _status(project_file: Path, name: str) -> RepoStatus:
    top, folders = find(project_file, name)
    return status(top, name, folders)


def fetch(project_file: Path, name: str) -> RepoStatus:
    top, _ = find(project_file, name)
    run([*NETWORK, "fetch", "--prune", "--all"], top)
    return _status(project_file, name)


def pull(project_file: Path, name: str) -> RepoStatus:
    """Fast-forward only: local commits or changes in the way stop it and nothing moves."""
    top, folders = find(project_file, name)
    current = status(top, name, folders)
    if current.branch is None:
        raise GitError("GIT_DETACHED", f"{name} has no branch checked out", "Switch to a branch first.")
    if current.upstream is None:
        raise GitError("GIT_NO_UPSTREAM", f"{current.branch} does not track a remote branch", "Push it once first.")
    try:
        run([*NETWORK, "pull", "--ff-only", "--no-rebase"], top)
    except GitError as exc:
        if exc.code == "GIT_NOT_FAST_FORWARD" and current.ahead:
            exc.title = f"{current.branch} has {current.ahead} local commit(s) not on {current.upstream}"
        raise
    return _status(project_file, name)


def switch(project_file: Path, name: str, branch: str) -> RepoStatus:
    """Check out a local branch, or create one that tracks the remote branch of that name."""
    top, _ = find(project_file, name)
    if branch not in branches(top):  # also keeps option-like names away from the command line
        raise GitError("GIT_BRANCH_NOT_FOUND", f"No branch {branch} in {name}", "Fetch first if it is new.")
    try:
        run(["switch", branch], top)
    except GitError as exc:
        if exc.code == "GIT_NOT_FAST_FORWARD":  # "would be overwritten by checkout"
            raise GitError("GIT_DIRTY", f"Local changes in {name} block the switch", exc.detail) from exc
        raise
    return _status(project_file, name)
