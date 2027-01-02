param(
  [string]$Name = "D-aquila-Windows-Setup",
  [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Launcher = Join-Path $RepoRoot "windows_launcher.py"
$OutputDir = Join-Path $RepoRoot "dist\release"

if (-not (Test-Path $VenvPython)) {
  Write-Host "[D-aquila Windows] venv not found. Running install-windows.ps1 first." -ForegroundColor Yellow
  & (Join-Path $PSScriptRoot "install-windows.ps1") -Port $Port
}

Write-Host "[D-aquila Windows] Installing PyInstaller." -ForegroundColor Cyan
& $VenvPython -m pip install pyinstaller

$addData = @(
  "VERSION;.",
  "index.html;.",
  "answers.js;.",
  "app.js;.",
  "bays.js;.",
  "charts.js;.",
  "cluster3d.js;.",
  "clusters.js;.",
  "core3d.js;.",
  "dashboards.js;.",
  "directives.js;.",
  "english.js;.",
  "jobs.js;.",
  "keep.js;.",
  "kubernetes.js;.",
  "lang.js;.",
  "limits.js;.",
  "logs.js;.",
  "report.js;.",
  "report_kinds.js;.",
  "papers.js;.",
  "inspection.js;.",
  "handover.js;.",
  "report_more.js;.",
  "files.js;.",
  "find.js;.",
  "styles.css;.",
  "hardware3d.js;.",
  "hears.js;.",
  "ways.js;.",
  "incident.js;.",
  "clash.js;.",
  "names.js;.",
  "parts.js;.",
  "gear.js;.",
  "links.js;.",
  "pauses.js;.",
  "plans.js;.",
  "racks.js;.",
  "server.js;.",
  "news.js;.",
  "ranges.js;.",
  "readers.js;.",
  "screens.js;.",
  "services.js;.",
  "settings.js;.",
  "scene-kit.js;.",
  "space3d.js;.",
  "tab.js;.",
  "together.js;.",
  "troubles.js;.",
  "troubles_page.js;.",
  "wall.js;.",
  "assets;assets",
  "vendor;vendor",
  "backend;backend",
  "requirements-windows.txt;."
)

$pyInstallerArgs = @(
  "-m", "PyInstaller",
  "--noconfirm",
  "--clean",
  "--onefile",
  "--windowed",
  "--name", $Name,
  "--distpath", $OutputDir,
  "--hidden-import", "backend.d_aquila",
  "--hidden-import", "psutil",
  "--hidden-import", "fastapi",
  "--hidden-import", "pydantic",
  "--hidden-import", "uvicorn",
  "--collect-all", "psutil"
)

foreach ($item in $addData) {
  $pyInstallerArgs += "--add-data"
  $pyInstallerArgs += $item
}

$pyInstallerArgs += $Launcher

Write-Host "[D-aquila Windows] Building single-file installer: dist\release\$Name.exe" -ForegroundColor Cyan
& $VenvPython @pyInstallerArgs

Write-Host ""
Write-Host "Single-file installer build completed:" -ForegroundColor Green
Write-Host "  dist\release\$Name.exe" -ForegroundColor Yellow
Write-Host ""
Write-Host "Upload this EXE to GitHub Releases. End users only need to download and double-click it." -ForegroundColor Cyan
