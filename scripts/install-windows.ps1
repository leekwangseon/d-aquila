param(
  [int]$Port = 8000,
  [switch]$OpenFirewall,
  [switch]$CreateDesktopShortcut
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$VenvPath = Join-Path $RepoRoot ".venv"
$PythonExe = Join-Path $VenvPath "Scripts\python.exe"
$Requirements = Join-Path $RepoRoot "requirements-windows.txt"
$StartScript = Join-Path $RepoRoot "scripts\start-windows.ps1"

function Write-Step($Message) {
  Write-Host "[D-aquila Windows] $Message" -ForegroundColor Cyan
}

# The words that start a program, for example "py", "-3.13". What Windows calls "python" may only open the Microsoft Store, and an older Python would fail later.
# So would a newer one: requirements-windows.txt names a pydantic that comes ready made only for Python up to 3.13. Whoever raises that raises this.
function Test-Python($Words) {
  $ErrorActionPreference = "Continue"
  $global:LASTEXITCODE = 1
  try {
    $more = @($Words | Select-Object -Skip 1)
    & $Words[0] @more -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)" 2>$null | Out-Null
  } catch {
    return $false
  }
  return $LASTEXITCODE -eq 0
}

# PowerShell goes on when a program fails.
function Stop-WhenFailed($Message) {
  if ($LASTEXITCODE -ne 0) {
    Write-Host "[D-aquila Windows] $Message" -ForegroundColor Red
    exit 1
  }
}

Write-Step "Preparing D-aquila Windows Edition."

$Python = $null
foreach ($words in @(@("py", "-3.13"), @("py", "-3.12"), @("py", "-3.11"), @("python"), @("python3"))) {
  if (Test-Python $words) {
    $Python = $words
    break
  }
}
if (-not $Python) {
  Write-Host "Python 3.11, 3.12 or 3.13 is required, not a newer one. Install Python 3.13 from https://www.python.org/downloads/windows/ and run this script again." -ForegroundColor Red
  exit 1
}

if (-not (Test-Path $PythonExe) -or -not (Test-Python @("$PythonExe"))) {
  Write-Step "Creating Python virtual environment."
  $more = @($Python | Select-Object -Skip 1)
  & $Python[0] @more -m venv --clear $VenvPath
  Stop-WhenFailed "The virtual environment could not be made in $VenvPath. The reason stands above."
}

Write-Step "Installing Windows runtime packages."
& $PythonExe -m pip install --upgrade pip
& $PythonExe -m pip install -r $Requirements
Stop-WhenFailed "The packages could not be installed. The reason stands above. This step needs the internet (pypi.org). Behind a proxy, set `$env:HTTPS_PROXY first. Then run this script again."

if ($OpenFirewall) {
  Write-Step "Opening Windows Firewall port $Port/tcp."
  New-NetFirewallRule -DisplayName "D-aquila Windows Edition $Port" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -ErrorAction SilentlyContinue | Out-Null
  Write-Host "[D-aquila Windows] WARNING: there is no sign-in. Everybody who reaches this port sees the state and the event log of this computer." -ForegroundColor Yellow
  Write-Host "[D-aquila Windows] D-aquila still listens only on this computer. To let others in: start-windows.ps1 -HostAddress 0.0.0.0" -ForegroundColor Yellow
}

if ($CreateDesktopShortcut) {
  Write-Step "Creating desktop shortcut."
  $Desktop = [Environment]::GetFolderPath("Desktop")
  $ShortcutPath = Join-Path $Desktop "D-aquila Windows Edition.lnk"
  $Shell = New-Object -ComObject WScript.Shell
  $Shortcut = $Shell.CreateShortcut($ShortcutPath)
  $Shortcut.TargetPath = "powershell.exe"
  $Shortcut.Arguments = "-ExecutionPolicy Bypass -NoExit -File `"$StartScript`" -Port $Port"
  $Shortcut.WorkingDirectory = $RepoRoot
  $Shortcut.IconLocation = "powershell.exe,0"
  $Shortcut.Save()
}

Write-Host ""
Write-Host "D-aquila Windows Edition is ready." -ForegroundColor Green
Write-Host "Start command:" -ForegroundColor White
Write-Host "  powershell -ExecutionPolicy Bypass -File `"$StartScript`" -Port $Port" -ForegroundColor Yellow
Write-Host ""
Write-Host "Then open:" -ForegroundColor White
Write-Host "  http://localhost:$Port" -ForegroundColor Yellow
