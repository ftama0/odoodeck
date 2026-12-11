# Contributing to OdooDeck

Thanks for helping. Bug reports, ideas and pull requests are all welcome.

## Before you start

- **Bugs and ideas:** open an [issue](https://github.com/ftama0/odoodeck/issues/new/choose). For a bug, attach the zip from
  **Copy diagnostics** (in Settings and on every error, or `odoodeck diagnostics`). Passwords and tokens are replaced
  with `***`, but paths and project names stay in, so look through it first.
- **Larger changes:** open an issue first and say what you plan, so nobody builds something that will not be merged.
- **Security problems:** do not open a public issue. Use
  [a private security advisory](https://github.com/ftama0/odoodeck/security/advisories/new) instead.

## Licence of your contribution

OdooDeck is under the Apache License 2.0 with the Commons Clause: anyone may use, change and share it, but not sell
it. By opening a pull request you agree that your contribution is licensed under the same terms (Apache 2.0,
section 5).

## Set up

You need Windows, [uv](https://docs.astral.sh/uv/), Node 24, Rust (stable) and the WebView2 runtime.

| Part | Folder | What it is |
| --- | --- | --- |
| Core | `core/` | Python 3.12: FastAPI API, Typer CLI, jobs, PostgreSQL, Odoo versions and projects |
| App | `app/` | Tauri 2 + Vue 3 + TypeScript window; starts the core and talks to its API |
| Website | `site/` | The static site at odoodeck.ftama.my.id |
| Logo | `brand/` | Logo and icon sources |

```powershell
cd core; uv sync
```

```powershell
cd app; npm ci; npm run tauri dev
```

To try the app without touching your own OdooDeck data, point it at an empty folder:

```powershell
$env:ODOODECK_HOME = "C:\temp\odoodeck-dev"; npm run tauri dev
```

## Checks

CI runs these on every pull request. Run them before you push.

```powershell
cd core; uv run ruff check .; uv run ruff format --check .; uv run mypy; uv run pytest -q
```

```powershell
cd app; npm run typecheck; npx vite build
```

```powershell
cd app\src-tauri; cargo clippy --all-targets -- -D warnings
```

Tests that need PostgreSQL are skipped unless `ODOODECK_TEST_PG` is set to `host:port:user:password`. They only
create and drop databases named `odoodeck_scratch_*`, but use a PostgreSQL server you do not mind testing against.

```powershell
$env:ODOODECK_TEST_PG = "localhost:5432:postgres:yourpassword"; uv run pytest -q
```

## Rules the code follows

- **Every API route has a CLI command.** `core/tests/test_cli_parity.py` fails if a route is missing from its `PARITY`
  map (or `PLUMBING` list).
- **After changing the API,** regenerate the app's types with `npm run gen:api` in `app/` and commit the result.
- **Errors are problems with a fix:** raise `ProblemError` with a code, a plain sentence and, where possible, a `fix`
  the user can click. Never show a traceback to the user.
- **No secrets in logs, diagnostics or the repo.** Passwords go to Windows Credential Manager.
- **UI copy** is short, plain English. Follow the patterns in the component you are changing.
- **Do not bump version numbers** in a pull request; that happens at release time.

## Commits and pull requests

Start each commit subject with one uppercase prefix in brackets, then a short description:

| Prefix | For |
| --- | --- |
| `[NEW]` | A new feature |
| `[FIX]` | A bug fix |
| `[ENHANCE]` | An improvement that keeps the same flow (speed, validation) |
| `[REFACTOR]` | Tidier code, same behaviour |
| `[UI/UX]` | Visual changes only |
| `[SECURITY]` | Access, auth, tokens |
| `[TEST]` | Tests |
| `[DOCS]` | Documentation |
| `[CONFIG]` | Build, CI, configuration |

For example: `[FIX] Restore keeps the filestore when the name has a dash`.

Keep a pull request to one change, describe what it does and how you tested it, and add or update tests for
behaviour changes. A maintainer reviews it and merges once CI is green.
