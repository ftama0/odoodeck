# OdooDeck

A desktop app for running Odoo on Windows: Odoo versions, projects, instances, databases and smart upgrades in
one window, for Odoo 16.0 and later.

> **Not affiliated with Odoo S.A.** OdooDeck is an independent, source-available project. It is not affiliated with or
> endorsed by Odoo S.A. "Odoo" is a trademark of Odoo S.A.

**Status:** beta. Import an existing workspace or start a new project, run instances, manage databases and snapshots,
download and update Odoo versions, work with addon repositories, and upgrade only the modules that changed.

## Install

Download `OdooDeck_<version>_x64-setup.exe` (or the `.msi`) from the
[latest release](https://github.com/ftama0/odoodeck/releases/latest). It installs for your user only and needs no
administrator rights. At the end it offers to put the `odoodeck` command on your PATH; for a silent install,
`/S /ADDTOPATH` does the same.

The installers are not code-signed yet, so Windows SmartScreen may show "Windows protected your PC" the first
time: choose **More info**, then **Run anyway**. Updates are still verified: the in-app updater only installs
releases signed with OdooDeck's update key.

Bring your own:

| Tool | Why |
| --- | --- |
| PostgreSQL | Odoo's database server. Not bundled. |
| git | Downloading and updating Odoo versions, addon repositories, smart upgrade. |
| wkhtmltopdf | PDF reports in Odoo. |

Python comes through the bundled [uv](https://docs.astral.sh/uv/); you do not need to install it. The Health screen
(or `odoodeck health --fix`) checks all of this and offers fixes.

OdooDeck keeps its own data (`state.db`, logs, the Python it manages) in `%LOCALAPPDATA%\OdooDeck`. Uninstalling
keeps that folder unless you tick **Delete the application data**. Your projects, Odoo sources and databases are
never touched by an uninstall.

Updates: OdooDeck checks the latest release in the background and shows **Update to x.y.z** in the status bar.
Nothing installs until you confirm, and never while an upgrade or a restore is running.

## Use

The tray menu starts, stops and opens each project; a job that ends while the window is hidden shows a notification.

Press **Ctrl K** for the command palette. Other shortcuts:

| Keys | Does |
| --- | --- |
| Ctrl Shift U | Smart upgrade of the current project |
| Ctrl Shift R | Restart the current project's Odoo |
| Ctrl Shift S | Snapshot the current project's database |
| Ctrl J | Show or hide the log dock |
| Ctrl 1–9 | Open the nth project in the sidebar |

### Smart upgrade

OdooDeck remembers the commit of each addon repository at the last successful upgrade of each database. It
compares that with your working tree, committed or not. Each changed module gets one of these actions:

| Action | When a changed file is |
| --- | --- |
| Upgrade (`-u`) | `__manifest__.py`, a data file the manifest lists, `security/`, `i18n/`, a new or removed Python file, or a model class whose fields, `_name`, `_inherit` or constraints changed |
| Restart | Python changed only inside method bodies |
| Refresh | only `static/` files: hard-refresh the browser |
| Nothing | `tests/`, docs, `README*`, or a module the database does not have installed |

The run takes a snapshot first (on by default), stops Odoo, runs `-u <modules> --stop-after-init`, then starts
Odoo again. If it fails, Odoo stays stopped, the log stays in view, and you can roll back to the snapshot.

### CLI

Everything the window does, the `odoodeck` command does too. Commands that control instances talk to the running
app.

```powershell
odoodeck scan D:\Applications\odoo            # show the import plan; --apply to import
odoodeck project new shop -v 18.0              # new folder + project.toml (--shared-venv, --db)
odoodeck start my_project                      # also: stop, restart, logs -f, open
odoodeck upgrade my_project --plan             # what changed and what it needs
odoodeck upgrade my_project                    # snapshot, -u the changed modules, start again
odoodeck modules list my_project               # module states in the project's database (--all, --installed)
odoodeck modules install my_project my_module  # snapshot, -i, start again (also: upgrade)
odoodeck config set my_project --dev xml       # project.toml settings; also: config show
odoodeck db snapshot my_db -m "before import"  # also: list, create, drop, backup, restore, rollback
odoodeck db restore my_db.zip -n my_db --replace -p my_project  # over an existing db; asks for its name
odoodeck versions download 18.0 --enterprise   # also: list, remote, check, update
odoodeck git status my_project                 # also: fetch, pull, switch
odoodeck settings set --http-pool 8069-8199    # also: settings show, settings test-pg
odoodeck health --fix
odoodeck diagnostics                           # zip for a bug report, passwords and tokens redacted
```

Run `odoodeck --help` or `odoodeck <command> --help` for the rest.

### Reporting a problem

**Copy diagnostics** (in Settings and on every error) saves a zip with the OdooDeck and Windows versions, health
checks, settings, Odoo versions, projects, recent jobs and the last 500 lines of each log. Passwords and tokens
are replaced with `***`. Paths and project names stay in, so look through the zip before you attach it to an issue.

## Layout

| Folder | What it is |
| --- | --- |
| `core/` | Python 3.12 core: local API (`odoodeck serve`) and the `odoodeck` CLI |
| `app/` | Tauri 2 + Vue 3 window; starts the core and talks to it over `127.0.0.1` with a session token |
| `scripts/` | Build helpers |

## Develop

Needs Python via [uv](https://docs.astral.sh/uv/), Node 24, Rust (stable) and the WebView2 runtime.

```powershell
cd core; uv sync; uv run pytest
```

```powershell
cd app; npm install; npm run tauri dev
```

In development the window runs the core from source with `uv run`. Release builds bundle it:

```powershell
.\scripts\build-core.ps1
```

```powershell
cd app; npm run tauri build -- --config src-tauri/tauri.release.conf.json
```

After changing the core API, regenerate the TypeScript types with `npm run gen:api` in `app/`.

## Release

Pushing a tag `v<version>` that matches `version` in `app/src-tauri/tauri.conf.json` runs
`.github/workflows/release.yml`. It builds the installers, signs them with Azure Trusted Signing when those
secrets are set, signs the updater manifest, and attaches everything to a **draft** release. Publish the draft to
ship it; the updater only sees published releases, and never pre-releases.

## Licence

Apache License 2.0 with the [Commons Clause](https://commonsclause.com/) condition. See [LICENSE](LICENSE).

You may use, change and share OdooDeck for free, including at work and on paid client projects. You may not
sell it: no selling copies, and no paid product or service (hosting, support, consulting) whose value comes
entirely or mostly from OdooDeck itself. Because of that condition OdooDeck is source-available, not open source
in the OSI sense.

Releases up to v0.1.2 were published under plain Apache-2.0 and stay under it.
