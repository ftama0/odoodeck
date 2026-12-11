# Copies the website in site/public to the VPS. Caddy serves the files straight away: no reload needed.
# Usage (from the repo root):  .\site\deploy.ps1
# The host alias comes from your ~/.ssh/config; override with -HostAlias.
param(
  [string]$HostAlias = "micca-vps",
  [string]$Target = "C:/odoodeck/www"
)
$ErrorActionPreference = "Stop"
$public = Join-Path $PSScriptRoot "public"
if (-not (Test-Path (Join-Path $public "index.html"))) { throw "site/public/index.html not found" }

$items = Get-ChildItem $public | ForEach-Object { $_.FullName }
& scp -r -q @items "${HostAlias}:$Target/"
if ($LASTEXITCODE -ne 0) { throw "scp failed with exit code $LASTEXITCODE" }
Write-Host "Copied $($items.Count) item(s) from $public to ${HostAlias}:$Target"
