# OdooDeck

A desktop app for running Odoo on Windows: Odoo versions, projects, instances and databases in one window,
for Odoo 16.0 and later.

> OdooDeck is an independent open-source project. It is not affiliated with or endorsed by Odoo S.A.

**Status:** milestone M0 (foundations). The window starts the core and shows health checks; importing a
workspace arrives in M1.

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

## Licence

Apache-2.0. See [LICENSE](LICENSE).
