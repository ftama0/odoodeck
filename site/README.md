# OdooDeck website

The static site at <https://odoodeck.ftama.my.id>: what OdooDeck is, its features, and downloads of the latest
Windows installers. Plain HTML, CSS and a little JavaScript; no build step and no backend.

| Path | What it is |
| --- | --- |
| `public/` | The site itself. Everything in it is served as is. |
| `public/main.js` | Asks the GitHub Releases API for the latest release and points the download buttons at its `.exe` and `.msi`. Without JavaScript, or if the API call fails, the buttons open the latest release page on GitHub. |
| `Caddyfile` | The Caddy site block used on the VPS (copied to `C:/odoodeck/Caddyfile`). |
| `deploy.ps1` | Copies `public/` to the VPS. |

New releases need no change here: the download buttons always follow the latest published GitHub release.

## Preview

```powershell
python -m http.server 8765 --directory site/public
```

Then open <http://localhost:8765>. Light and dark follow the system setting.

## Deploy

The site runs on the same Windows VPS as MICCA, served by its Caddy (`micca-caddy` service), which also gets the
HTTPS certificate. Files on the VPS:

| Path | What it is |
| --- | --- |
| `C:/odoodeck/www/` | The site files |
| `C:/odoodeck/logs/access.log` | Access log (rolled at 10 MB, 5 kept) |
| `C:/odoodeck/Caddyfile` | Copy of `site/Caddyfile` |
| `import C:/odoodeck/Caddyfile` | The one line added at the end of `C:/micca-stack/caddy/Caddyfile` |

To update the content, run from the repo root:

```powershell
.\site\deploy.ps1
```

Caddy serves the new files at once. After a change to `site/Caddyfile`, copy it to `C:/odoodeck/Caddyfile`, then on
the VPS validate and reload (a reload is graceful: the other sites keep running):

```powershell
C:\micca-stack\caddy\caddy.exe validate --config C:\micca-stack\caddy\Caddyfile --adapter caddyfile
```

```powershell
C:\micca-stack\caddy\caddy.exe reload --config C:\micca-stack\caddy\Caddyfile --adapter caddyfile
```

To remove the site: delete the `import C:/odoodeck/Caddyfile` line, validate and reload as above, then delete
`C:/odoodeck`.
