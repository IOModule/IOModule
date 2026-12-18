<#
.SYNOPSIS
  IO Multi-Platform Agent — Unified PowerShell Installer for Windows 10 & Windows 11.

.EXAMPLE
  # Run directly from PowerShell:
  irm https://raw.githubusercontent.com/IOModule/IOModule/main/install.ps1 | iex

.EXAMPLE
  # Or run locally from a cloned IOModule folder:
  powershell -ExecutionPolicy Bypass -File .\install.ps1
#>

param(
    [string]$Repo = $env:IO_GITHUB_REPO,
    [string]$Branch = $(if ($env:IO_GITHUB_BRANCH) { $env:IO_GITHUB_BRANCH } else { "main" }),
    [string]$DeviceName = $env:IO_DEVICE_NAME
)

$ErrorActionPreference = "Stop"

$AppName     = "IO"
$DefaultRepo = "IOModule/IOModule"
$BaseDir     = Join-Path $env:USERPROFILE ".io-agent"
$InstallDir = Join-Path $BaseDir "IOModule"
$VenvDir    = Join-Path $BaseDir "venv"

function Write-Info($msg) { Write-Host "[IO Setup] $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "[   OK   ] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "[  WARN  ] $msg" -ForegroundColor Yellow }

# 1. Detect Windows 10 vs Windows 11
$osBuild = [System.Environment]::OSVersion.Version.Build
$winLabel = if ($osBuild -ge 22000) { "Windows 11 (Build $osBuild)" } else { "Windows 10 (Build $osBuild)" }

Write-Host ""
Write-Host "======================================================" -ForegroundColor Cyan
Write-Host "   IO Multi-Platform Agent Installer" -ForegroundColor White
Write-Host "   Detected OS: $winLabel ($env:PROCESSOR_ARCHITECTURE)" -ForegroundColor Gray
Write-Host "======================================================" -ForegroundColor Cyan
Write-Host ""

# 2. Ask for Device Name during setup
$defaultName = $env:COMPUTERNAME
if ([string]::IsNullOrWhiteSpace($DeviceName)) {
    try {
        $entered = Read-Host "Enter a Device Name for this PC [$defaultName]"
        if (-not [string]::IsNullOrWhiteSpace($entered)) {
            $DeviceName = $entered.Trim()
        }
    } catch { }
}
if ([string]::IsNullOrWhiteSpace($DeviceName)) {
    $DeviceName = $defaultName
}
Write-Ok "Device Name set to: $DeviceName"

# 3. Ensure Python 3 is installed
function Find-Python {
    foreach ($cmd in @("py", "python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) {
            try {
                if ($cmd -eq "py") {
                    $ver = & py -3 --version 2>&1
                    if ($LASTEXITCODE -eq 0 -and $ver -match "Python 3\.") { return @("py", "-3") }
                } else {
                    $ver = & $cmd --version 2>&1
                    if ($LASTEXITCODE -eq 0 -and $ver -match "Python 3\.") { return @($cmd) }
                }
            } catch { }
        }
    }
    return $null
}

$pyCmd = Find-Python
if (-not $pyCmd) {
    Write-Warn "Python 3 not found. Attempting automatic install via winget..."
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
        $pyCmd = Find-Python
    }
    if (-not $pyCmd) {
        throw "Python 3 is required. Please install Python 3 from https://www.python.org/downloads/ (check 'Add Python to PATH') and re-run."
    }
}
Write-Ok "Found Python: $($pyCmd -join ' ')"

# 4. Download or copy IOModule from GitHub
New-Item -ItemType Directory -Force -Path $BaseDir | Out-Null
$localScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { "" }

if ($localScriptDir -and (Test-Path (Join-Path $localScriptDir "io_launcher.py")) -and [string]::IsNullOrWhiteSpace($Repo)) {
    Write-Info "Installing from local IOModule folder: $localScriptDir"
    if ($localScriptDir -ne $InstallDir) {
        if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir }
        Copy-Item -Recurse -Force $localScriptDir $InstallDir
    }
} else {
    if ([string]::IsNullOrWhiteSpace($Repo)) {
        $Repo = $DefaultRepo
    }

    Write-Info "Downloading IO Agent from https://github.com/$Repo ..."
    if (Get-Command git -ErrorAction SilentlyContinue) {
        if (Test-Path (Join-Path $InstallDir ".git")) {
            & git -C $InstallDir fetch origin $Branch --depth 1
            & git -C $InstallDir reset --hard "origin/$Branch"
        } else {
            if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir }
            & git clone --depth 1 --branch $Branch "https://github.com/$Repo.git" $InstallDir
        }
    } else {
        $zipUrl  = "https://github.com/$Repo/archive/refs/heads/$Branch.zip"
        $tmpZip  = Join-Path $env:TEMP "IOModule.zip"
        $tmpDir  = Join-Path $env:TEMP "IOModule_extract"
        if (Test-Path $tmpDir) { Remove-Item -Recurse -Force $tmpDir }
        Invoke-WebRequest -Uri $zipUrl -OutFile $tmpZip -UseBasicParsing
        Expand-Archive -Path $tmpZip -DestinationPath $tmpDir -Force
        $extracted = Get-ChildItem -Path $tmpDir -Directory | Select-Object -First 1
        if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir }
        Move-Item -Path $extracted.FullName -Destination $InstallDir
        Remove-Item -Force $tmpZip -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $tmpDir -ErrorAction SilentlyContinue
    }
}
Write-Ok "IOModule files ready at $InstallDir"

# 5. Create virtual environment & install Python libraries
Write-Info "Setting up isolated Python virtual environment..."
if ($pyCmd.Count -gt 1) {
    & $pyCmd[0] $pyCmd[1] -m venv $VenvDir
} else {
    & $pyCmd[0] -m venv $VenvDir
}

$venvPy  = Join-Path $VenvDir "Scripts\python.exe"
$venvPyW = Join-Path $VenvDir "Scripts\pythonw.exe"
$venvPip = Join-Path $VenvDir "Scripts\pip.exe"

Write-Info "Installing IO Agent libraries (pystray, Pillow, psutil)..."
& $venvPy -m pip install --upgrade pip --quiet
& $venvPip install -r (Join-Path $InstallDir "requirements.txt") --quiet
Write-Ok "Libraries installed"

# 6. Save Device Name into ~/.io-agent/config.json
& $venvPy (Join-Path $InstallDir "io_launcher.py") --name "$DeviceName" --setup

# 7. Create Start Menu + Startup shortcuts named "IO" (runs silently via pythonw.exe near the clock)
$launcherScript = Join-Path $InstallDir "io_launcher.py"
$wsh = New-Object -ComObject WScript.Shell

$startupDir = [Environment]::GetFolderPath("Startup")
$startMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) ""

foreach ($targetDir in @($startupDir, $startMenuDir)) {
    $lnkPath = Join-Path $targetDir "$AppName.lnk"
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = $venvPyW
    $sc.Arguments = "`"$launcherScript`""
    $sc.WorkingDirectory = $InstallDir
    $sc.Description = "IO Multi-Platform Agent"
    $sc.Save()
}
Write-Ok "Created 'IO' shortcut in Start Menu & Windows Startup (auto-starts near clock)"

# 8. Open Windows Firewall for built-in IO File Share (best-effort if elevated)
try {
    New-NetFirewallRule -DisplayName "IO Agent File Share (TCP 8787)" -Direction Inbound -Protocol TCP -LocalPort 8787 -Action Allow -ErrorAction SilentlyContinue | Out-Null
} catch { }

# 9. Launch IO Agent immediately near the system clock
Write-Info "Starting IO near the taskbar clock..."
Start-Process -FilePath $venvPyW -ArgumentList "`"$launcherScript`"" -WorkingDirectory $InstallDir
Write-Ok "IO Agent is now running near the clock!"

Write-Host ""
Write-Host "======================================================" -ForegroundColor Green
Write-Host "   IO Agent installed successfully!" -ForegroundColor White
Write-Host "   Device Name : $DeviceName" -ForegroundColor Gray
Write-Host "   Shared Dir  : $env:USERPROFILE\IOShared" -ForegroundColor Gray
Write-Host "======================================================" -ForegroundColor Green
Write-Host ""
