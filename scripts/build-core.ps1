# Builds the core as a PyInstaller onedir folder at core/dist/odoodeck-core.
# Onedir, not onefile: a killed onefile bootloader leaves the real core and its Odoo instances running
# (spec: Spike results).
# Native tools write progress to stderr, so failures are detected through $LASTEXITCODE, not
# $ErrorActionPreference = 'Stop' (Windows PowerShell 5.1 turns any stderr line into a terminating error).
$ErrorActionPreference = 'Continue'

function Invoke-Native([string]$what, [scriptblock]$cmd) {
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "$what failed with exit code $LASTEXITCODE" }
}

$core = Join-Path $PSScriptRoot '..\core'
Push-Location $core
try {
    Invoke-Native 'uv sync' { uv sync --frozen }
    Invoke-Native 'pyinstaller' {
        uv run pyinstaller --noconfirm --clean --log-level WARN --onedir --name odoodeck-core `
            --collect-submodules uvicorn --distpath dist --workpath build packaging\odoodeck_core.py
    }
    Invoke-Native 'the built core' { & .\dist\odoodeck-core\odoodeck-core.exe version }
} finally {
    Pop-Location
}
