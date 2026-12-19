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
    [string]$DeviceName = $env:IO_DEVICE_NAME,
    [string]$NtfyTopic = $(if ($null -ne $env:IO_NTFY_TOPIC) { $env:IO_NTFY_TOPIC } else { "io-agent-nelhorr-20261219" })
)

$ErrorActionPreference = "Stop"

$AppName     = "IO"
$AppVersion  = "1.0.4"
$DefaultRepo = "IOModule/IOModule"
$BaseDir     = Join-Path $env:USERPROFILE ".io-agent"
$InstallDir  = Join-Path $BaseDir "IOModule"
$VenvDir     = Join-Path $BaseDir "venv"

function Write-Info($msg) { Write-Host "[IO Setup] $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "[   OK   ] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "[  WARN  ] $msg" -ForegroundColor Yellow }
function Write-Err($msg)  { Write-Host "[  ERR   ] $msg" -ForegroundColor Red }

function Invoke-Native {
    param(
        [Parameter(Mandatory=$true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [switch]$IgnoreExitCode
    )
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    if (-not $IgnoreExitCode -and $code -ne 0) {
        throw "Command failed (exit $code): $FilePath $($Arguments -join ' ')"
    }
    return $code
}

function Stop-ExistingIOAgent {
    try {
        $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and (
                $_.CommandLine -like "*io_launcher.py*" -or
                $_.CommandLine -like "*io_agent.ui*"
            )
        }
        foreach ($p in $procs) {
            Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        }
        if ($procs) {
            Start-Sleep -Milliseconds 600
        }
    } catch { }
}

# 1. Detect Windows 10 vs Windows 11
$osBuild = [System.Environment]::OSVersion.Version.Build
$winLabel = if ($osBuild -ge 22000) { "Windows 11 (Build $osBuild)" } else { "Windows 10 (Build $osBuild)" }

Write-Host ""
Write-Host "======================================================" -ForegroundColor Cyan
Write-Host "   IO Multi-Platform Agent Installer v$AppVersion" -ForegroundColor White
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

# 3. Ensure Python 3 is installed (skip Windows Store stub, prefer working tkinter)
function Find-Python {
    $candidates = @()
    foreach ($cmd in @("py", "python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found -and $found.Source -notlike "*WindowsApps*") {
            if ($cmd -eq "py") {
                $candidates += ,@("py", "-3")
            } else {
                $candidates += ,@($found.Source)
            }
        }
    }
    $localPyRoot = Join-Path $env:LOCALAPPDATA "Programs\Python"
    if (Test-Path $localPyRoot) {
        Get-ChildItem -Path $localPyRoot -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending | ForEach-Object {
                $exe = Join-Path $_.FullName "python.exe"
                if (Test-Path $exe) { $candidates += ,@($exe) }
            }
    }

    $fallback = $null
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        foreach ($cand in $candidates) {
            try {
                if ($cand.Count -gt 1) {
                    $ver = & $cand[0] $cand[1] --version 2>&1
                    $okVer = ($LASTEXITCODE -eq 0 -and ($ver -join " ") -match "Python 3\.")
                    if ($okVer) {
                        & $cand[0] $cand[1] -c "import tkinter" 2>$null
                        if ($LASTEXITCODE -eq 0) { return $cand }
                        if (-not $fallback) { $fallback = $cand }
                    }
                } else {
                    $ver = & $cand[0] --version 2>&1
                    $okVer = ($LASTEXITCODE -eq 0 -and ($ver -join " ") -match "Python 3\.")
                    if ($okVer) {
                        & $cand[0] -c "import tkinter" 2>$null
                        if ($LASTEXITCODE -eq 0) { return $cand }
                        if (-not $fallback) { $fallback = $cand }
                    }
                }
            } catch { }
        }
    } finally {
        $ErrorActionPreference = $prevPref
    }
    return $fallback
}

$pyCmd = Find-Python
if (-not $pyCmd) {
    Write-Warn "Python 3 not found. Attempting automatic install via winget..."
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Invoke-Native -FilePath "winget" -Arguments @("install", "-e", "--id", "Python.Python.3.12", "--accept-package-agreements", "--accept-source-agreements") -IgnoreExitCode | Out-Null
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
        $pyCmd = Find-Python
    }
    if (-not $pyCmd) {
        throw "Python 3 is required. Please install Python 3 from https://www.python.org/downloads/ (check 'Add Python to PATH') and re-run."
    }
}
Write-Ok "Found Python: $($pyCmd -join ' ')"

# Stop any running IO Agent instance before upgrading files/venv
Stop-ExistingIOAgent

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
            Invoke-Native -FilePath "git" -Arguments @("-C", $InstallDir, "fetch", "origin", $Branch, "--depth", "1") | Out-Null
            Invoke-Native -FilePath "git" -Arguments @("-C", $InstallDir, "reset", "--hard", "origin/$Branch") | Out-Null
        } else {
            if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir }
            Invoke-Native -FilePath "git" -Arguments @("clone", "--depth", "1", "--branch", $Branch, "https://github.com/$Repo.git", $InstallDir) | Out-Null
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
$venvPy  = Join-Path $VenvDir "Scripts\python.exe"
$venvPyW = Join-Path $VenvDir "Scripts\pythonw.exe"
$venvPip = Join-Path $VenvDir "Scripts\pip.exe"

$needNewVenv = -not ((Test-Path $venvPy) -and (Test-Path $venvPyW) -and (Test-Path $venvPip))
if (-not $needNewVenv) {
    $code = Invoke-Native -FilePath $venvPy -Arguments @("-c", "import sys") -IgnoreExitCode
    if ($code -ne 0) { $needNewVenv = $true }
}
if ($needNewVenv) {
    Write-Info "Setting up isolated Python virtual environment..."
    if (Test-Path $VenvDir) { Remove-Item -Recurse -Force $VenvDir }
    if ($pyCmd.Count -gt 1) {
        Invoke-Native -FilePath $pyCmd[0] -Arguments @($pyCmd[1], "-m", "venv", $VenvDir) | Out-Null
    } else {
        Invoke-Native -FilePath $pyCmd[0] -Arguments @("-m", "venv", $VenvDir) | Out-Null
    }
} else {
    Write-Info "Reusing healthy Python virtual environment at $VenvDir"
}

Write-Info "Installing IO Agent libraries (pystray, Pillow, psutil)..."
Invoke-Native -FilePath $venvPy -Arguments @("-m", "pip", "install", "--upgrade", "pip", "--quiet") -IgnoreExitCode | Out-Null
Invoke-Native -FilePath $venvPip -Arguments @("install", "-r", (Join-Path $InstallDir "requirements.txt"), "--quiet") | Out-Null
Write-Ok "Libraries installed"

# 6. Save Device Name & ntfy topic into ~/.io-agent/config.json
Invoke-Native -FilePath $venvPy -Arguments @((Join-Path $InstallDir "io_launcher.py"), "--name", $DeviceName, "--ntfy-topic", $NtfyTopic, "--setup") | Out-Null

# 7. Create Start Menu + Startup shortcuts named "IO" (runs silently via pythonw.exe near the clock)
$launcherScript = Join-Path $InstallDir "io_launcher.py"
$wsh = New-Object -ComObject WScript.Shell

$startupDir   = [Environment]::GetFolderPath("Startup")
$startMenuDir = [Environment]::GetFolderPath("Programs")

$startupLnk = Join-Path $startupDir "$AppName.lnk"
$scStart = $wsh.CreateShortcut($startupLnk)
$scStart.TargetPath = $venvPyW
$scStart.Arguments = "`"$launcherScript`" --autostart"
$scStart.WorkingDirectory = $InstallDir
$scStart.Description = "IO Multi-Platform Agent"
$scStart.Save()

$menuLnk = Join-Path $startMenuDir "$AppName.lnk"
$scMenu = $wsh.CreateShortcut($menuLnk)
$scMenu.TargetPath = $venvPyW
$scMenu.Arguments = "`"$launcherScript`" --show"
$scMenu.WorkingDirectory = $InstallDir
$scMenu.Description = "IO Multi-Platform Agent"
$scMenu.Save()

Write-Ok "Created 'IO' shortcut in Start Menu & Windows Startup (auto-starts near clock)"

# 8. Open Windows Firewall for built-in IO File Share (best-effort if elevated)
try {
    New-NetFirewallRule -DisplayName "IO Agent File Share (TCP 8787)" -Direction Inbound -Protocol TCP -LocalPort 8787 -Action Allow -ErrorAction SilentlyContinue | Out-Null
} catch { }

# 9. Launch IO Agent immediately near the system clock & verify it stays running
$ipcPath = Join-Path $BaseDir "ipc.json"
if (Test-Path $ipcPath) { Remove-Item -Force $ipcPath -ErrorAction SilentlyContinue }

Write-Info "Starting IO near the taskbar clock..."
$proc = Start-Process -FilePath $venvPyW -ArgumentList "`"$launcherScript`"" -WorkingDirectory $InstallDir -PassThru

Write-Info "Verifying installation..."
$verified = $false
for ($i = 0; $i -lt 12; $i++) {
    Start-Sleep -Milliseconds 500
    if ((Test-Path $ipcPath) -and -not $proc.HasExited) {
        $verified = $true
        break
    }
}

$cfgPath = Join-Path $BaseDir "config.json"
if (-not (Test-Path $cfgPath)) { throw "Missing config file: $cfgPath" }
if (-not (Test-Path $startupLnk)) { throw "Missing Windows Startup shortcut: $startupLnk" }

if (-not $verified) {
    Write-Err "IO Agent did not stay running after startup!"
    foreach ($logName in @("crash.log", "io_agent.log")) {
        $logFile = Join-Path $BaseDir $logName
        if (Test-Path $logFile) {
            Write-Err "--- Last lines of $logFile ---"
            Get-Content $logFile -Tail 15 | ForEach-Object { Write-Host $_ -ForegroundColor Red }
        }
    }
    throw "IO Agent installation verification failed."
}

Write-Ok "Verified: IO Agent is running near the clock (IPC ready)"

Write-Host ""
Write-Host "======================================================" -ForegroundColor Green
Write-Host "   IO Agent v$AppVersion installed & verified!" -ForegroundColor White
Write-Host "   Device Name : $DeviceName" -ForegroundColor Gray
Write-Host "   ntfy Topic  : $(if ($NtfyTopic) { $NtfyTopic } else { 'disabled' })" -ForegroundColor Gray
Write-Host "   Shared Dir  : $env:USERPROFILE\IOShared" -ForegroundColor Gray
Write-Host "   Startup     : $startupLnk" -ForegroundColor Gray
Write-Host "======================================================" -ForegroundColor Green
Write-Host ""
