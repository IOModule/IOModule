<#
.SYNOPSIS
  Uninstall IO Multi-Platform Agent on Windows 10 & Windows 11.
#>

Write-Host "[IO Uninstall] Stopping IO Agent..." -ForegroundColor Cyan
Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -match "io_launcher\.py|io_agent\.ui"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

$startupLnk   = Join-Path ([Environment]::GetFolderPath("Startup")) "IO.lnk"
$startMenuLnk = Join-Path ([Environment]::GetFolderPath("Programs")) "IO.lnk"
Remove-Item -Force $startupLnk, $startMenuLnk -ErrorAction SilentlyContinue

$baseDir = Join-Path $env:USERPROFILE ".io-agent"
Remove-Item -Recurse -Force (Join-Path $baseDir "IOModule") -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force (Join-Path $baseDir "venv") -ErrorAction SilentlyContinue

Write-Host "[IO Uninstall] IO Agent removed." -ForegroundColor Green
Write-Host "Note: Your config ($baseDir\config.json) and shared folder ($env:USERPROFILE\IOShared) were preserved." -ForegroundColor Gray
