param(
  # Only this computer. The Windows Edition has no sign-in, so whoever reaches it sees everything.
  [string]$HostAddress = "127.0.0.1",
  [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
  Write-Host "[D-aquila] Windows venv not found. Run scripts\install-windows.ps1 first." -ForegroundColor Yellow
  exit 1
}

$env:D_AQUILA_AUTH_MODE = if ($env:D_AQUILA_AUTH_MODE) { $env:D_AQUILA_AUTH_MODE } else { "disabled" }
$env:D_AQUILA_ENABLE_SUBMIT = "false"
$env:D_AQUILA_HOST_SLURM_FALLBACK = "false"
$env:D_AQUILA_PROMETHEUS_URL = if ($env:D_AQUILA_PROMETHEUS_URL) { $env:D_AQUILA_PROMETHEUS_URL } else { "http://127.0.0.1:9090" }
$env:D_AQUILA_DISK_PATH = if ($env:D_AQUILA_DISK_PATH) { $env:D_AQUILA_DISK_PATH } else { "$RepoRoot".Substring(0, 3) }

if ($HostAddress -notin "127.0.0.1", "::1", "localhost" -and $env:D_AQUILA_AUTH_MODE -eq "disabled") {
  Write-Host "[D-aquila] WARNING: there is no sign-in. Everybody who reaches port $Port of this computer sees its state and its event log. Let the firewall admit only the computers that need it." -ForegroundColor Yellow
}

Write-Host "[D-aquila] Starting Windows Edition on http://$HostAddress`:$Port" -ForegroundColor Cyan
Write-Host "[D-aquila] Open http://localhost:$Port in this server browser." -ForegroundColor Cyan
& $VenvPython -m uvicorn --app-dir "$RepoRoot" backend.d_aquila:app --host $HostAddress --port $Port
