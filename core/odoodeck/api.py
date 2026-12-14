"""Local HTTP API (spec: Local API). Bound to 127.0.0.1, every call needs the session token."""

import asyncio
import logging
import secrets
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, closing
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware

from odoodeck import (
    __version__,
    credentials,
    db,
    diagnostics,
    envs,
    git,
    gitignore,
    health,
    paths,
    preferences,
    project_config,
    projects,
    settings,
    state,
    state_repair,
    upgrade,
    versions,
    workspace,
)
from odoodeck.db import backups, snapshots
from odoodeck.events import EventBus
from odoodeck.git import repos
from odoodeck.jobs import JobContext, JobError, JobManager, JobState
from odoodeck.runner import InstanceInfo, Runner, RunnerError, State, entry_dict, prepare
from odoodeck.upgrade import modules as project_modules
from odoodeck.upgrade import run as upgrade_run
from odoodeck.upgrade.watch import ChangeWatcher
from odoodeck.workspace import new_project as new_project_mod
from odoodeck.workspace import project_toml
from odoodeck.workspace.models import ApplyResult, ImportPlan, ProjectToml

TAURI_ORIGINS = ("http://tauri.localhost", "https://tauri.localhost", "tauri://localhost")

log = logging.getLogger("odoodeck.api")


class FixOut(BaseModel):
    action: str
    label: str
    command: str | None = None


class CheckOut(BaseModel):
    id: str
    label: str
    status: Literal["ok", "warning", "error"]
    detail: str
    fix: FixOut | None = None


class HealthOut(BaseModel):
    version: str
    checks: list[CheckOut]


class JobOut(BaseModel):
    id: str
    kind: str
    state: Literal["queued", "running", "done", "failed", "cancelled"]
    progress: float
    message: str | None = None
    error: str | None = None
    error_code: str | None = None
    error_data: dict[str, Any] | None = Field(default=None, description="Details the GUI offers a fix with")
    created_at: str
    finished_at: str | None = None


class FixIn(BaseModel):
    check_id: str
    path: str | None = None


class CredentialsOut(BaseModel):
    pg_user: str
    pg_password_saved: bool
    master_password_saved: bool


class CredentialsIn(BaseModel):
    pg_user: str | None = None
    pg_password: str | None = None
    master_password: str | None = None


class InstanceOut(BaseModel):
    project_id: int
    state: State
    pid: int | None = None
    http_port: int | None = None
    gevent_port: int | None = None
    started_at: str | None = None
    error_code: str | None = None
    error: str | None = None


class LogEntryOut(BaseModel):
    seq: int
    level: str
    message: str
    time: str | None = None
    pid: int | None = None
    db: str | None = None
    logger: str | None = None
    file: str | None = None
    line: int | None = None


class GitignoreIn(BaseModel):
    decision: Literal["add", "skip"]


class SyncIn(BaseModel):
    recreate: bool = False


class SnapshotIn(BaseModel):
    label: str | None = None
    force: bool = False  # end the running instance's connections instead of refusing


class DatabaseIn(BaseModel):
    name: str
    project_id: int
    demo: bool = False
    link: bool = True  # name it in project.toml when the project has no database yet


class RestoreIn(BaseModel):
    file: str  # a local .zip (Odoo backup) or .dump (pg_dump -Fc)
    name: str | None = None  # default: the file name
    project_id: int | None = None
    neutralize: bool = True  # on by default, so a production copy sends no mail and charges no cards
    snapshot: bool = True  # take an "After restore" snapshot
    link: bool = True
    confirm: str | None = None  # repeats `name` to restore over a database that already exists


class DownloadIn(BaseModel):
    version: str  # a series branch, such as "18.0"
    edition: Literal["community", "enterprise"] = "community"  # enterprise also clones community if missing
    root: str | None = None  # default: the last imported workspace


class SwitchIn(BaseModel):
    branch: str


class ScanIn(BaseModel):
    path: str


class ApplyIn(BaseModel):
    path: str
    project_ids: list[str] | None = None
    overwrite: bool = False


def _folder(path: str) -> Path:
    folder = Path(path)
    if not folder.is_absolute() or not folder.is_dir():
        raise ProblemError(422, "FOLDER_NOT_FOUND", "Choose an existing folder", detail=path)
    return folder


def _install(package: str, ctx: JobContext) -> str:
    try:
        return health.install_package(health.Probe(), package, lambda f, m: ctx.progress(f, m))
    except health.FixError as exc:
        raise JobError(f"{exc.title}. {exc.detail}" if exc.detail else exc.title) from exc


def _env_sync(path: Path, recreate: bool, ctx: JobContext) -> envs.SyncResult:
    try:
        return envs.sync(path, lambda f, m: ctx.progress(f, m), recreate)
    except envs.EnvError as exc:
        raise JobError(f"{exc.title}. {exc.detail}" if exc.detail else exc.title) from exc


DB_STATUS = {
    "PG_UNREACHABLE": 503,
    "PG_AUTH_FAILED": 502,
    "DB_NOT_FOUND": 404,
    "DB_EXISTS": 409,
    "DB_IN_USE": 409,
    "DB_BUSY": 409,
    "SNAPSHOT_NOT_FOUND": 404,
    "BACKUP_NOT_FOUND": 404,
    "FILESTORE_EXISTS": 409,
}


def db_problem(exc: db.DbError) -> "ProblemError":
    fix = {"action": "credentials", "label": "Save the PostgreSQL password"} if exc.code == "PG_AUTH_FAILED" else None
    return ProblemError(DB_STATUS.get(exc.code, 422), exc.code, exc.title, exc.detail, fix)


def job_error(exc: db.DbError | RunnerError | envs.EnvError) -> JobError:
    return JobError(f"{exc.title}. {exc.detail}" if exc.detail else exc.title, exc.code)


GIT_STATUS = {
    "GIT_MISSING": 503,
    "GIT_AUTH_REQUIRED": 403,
    "GIT_NETWORK": 502,
    "GIT_FAILED": 502,
    "GIT_NOT_FAST_FORWARD": 409,
    "GIT_DETACHED": 409,
    "GIT_NO_UPSTREAM": 409,
    "GIT_DIRTY": 409,
    "GIT_REPO_NOT_FOUND": 404,
    "GIT_BRANCH_NOT_FOUND": 404,
    "VERSION_NOT_FOUND": 404,
    "VERSION_EXISTS": 409,
    "VERSION_BUSY": 409,
    "VERSION_NOT_GIT": 409,
    "VERSION_UNSUPPORTED": 422,
}


def git_problem(exc: git.GitError | versions.VersionError) -> "ProblemError":
    fix = {"action": "connect_enterprise", "label": "Connect Enterprise"} if exc.code == "GIT_AUTH_REQUIRED" else None
    return ProblemError(GIT_STATUS.get(exc.code, 422), exc.code, exc.title, exc.detail, fix)


def git_job_error(exc: git.GitError | versions.VersionError) -> JobError:
    return JobError(f"{exc.title}. {exc.detail}" if exc.detail else exc.title, exc.code)


class ProblemError(Exception):
    """An error the GUI can show as is: stable `code`, plain `title`, optional one-click `fix`."""

    def __init__(
        self, status: int, code: str, title: str, detail: str | None = None, fix: dict[str, str] | None = None
    ) -> None:
        super().__init__(title)
        self.status, self.code, self.title, self.detail, self.fix = status, code, title, detail, fix


def problem_response(err: ProblemError) -> JSONResponse:
    if err.status != 422:  # 422s answer what the user is typing; they would flood the log
        log.warning("%s %s: %s%s", err.status, err.code, err.title, f" ({err.detail})" if err.detail else "")
    body: dict[str, Any] = {
        "type": f"urn:odoodeck:error:{err.code.lower().replace('_', '-')}",
        "title": err.title,
        "status": err.status,
        "code": err.code,
    }
    if err.detail:
        body["detail"] = err.detail
    if err.fix:
        body["fix"] = err.fix
    return JSONResponse(body, status_code=err.status, media_type="application/problem+json")


def create_app(
    token: str,
    bus: EventBus,
    jobs: JobManager,
    allowed_hosts: Iterable[str],
    extra_origins: Iterable[str] = (),
    runner: Runner | None = None,
    state_notice: state_repair.RepairNotice | None = None,
) -> FastAPI:
    hosts = set(allowed_hosts)
    run = runner or Runner(bus)
    origins = [*TAURI_ORIGINS, *extra_origins]
    expected = f"Bearer {token}"

    def running_projects() -> list[tuple[int, Path]]:
        with closing(state.connect()) as conn:
            found = [(i.project_id, projects.toml_of(conn, i.project_id)) for i in run.all() if i.state == "running"]
        return [(pid, path) for pid, path in found if path is not None]

    watcher = ChangeWatcher(bus, running_projects)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        bus.bind_loop(asyncio.get_running_loop())
        watcher.start()
        yield
        watcher.stop()
        run.stop_all()
        jobs.shutdown()

    app = FastAPI(
        title="OdooDeck core",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def host_guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        # Blocks DNS rebinding: a page on another domain resolving to 127.0.0.1 sends its own Host.
        if request.headers.get("host") not in hosts:
            return problem_response(ProblemError(400, "BAD_HOST", "Requests must target 127.0.0.1"))
        return await call_next(request)

    @app.exception_handler(ProblemError)
    async def on_problem(_: Request, exc: ProblemError) -> JSONResponse:
        return problem_response(exc)

    @app.exception_handler(StarletteHTTPException)
    async def on_http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return problem_response(ProblemError(exc.status_code, f"HTTP_{exc.status_code}", str(exc.detail)))

    @app.exception_handler(RequestValidationError)
    async def on_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return problem_response(
            ProblemError(422, "INVALID_REQUEST", "The request is not valid", detail=str(exc.errors()))
        )

    def require_token(request: Request) -> None:
        if not secrets.compare_digest(request.headers.get("authorization", ""), expected):
            raise ProblemError(401, "UNAUTHORIZED", "Missing or wrong session token")

    v1 = APIRouter(prefix="/api/v1", dependencies=[Depends(require_token)])

    @v1.get("/state/repair")
    def get_state_repair() -> state_repair.RepairNotice | None:
        """What the core found and rebuilt when state.db was damaged at start; null when it was sound."""
        return state_notice

    @v1.get("/health")
    def get_health() -> HealthOut:
        checks = health.run_all(pg_bin=settings.get(settings.PG_BIN))
        return HealthOut.model_validate({"version": __version__, "checks": [c.to_dict() for c in checks]})

    @v1.post("/health/fix", status_code=202)
    def health_fix(body: FixIn) -> JobOut:
        """Run the fix of one check. The core reads the fix from the check itself, never from the request."""
        result = health.run_check(body.check_id, pg_bin=settings.get(settings.PG_BIN))
        if result is None:
            raise ProblemError(404, "CHECK_NOT_FOUND", f"No check {body.check_id}")
        fix = result.fix
        if fix is None or fix.action not in health.RUNNABLE:
            raise ProblemError(409, "NO_FIX", "This check has no fix OdooDeck can run")
        if fix.action == "pick_folder":
            try:
                folder = health.validate_pg_bin(body.path or "")
            except health.FixError as exc:
                raise ProblemError(422, exc.code, exc.title, exc.detail) from exc
            settings.put(settings.PG_BIN, folder)
            job = jobs.submit("health.fix", lambda ctx: f"Using {folder}")
        elif fix.action == "open_services":
            job = jobs.submit("health.fix", lambda ctx: health.Probe().open("services.msc"))
        else:
            package = fix.package or ""
            job = jobs.submit("health.fix", lambda ctx: _install(package, ctx))
        return JobOut.model_validate(job.to_dict())

    @v1.get("/settings")
    def get_settings() -> preferences.SettingsOut:
        """PostgreSQL login, pg_bin, port pools and Odoo remotes. Passwords only say whether one is saved."""
        with closing(state.connect()) as conn:
            return preferences.read(conn)

    @v1.patch("/settings")
    def patch_settings(body: preferences.SettingsIn) -> preferences.SettingsOut:
        """Change settings; fields left out stay, an empty string resets one. Nothing is written if one is bad."""
        with closing(state.connect()) as conn:
            try:
                return preferences.save(conn, body)
            except preferences.SettingsError as exc:
                raise ProblemError(422, exc.code, exc.title, exc.detail) from exc
            except credentials.CredentialsError as exc:
                raise ProblemError(500, "CREDENTIALS_FAILED", "The secret could not be saved", str(exc)) from exc

    @v1.post("/settings/test-pg")
    def test_pg(body: preferences.PgTestIn) -> preferences.PgTestOut:
        """Log in to PostgreSQL with these values (or the saved ones) without saving anything."""
        with closing(state.connect()) as conn:
            try:
                return preferences.test_pg(conn, body)
            except db.DbError as exc:
                raise db_problem(exc) from exc

    @v1.post("/diagnostics")
    def save_diagnostics(body: diagnostics.DiagnosticsIn) -> diagnostics.DiagnosticsOut:
        """Zip versions, health results, settings and the last log lines, with secrets redacted."""
        try:
            return diagnostics.build(body.path, run.info)
        except diagnostics.DiagnosticsError as exc:
            raise ProblemError(exc.status, exc.code, exc.title, detail=exc.detail) from exc

    @v1.get("/settings/credentials")
    def get_credentials() -> CredentialsOut:
        """Which secrets are saved; the secrets themselves are never returned."""
        user = credentials.default_pg_user()
        return CredentialsOut(
            pg_user=user,
            pg_password_saved=credentials.pg_password(user) is not None,
            master_password_saved=credentials.master_password() is not None,
        )

    @v1.put("/settings/credentials")
    def put_credentials(body: CredentialsIn) -> CredentialsOut:
        try:
            if body.pg_user:
                settings.put(credentials.PG_USER, body.pg_user)
            if body.pg_password:
                credentials.set_pg_password(credentials.default_pg_user(), body.pg_password)
            if body.master_password:
                credentials.set_master_password(body.master_password)
        except credentials.CredentialsError as exc:
            raise ProblemError(500, "CREDENTIALS_FAILED", "The secret could not be saved", str(exc)) from exc
        return get_credentials()

    @v1.get("/jobs/{job_id}")
    def get_job(job_id: str) -> JobOut:
        job = jobs.get(job_id)
        if job is None:
            raise ProblemError(404, "JOB_NOT_FOUND", f"No job {job_id}")
        return JobOut.model_validate(job.to_dict())

    @v1.post("/workspace/scan", status_code=202)
    def workspace_scan(body: ScanIn) -> JobOut:
        root = _folder(body.path)
        job = jobs.submit("workspace.scan", lambda ctx: workspace.scan(root, ctx.progress, ctx.check_cancelled))
        return JobOut.model_validate(job.to_dict())

    def finished(job_id: str, kind: str) -> Any:
        job = jobs.get(job_id)
        if job is None or job.kind != kind:
            raise ProblemError(404, "JOB_NOT_FOUND", f"No {kind} job {job_id}")
        if job.state != JobState.DONE:
            raise ProblemError(409, "JOB_NOT_DONE", "The job has not finished", detail=str(job.state))
        return job.result

    @v1.get("/jobs/{job_id}/backup")
    def backup_result(job_id: str) -> backups.BackupOut:
        """Where a finished backup job wrote its zip."""
        return backups.BackupOut.model_validate(finished(job_id, "db.backup"))

    @v1.get("/jobs/{job_id}/restore")
    def restore_result(job_id: str) -> backups.RestoreOut:
        return backups.RestoreOut.model_validate(finished(job_id, "db.restore"))

    @v1.get("/workspace/scan/{job_id}/plan")
    def workspace_plan(job_id: str) -> ImportPlan:
        job = jobs.get(job_id)
        if job is None or job.kind != "workspace.scan":
            raise ProblemError(404, "JOB_NOT_FOUND", f"No scan job {job_id}")
        if job.state != JobState.DONE:
            raise ProblemError(409, "JOB_NOT_DONE", "The scan has not finished", detail=str(job.state))
        plan: ImportPlan = job.result
        return plan

    @v1.get("/projects")
    def list_projects() -> list[projects.ProjectOut]:
        with closing(state.connect()) as conn:
            return projects.list_projects(conn, run.info)

    def project_file(project_id: int) -> Path:
        with closing(state.connect()) as conn:
            path = projects.toml_of(conn, project_id)
        if path is None:
            raise ProblemError(404, "PROJECT_NOT_FOUND", f"No project {project_id}")
        return path

    def start_job(project_id: int, restart: bool = False) -> JobOut:
        path = project_file(project_id)
        repo = gitignore.needs_decision(path.parent)
        if repo is not None:
            raise ProblemError(
                409,
                "GITIGNORE_DECISION",
                "Add .odoodeck/ to this repo's .gitignore?",
                f"{repo} is a git repository. OdooDeck writes odoo.conf (with passwords) and logs to .odoodeck/.",
                fix={"action": "gitignore", "label": "Add .odoodeck/ to .gitignore"},
            )
        if not restart and run.info(project_id).state in ("starting", "running", "stopping"):
            raise ProblemError(409, "ALREADY_RUNNING", "The project is already running")

        def work(ctx: JobContext) -> InstanceInfo:
            if restart:
                ctx.progress(0.05, "Stopping")
                run.stop(project_id, wait=True)
            try:
                return run.start(project_id, path, lambda f, m: ctx.progress(f, m))
            except RunnerError as exc:
                raise JobError(f"{exc.title}. {exc.detail}" if exc.detail else exc.title, exc.code) from exc

        job = jobs.submit("instance.restart" if restart else "instance.start", work)
        return JobOut.model_validate(job.to_dict())

    @v1.get("/projects/{project_id}")
    def get_project(project_id: int) -> projects.ProjectDetail:
        """The folder, database, Python series and addons path of one project."""
        path = project_file(project_id)
        try:
            return projects.detail(path)
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc

    @v1.post("/projects", status_code=201)
    def new_project(body: new_project_mod.NewProjectIn, dry_run: bool = False) -> new_project_mod.NewProjectOut:
        """Make the project folder, write its project.toml and register it. Create its database afterwards with
        POST /databases, or pass an existing one. `dry_run` only checks the input (id 0)."""
        with closing(state.connect()) as conn:
            try:
                if dry_run:
                    return new_project_mod.check(conn, body)
                return new_project_mod.create(conn, body)
            except new_project_mod.NewProjectError as exc:
                raise ProblemError(exc.status, exc.code, exc.title, exc.detail) from exc
            except OSError as exc:
                raise ProblemError(
                    409, "FOLDER_NOT_WRITABLE", "The project folder could not be written", str(exc)
                ) from exc

    def config_out(project_id: int, path: Path, project: ProjectToml) -> project_config.ConfigOut:
        running = run.info(project_id).state in ("starting", "running")
        with closing(state.connect()) as conn:
            return project_config.describe(conn, project_id, path, project, running)

    @v1.get("/projects/{project_id}/config")
    def get_config(project_id: int) -> project_config.ConfigOut:
        """project.toml as it stands, and the odoo.conf and flags a start would use (secrets masked)."""
        path = project_file(project_id)
        try:
            return config_out(project_id, path, project_toml.read(path))
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc

    @v1.patch("/projects/{project_id}")
    def patch_project(
        project_id: int, body: project_config.ConfigPatch, dry_run: bool = False
    ) -> project_config.ConfigOut:
        """Change the database, server settings, addons folders or extra options in project.toml. With dry_run,
        only check and preview. Applies on the next start."""
        path = project_file(project_id)
        try:
            current = project_toml.read(path)
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc
        try:
            changed = project_config.apply(path, current, body)
        except project_config.ConfigError as exc:
            raise ProblemError(422, exc.code, exc.title, exc.detail) from exc
        if not dry_run:
            try:
                project_config.save(path, changed)
            except OSError as exc:
                raise ProblemError(409, "PROJECT_TOML_LOCKED", "project.toml could not be written", str(exc)) from exc
        return config_out(project_id, path, changed)

    @v1.post("/projects/{project_id}/start", status_code=202)
    def start_project(project_id: int) -> JobOut:
        """Sync the env if needed, resolve ports, write odoo.conf and spawn Odoo (job)."""
        return start_job(project_id)

    @v1.post("/projects/{project_id}/restart", status_code=202)
    def restart_project(project_id: int) -> JobOut:
        return start_job(project_id, restart=True)

    @v1.post("/projects/{project_id}/stop")
    def stop_project(project_id: int) -> InstanceOut:
        project_file(project_id)
        return InstanceOut.model_validate(asdict(run.stop(project_id)))

    @v1.get("/projects/{project_id}/instance")
    def get_instance(project_id: int) -> InstanceOut:
        project_file(project_id)
        return InstanceOut.model_validate(asdict(run.info(project_id)))

    @v1.get("/projects/{project_id}/logs")
    def get_logs(project_id: int, since: int = 0, level: str | None = None, q: str | None = None) -> list[LogEntryOut]:
        """Buffered log entries after `since` (a seq); `level` keeps that level and above."""
        project_file(project_id)
        return [LogEntryOut.model_validate(entry_dict(e)) for e in run.logs(project_id, since, level, q)]

    @v1.post("/projects/{project_id}/gitignore")
    def decide_gitignore(project_id: int, body: GitignoreIn) -> dict[str, str]:
        """Answer once per repo: add .odoodeck/ to its .gitignore, or leave the file alone."""
        gitignore.decide(project_file(project_id).parent, body.decision)
        return {"decision": body.decision}

    # --- databases (spec: Local API, /databases) ------------------------------------------------------

    @v1.get("/databases")
    def list_databases() -> list[db.DatabaseOut]:
        """All databases with size, Odoo version, filestore and the project that uses each."""
        with closing(state.connect()) as conn:
            try:
                return db.list_databases(db.server(conn), conn)
            except db.DbError as exc:
                raise db_problem(exc) from exc

    @v1.post("/databases", status_code=202)
    def create_database(body: DatabaseIn) -> JobOut:
        """Create a database with the project's Odoo: `-i base --stop-after-init` (job)."""
        path = project_file(body.project_id)
        try:
            db.check_name(body.name)
        except db.DbError as exc:
            raise db_problem(exc) from exc

        def work(ctx: JobContext) -> dict[str, Any]:
            try:
                cmd = prepare(body.project_id, path, lambda f, m: ctx.progress(f * 0.3, m), check_free=False)
                db.create(db.server(), body.name, cmd.args, cmd.cwd, cmd.major, ctx.progress, body.demo)
            except (db.DbError, RunnerError, envs.EnvError) as exc:
                raise job_error(exc) from exc
            linked = body.link and db.link_project(path, body.name)
            return {"name": body.name, "linked": linked}

        return JobOut.model_validate(jobs.submit("db.create", work).to_dict())

    @v1.delete("/databases/{name}")
    def drop_database(name: str, confirm: str = "") -> dict[str, str]:
        """Drop a database and its filestore. `confirm` must repeat the name."""
        if confirm != name:
            raise ProblemError(422, "CONFIRM_MISMATCH", "Type the database name to confirm", f"Expected {name}")
        with closing(state.connect()) as conn:
            link = db.links(conn).get(name)
            if link and run.info(link.project_id).state in ("starting", "running", "stopping"):
                raise ProblemError(409, "DB_IN_USE", f"{link.name} is running on {name}", "Stop it first.")
            try:
                srv = db.server(conn)
                snapshots.delete_all(srv, name, db.data_dir(link))
                db.drop(srv, name, db.filestore(name, link))
            except db.DbError as exc:
                raise db_problem(exc) from exc
        return {"dropped": name}

    def running_link(name: str) -> db.Link | None:
        with closing(state.connect()) as conn:
            link = db.links(conn).get(name)
        return link if link and run.info(link.project_id).state in ("starting", "running", "stopping") else None

    @v1.get("/databases/{name}/snapshots")
    def list_snapshots(name: str) -> list[snapshots.SnapshotOut]:
        with closing(state.connect()) as conn:
            return snapshots.list_snapshots(conn, name, db.data_dir(db.links(conn).get(name)))

    @v1.post("/databases/{name}/snapshots", status_code=202)
    def take_snapshot(name: str, body: SnapshotIn | None = None) -> JobOut:
        """Copy the database (as a template) and its filestore (job). A running instance's connections are
        ended only when `force` says the user agreed."""
        body = body or SnapshotIn()
        busy = running_link(name)
        if busy and not body.force:
            raise ProblemError(
                409,
                "DB_IN_USE",
                f"{busy.name} is running on {name}",
                "A snapshot ends its database connections; Odoo reconnects on the next request.",
                fix={"action": "force", "label": "End connections and snapshot"},
            )
        with closing(state.connect()) as conn:
            folder = db.data_dir(db.links(conn).get(name))

        def work(ctx: JobContext) -> dict[str, Any]:
            try:
                return snapshots.take(db.server(), name, folder, ctx.progress, body.label).model_dump()
            except db.DbError as exc:
                raise job_error(exc) from exc

        return JobOut.model_validate(jobs.submit("db.snapshot", work).to_dict())

    @v1.post("/databases/{name}/snapshots/{snapshot_id}/rollback", status_code=202)
    def rollback_snapshot(name: str, snapshot_id: int, confirm: str = "", snapshot: bool = True) -> JobOut:
        """Put the database and filestore back as they were (job). `confirm` must repeat the name. With
        `snapshot`, the current state is kept as a "Before rollback" snapshot first. A running instance is
        stopped first and started again after."""
        if confirm != name:
            raise ProblemError(422, "CONFIRM_MISMATCH", "Type the database name to confirm", f"Expected {name}")
        with closing(state.connect()) as conn:
            link = db.links(conn).get(name)
            if snapshot_id not in {s.id for s in snapshots.list_snapshots(conn, name, db.data_dir(link))}:
                raise ProblemError(404, "SNAPSHOT_NOT_FOUND", f"No snapshot {snapshot_id} of {name}")
            toml = projects.toml_of(conn, link.project_id) if link else None

        def work(ctx: JobContext) -> dict[str, Any]:
            restart = bool(link and toml and run.info(link.project_id).state in ("starting", "running"))
            before: int | None = None
            try:
                if restart and link:
                    ctx.progress(0.05, f"Stopping {link.name}")
                    run.stop(link.project_id, wait=True)
                try:
                    if snapshot:
                        before = snapshots.take(
                            db.server(),
                            name,
                            db.data_dir(link),
                            lambda f, m: ctx.progress(0.05 + f * 0.25, m),
                            "Before rollback",
                            "automatic",
                        ).id
                    snapshots.rollback(
                        db.server(),
                        name,
                        snapshot_id,
                        db.data_dir(link),
                        lambda f, m: ctx.progress(0.3 + f * 0.6 if snapshot else f * 0.9, m),
                    )
                finally:
                    # A failed roll back leaves the database as it was, so the instance comes back either way.
                    if restart and link and toml:
                        ctx.progress(0.95, f"Starting {link.name}")
                        run.start(link.project_id, toml, lambda f, m: None)
            except (db.DbError, RunnerError, envs.EnvError) as exc:
                raise job_error(exc) from exc
            return {"name": name, "snapshot_id": snapshot_id, "restarted": restart, "before_snapshot_id": before}

        return JobOut.model_validate(jobs.submit("db.rollback", work).to_dict())

    @v1.delete("/databases/{name}/snapshots/{snapshot_id}")
    def delete_snapshot(name: str, snapshot_id: int) -> dict[str, int]:
        with closing(state.connect()) as conn:
            link = db.links(conn).get(name)
            try:
                snapshots.delete(db.server(conn), name, snapshot_id, db.data_dir(link))
            except db.DbError as exc:
                raise db_problem(exc) from exc
        return {"deleted": snapshot_id}

    @v1.post("/databases/{name}/backup", status_code=202)
    def backup_database(name: str) -> JobOut:
        """Write an Odoo-compatible zip (dump.sql, filestore/, manifest.json) to the project's backups folder,
        or OdooDeck's own when no project uses the database (job). The result has the zip's path."""
        with closing(state.connect()) as conn:
            link = db.links(conn).get(name)
            toml = projects.toml_of(conn, link.project_id) if link else None
        out_dir = (toml.parent if toml else paths.app_home()) / "backups"

        def work(ctx: JobContext) -> dict[str, Any]:
            try:
                return backups.backup(db.server(), name, db.filestore(name, link), out_dir, ctx.progress).model_dump()
            except db.DbError as exc:
                raise job_error(exc) from exc

        return JobOut.model_validate(jobs.submit("db.backup", work).to_dict())

    @v1.post("/databases/restore", status_code=202)
    def restore_database(body: RestoreIn) -> JobOut:
        """Restore a backup, neutralize it, snapshot it and link the project (job). Restoring over a database
        that exists needs `confirm` to repeat its name; the old one is put back if the restore fails."""
        file = Path(body.file)
        name = body.name or backups.default_name(file)
        project = (body.project_id, project_file(body.project_id)) if body.project_id is not None else None
        try:
            if not file.is_file():
                raise db.DbError("BACKUP_NOT_FOUND", f"No file {file}")
            db.check_name(name)
            if body.neutralize and project is None:
                raise db.DbError("NEUTRALIZE_NEEDS_PROJECT", "Neutralize runs the project's Odoo", "Pick a project.")
            with db.connect(db.server()) as pg:
                replace = db.exists(pg, name)
        except db.DbError as exc:
            raise db_problem(exc) from exc
        if replace:
            if body.confirm != name:
                raise ProblemError(
                    409,
                    "DB_EXISTS",
                    f"A database named {name} already exists",
                    "Type its name to replace it. The current database and its filestore are dropped.",
                    fix={"action": "confirm", "label": f"Replace {name}"},
                )
            if busy := running_link(name):
                raise ProblemError(409, "DB_IN_USE", f"{busy.name} is running on {name}", "Stop it first.")

        def work(ctx: JobContext) -> dict[str, Any]:
            try:
                out = backups.restore_flow(
                    db.server(), file, name, ctx.progress, project, body.neutralize, body.snapshot, body.link, replace
                )
            except (db.DbError, RunnerError, envs.EnvError) as exc:
                raise job_error(exc) from exc
            return out.model_dump()

        return JobOut.model_validate(jobs.submit("db.restore", work).to_dict())

    @v1.post("/projects/{project_id}/env/sync", status_code=202)
    def env_sync(project_id: int, body: SyncIn | None = None) -> JobOut:
        """Create or sync the project's venv (job). Recreating a venv happens only when asked."""
        with closing(state.connect()) as conn:
            path = projects.toml_of(conn, project_id)
        if path is None:
            raise ProblemError(404, "PROJECT_NOT_FOUND", f"No project {project_id}")
        try:
            envs.plan(path)
        except envs.EnvError as exc:
            raise ProblemError(422, exc.code, exc.title, exc.detail) from exc
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc
        recreate = body.recreate if body else False
        job = jobs.submit("env.sync", lambda ctx: _env_sync(path, recreate, ctx))
        return JobOut.model_validate(job.to_dict())

    @v1.post("/workspace/apply")
    def workspace_apply(body: ApplyIn) -> ApplyResult:
        plan = workspace.scan(_folder(body.path))
        with closing(state.connect()) as conn:
            try:
                return workspace.apply(plan, conn, body.project_ids, body.overwrite)
            except workspace.UnknownProjects as exc:
                raise ProblemError(422, "UNKNOWN_PROJECTS", "Some projects are not in the plan", str(exc)) from exc

    def repo_action(project_id: int, action: Callable[[Path], Any]) -> Any:
        path = project_file(project_id)
        try:
            return action(path)
        except (git.GitError, versions.VersionError) as exc:
            raise git_problem(exc) from exc
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc

    @v1.get("/projects/{project_id}/git")
    def project_git(project_id: int) -> repos.ProjectGitOut:
        """Branch, ahead/behind (as of the last fetch) and local changes of each addon repository."""
        out: repos.ProjectGitOut = repo_action(project_id, repos.project_status)
        return out

    @v1.post("/projects/{project_id}/git/{repo}/fetch")
    def git_fetch(project_id: int, repo: str) -> git.RepoStatus:
        out: git.RepoStatus = repo_action(project_id, lambda p: repos.fetch(p, repo))
        return out

    @v1.post("/projects/{project_id}/git/{repo}/pull")
    def git_pull(project_id: int, repo: str) -> git.RepoStatus:
        """Fast-forward only; local commits or changes in the way stop it."""
        out: git.RepoStatus = repo_action(project_id, lambda p: repos.pull(p, repo))
        return out

    @v1.post("/projects/{project_id}/git/{repo}/switch")
    def git_switch(project_id: int, repo: str, body: SwitchIn) -> git.RepoStatus:
        out: git.RepoStatus = repo_action(project_id, lambda p: repos.switch(p, repo, body.branch))
        return out

    def upgrade_plan_for(project_id: int) -> upgrade.UpgradePlan:
        path = project_file(project_id)
        try:
            with closing(state.connect()) as conn:
                name = project_toml.read(path).database.name
                installed = upgrade.installed_modules(db.server(conn), name) if name else None
                return upgrade.plan(conn, project_id, path, installed)
        except upgrade.UpgradeError as exc:
            raise ProblemError(409, exc.code, exc.title, exc.detail) from exc
        except git.GitError as exc:
            raise git_problem(exc) from exc
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc

    @v1.get("/projects/{project_id}/upgrade/plan")
    def get_upgrade_plan(project_id: int) -> upgrade.UpgradePlan:
        """Changed modules since the last successful upgrade of the project's database, and the action for each."""
        return upgrade_plan_for(project_id)

    upgrading: set[int] = set()
    upgrading_lock = threading.Lock()

    def odoo_hooks(project_id: int, path: Path, database: str) -> upgrade_run.Hooks:
        """The run's links to the instance, the snapshots and the generated odoo.conf."""

        def is_running() -> bool:
            return run.info(project_id).state in ("starting", "running")

        def stop() -> bool:
            was = is_running()
            run.stop(project_id, wait=True)
            return was

        def snapshot(progress: Callable[[float, str], None]) -> int:
            user = str(project_toml.read(path).options.get("db_user") or "") or None  # the login Odoo uses
            with closing(state.connect()) as conn:
                link = db.links(conn).get(database)
                srv = db.server(conn, user)
            snap = snapshots.take(srv, database, db.data_dir(link), progress, "Before upgrade", "automatic")
            return snap.id

        def command(progress: Callable[[float, str], None]) -> tuple[list[str], Path]:
            cmd = prepare(project_id, path, progress, check_free=False)
            return cmd.args, cmd.cwd

        return upgrade_run.Hooks(
            command=command,
            snapshot=snapshot,
            stop=stop,
            start=lambda progress: run.start(project_id, path, progress),
            is_running=is_running,
        )

    def claim(project_id: int) -> None:
        with upgrading_lock:
            if project_id in upgrading:
                raise ProblemError(
                    409, "UPGRADE_BUSY", "An upgrade or module install of this project is already running"
                )
            upgrading.add(project_id)

    def release(project_id: int) -> None:
        with upgrading_lock:
            upgrading.discard(project_id)

    @v1.post("/projects/{project_id}/upgrade", status_code=202)
    def run_upgrade(project_id: int, body: upgrade_run.UpgradeIn) -> JobOut:
        """Snapshot, stop, `-u <modules> --stop-after-init`, start, then record the new baseline (job).
        A restart-only plan restarts a running instance once."""
        path = project_file(project_id)
        current = upgrade_plan_for(project_id)
        claim(project_id)

        hooks = odoo_hooks(project_id, path, current.database)

        def work(ctx: JobContext) -> dict[str, Any]:
            try:
                with closing(state.connect()) as conn:
                    out = upgrade_run.execute(conn, project_id, path, current, body, hooks, ctx.progress)
                return out.model_dump()
            except upgrade_run.UpgradeFailed as exc:
                raise JobError(exc.title, exc.code, exc.data) from exc
            except (db.DbError, RunnerError, envs.EnvError) as exc:
                raise job_error(exc) from exc
            finally:
                release(project_id)

        try:
            job = jobs.submit("project.upgrade", work)
        except Exception:
            release(project_id)
            raise
        return JobOut.model_validate(job.to_dict())

    @v1.get("/jobs/{job_id}/upgrade")
    def upgrade_result(job_id: str) -> upgrade_run.UpgradeOut:
        """What a finished upgrade job did."""
        return upgrade_run.UpgradeOut.model_validate(finished(job_id, "project.upgrade"))

    def modules_problem(exc: project_modules.ModulesError) -> ProblemError:
        return ProblemError(exc.status, exc.code, exc.title, exc.detail)

    @v1.get("/projects/{project_id}/modules")
    def list_modules(project_id: int) -> project_modules.ModulesOut:
        """Every module on the addons path, with its state in the project's database when it can be asked."""
        path = project_file(project_id)
        try:
            project = project_toml.read(path)
            name = project.database.name
            with closing(state.connect()) as conn:
                srv = db.server(conn, str(project.options.get("db_user") or "") or None)
            states = project_modules.db_states(srv, name) if name else None
            return project_modules.listing(path, states)
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc

    @v1.post("/projects/{project_id}/modules/{action}", status_code=202)
    def run_modules(project_id: int, action: project_modules.ModuleAction, body: project_modules.ModulesIn) -> JobOut:
        """Snapshot, stop, `-i` or `-u` the modules with `--stop-after-init`, then start again if it was running
        (job). Leaves the smart upgrade baseline as it is."""
        path = project_file(project_id)
        try:
            database, _ = project_modules.check(path, body)
        except project_modules.ModulesError as exc:
            raise modules_problem(exc) from exc
        except (OSError, ValueError) as exc:
            raise ProblemError(422, "PROJECT_TOML_INVALID", "project.toml could not be read", str(exc)) from exc
        claim(project_id)
        hooks = odoo_hooks(project_id, path, database)

        def work(ctx: JobContext) -> dict[str, Any]:
            try:
                return project_modules.execute(path, action, body, hooks, ctx.progress).model_dump()
            except upgrade_run.UpgradeFailed as exc:
                raise JobError(exc.title, exc.code, exc.data) from exc
            except project_modules.ModulesError as exc:
                raise JobError(exc.title, exc.code) from exc
            except (db.DbError, RunnerError, envs.EnvError) as exc:
                raise job_error(exc) from exc
            finally:
                release(project_id)

        try:
            job = jobs.submit("project.modules", work)
        except Exception:
            release(project_id)
            raise
        return JobOut.model_validate(job.to_dict())

    @v1.get("/jobs/{job_id}/modules")
    def modules_result(job_id: str) -> project_modules.ModulesRunOut:
        """What a finished module install or upgrade job did."""
        return project_modules.ModulesRunOut.model_validate(finished(job_id, "project.modules"))

    @v1.get("/versions")
    def list_versions() -> list[versions.VersionOut]:
        """Registered Odoo sources with the commits-behind count from the last check."""
        with closing(state.connect()) as conn:
            return versions.list_versions(conn)

    @v1.get("/versions/remote")
    def remote_versions() -> versions.RemoteOut:
        """Series on GitHub (16.0 and later) and whether Enterprise is reachable with the current access."""
        with closing(state.connect()) as conn:
            try:
                return versions.remote(conn)
            except git.GitError as exc:
                raise git_problem(exc) from exc

    def version_job(kind: str, work: Callable[[JobContext], Any]) -> JobOut:
        def run_it(ctx: JobContext) -> Any:
            try:
                return work(ctx)
            except (git.GitError, versions.VersionError) as exc:
                raise git_job_error(exc) from exc

        return JobOut.model_validate(jobs.submit(kind, run_it).to_dict())

    @v1.post("/versions", status_code=202)
    def download_version(body: DownloadIn) -> JobOut:
        """Shallow-clone a series into <root>/odoo/<v> (and <root>/enterprise/<v>) and register it (job)."""
        with closing(state.connect()) as conn:
            root = body.root or versions.default_root(conn)
        if not root or not Path(root).is_absolute():
            raise ProblemError(422, "NO_ROOT", "Choose a folder for Odoo sources", detail=root)
        if (versions.major(body.version) or 0) < versions.MIN_MAJOR:
            raise git_problem(versions.VersionError("VERSION_UNSUPPORTED", f"{body.version} is not supported"))

        def work(ctx: JobContext) -> dict[str, Any]:
            with closing(state.connect()) as conn:
                return versions.download(conn, body.version, body.edition, Path(root), ctx.progress).model_dump()

        return version_job("versions.download", work)

    @v1.post("/versions/check", status_code=202)
    def check_versions() -> JobOut:
        """Fetch each version's branch and count the commits it is behind (job)."""

        def work(ctx: JobContext) -> list[dict[str, Any]]:
            with closing(state.connect()) as conn:
                return [v.model_dump() for v in versions.check(conn, ctx.progress)]

        return version_job("versions.check", work)

    @v1.post("/versions/{version_id}/update", status_code=202)
    def update_version(version_id: int) -> JobOut:
        """Fast-forward a version's trees (job). Local changes block it and are listed."""
        with closing(state.connect()) as conn:
            if conn.execute("SELECT 1 FROM versions WHERE id = ?", (version_id,)).fetchone() is None:
                raise ProblemError(404, "VERSION_NOT_FOUND", f"No version {version_id}")

        def work(ctx: JobContext) -> dict[str, Any]:
            with closing(state.connect()) as conn:
                return versions.update(conn, version_id, ctx.progress).model_dump()

        return version_job("versions.update", work)

    @v1.post("/versions/enterprise/connect", status_code=202)
    def connect_enterprise() -> JobOut:
        """One git call that lets Git Credential Manager show its GitHub sign-in (job)."""

        def work(_ctx: JobContext) -> dict[str, bool]:
            with closing(state.connect()) as conn:
                versions.connect_enterprise(conn)
            return {"connected": True}

        return version_job("versions.connect", work)

    @v1.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        if not jobs.cancel(job_id):
            raise ProblemError(409, "JOB_NOT_CANCELLABLE", "The job is finished or does not exist")
        return {"cancelled": True}

    app.include_router(v1)

    @app.websocket("/api/v1/events")
    async def events(ws: WebSocket) -> None:
        # Browsers cannot set headers on a WebSocket, so the token comes as a query parameter.
        origin = ws.headers.get("origin")
        if (
            ws.headers.get("host") not in hosts
            or not secrets.compare_digest(ws.query_params.get("token", ""), token)
            or (origin is not None and origin not in origins)
        ):
            await ws.close(code=4401)
            return
        await ws.accept()
        queue = bus.subscribe()
        try:
            while True:
                await ws.send_json(await queue.get())
        except WebSocketDisconnect:
            pass
        finally:
            bus.unsubscribe(queue)

    return app
