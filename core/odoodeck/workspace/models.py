"""Data shapes shared by the scanner, the API and the CLI (spec: Workspace layout and data, Scanner)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Edition = Literal["community", "enterprise"]
Port = int | Literal["auto"]


class TomlPaths(BaseModel):
    odoo: str
    enterprise: str | None = None
    addons: list[str] = Field(default_factory=list)
    venv: str | None = None
    data_dir: str | None = None


class TomlServer(BaseModel):
    http_port: Port = "auto"
    gevent_port: Port = "auto"
    workers: int = 0
    dev: list[str] = Field(default_factory=list)


class TomlDatabase(BaseModel):
    name: str | None = None
    filter: str | None = None


class ProjectToml(BaseModel):
    """`project.toml`, schema 1. Paths are relative to the file, or absolute. Secrets never go here."""

    model_config = ConfigDict(populate_by_name=True)

    schema_version: int = Field(default=1, alias="schema")
    name: str
    odoo_version: str
    edition: Edition = "community"
    paths: TomlPaths
    server: TomlServer = Field(default_factory=TomlServer)
    database: TomlDatabase = Field(default_factory=TomlDatabase)
    options: dict[str, str] = Field(default_factory=dict)


class PlanFix(BaseModel):
    action: str
    label: str


IssueCode = Literal[
    "port_conflict",
    "no_conf",
    "no_venv",
    "venv_python_too_old",
    "enterprise_missing",
    "unsupported_version",
    "multiple_sources",
]


class PlanIssue(BaseModel):
    code: IssueCode
    severity: Literal["warning", "error"]
    message: str
    subjects: list[str] = Field(default_factory=list, description="Ids of the projects or versions it concerns")
    fix: PlanFix | None = None


class VersionFound(BaseModel):
    id: str
    version: str
    supported: bool
    source_path: str
    git_head: str | None = None
    min_python: str | None = None


class EnterpriseFound(BaseModel):
    path: str
    version: str | None = None


class VenvFound(BaseModel):
    path: str
    python: str | None = None


class ConfFound(BaseModel):
    path: str
    http_port: int | None = None
    db_name: str | None = None
    addons_path: list[str] = Field(default_factory=list)
    data_dir: str | None = None


class ProjectFound(BaseModel):
    id: str = Field(description="<odoo version>/<folder name>; unique within a plan")
    name: str
    path: str
    git: bool
    modules: list[str]
    version_id: str | None
    edition: Edition
    conf_path: str | None
    conf_link: Literal["active", "shared", "none"] = Field(
        description="active: the conf's addons_path lists this project; shared: the version's conf, not wired to it"
    )
    conf_secrets: list[str] = Field(
        default_factory=list, description="Secret keys found in the conf; never copied to project.toml"
    )
    venv_path: str | None
    toml_path: str
    already_imported: bool
    status: Literal["ready", "needs_setup", "unsupported"]
    project: ProjectToml


class ImportPlan(BaseModel):
    root: str
    versions: list[VersionFound]
    enterprise: list[EnterpriseFound]
    venvs: list[VenvFound]
    confs: list[ConfFound]
    projects: list[ProjectFound]
    issues: list[PlanIssue]


class ApplyResult(BaseModel):
    written: list[str] = Field(description="project.toml files written")
    skipped: list[str] = Field(description="Project ids not written, with the reason")
    registered_versions: int
    registered_projects: int
    secrets_saved: list[str] = Field(
        default_factory=list, description="Credential Manager entries filled from the imported confs (names only)"
    )
