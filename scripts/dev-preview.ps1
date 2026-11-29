<#
.SYNOPSIS
    One-click local preview launcher for Web Linux System Center v2.0 (full Mock mode).
.EXAMPLE
    .\scripts\dev-preview.ps1
    .\scripts\dev-preview.ps1 -BindHost 127.0.0.1 -Port 8080 -Reload
#>
[CmdletBinding()]
param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$Reload
)

$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $ProjectRoot "backend"

$PythonExe = $null
$Candidates = @(
    (Join-Path $ProjectRoot ".venv\Scripts\python.exe"),
    (Join-Path $ProjectRoot ".venv\bin\python")
)
foreach ($Candidate in $Candidates) {
    if (Test-Path -LiteralPath $Candidate) {
        $PythonExe = $Candidate
        break
    }
}
if (-not $PythonExe) {
    $Cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($Cmd) {
        $PythonExe = $Cmd.Source
    }
}
if (-not $PythonExe) {
    $Cmd3 = Get-Command python3 -ErrorAction SilentlyContinue
    if ($Cmd3) {
        $PythonExe = $Cmd3.Source
    }
}
if (-not $PythonExe) {
    Write-Error "Python interpreter not found. Create .venv or install Python 3.11+ first."
    exit 1
}

$env:PYTHONPATH = $BackendDir
$env:PROVIDER_MODE = "mock"
$env:CONTROL_MODE = "mock"
$env:TERMINAL_MODE = "mock"
$env:FILE_MANAGER_MODE = "mock"

if ([string]::IsNullOrWhiteSpace($env:API_TOKEN)) {
    $env:API_TOKEN = "dev-token-123"
}
if ([string]::IsNullOrWhiteSpace($env:ALLOWED_ORIGINS)) {
    $env:ALLOWED_ORIGINS = "http://localhost:${Port},http://127.0.0.1:${Port}"
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " Web Linux System Center v2.0 - Local Mock Preview" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " Python : $PythonExe"
Write-Host " URL    : http://${BindHost}:${Port}"
Write-Host " Modes  : PROVIDER=mock CONTROL=mock TERMINAL=mock FILE_MANAGER=mock"
Write-Host " Token  : $($env:API_TOKEN)"
Write-Host " Origins: $($env:ALLOWED_ORIGINS)"
Write-Host "============================================================" -ForegroundColor Cyan

$UvicornArgs = @("-m", "uvicorn", "app.main:app", "--host", $BindHost, "--port", "$Port")
if ($Reload) {
    $UvicornArgs += "--reload"
}

& $PythonExe @UvicornArgs
exit $LASTEXITCODE
