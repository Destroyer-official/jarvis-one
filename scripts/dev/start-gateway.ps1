#Requires -Version 5.0
<#
.SYNOPSIS
Start the JARVIS ONE gateway hidden on 127.0.0.1:8000 with the assistant profile.
#>
param(
    [string]$Profile = 'assistant',
    [int]$WaitSeconds = 30
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$python = Join-Path $repo 'artifacts\venv\Scripts\python.exe'
$artifactDir = Join-Path $repo 'artifacts\gateway'
$logOut = Join-Path $artifactDir 'gateway.log'
$logErr = Join-Path $artifactDir 'gateway.err.log'
$pidFile = Join-Path $artifactDir 'gateway.pid'
$healthUrl = 'http://127.0.0.1:8000/api/health'

New-Item -ItemType Directory -Force -Path $artifactDir | Out-Null

foreach ($name in @(
    'JARVIS_GATEWAY_TOKEN',
    'JARVIS__GATEWAY__AUTH_TOKEN',
    'JARVIS_WHATSAPP_ALLOW',
    'JARVIS_WHATSAPP_BRIDGE_TOKEN'
)) {
    if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) {
        $machine = [Environment]::GetEnvironmentVariable($name, 'Machine')
        $user = [Environment]::GetEnvironmentVariable($name, 'User')
        $value = if ($machine) { $machine } else { $user }
        if ($value) { [Environment]::SetEnvironmentVariable($name, $value, 'Process') }
    }
}

if ($Profile) {
    $env:JARVIS_PROFILE = $Profile
}

function Test-GatewayHealth {
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 -Uri $healthUrl
        if ($resp.StatusCode -eq 200) { return $resp.Content }
    } catch { }
    return $null
}

$svc = Get-Service -Name 'JARVISOneGateway' -ErrorAction SilentlyContinue
if ($svc -and $svc.Status -eq 'Running') {
    Write-Warning "JARVISOneGateway Windows service is running in Session 0 on port 8000 (no desktop UI / limited GPU)."
    Write-Warning "Stop it from an elevated PowerShell first: Stop-Service JARVISOneGateway"
    exit 1
}

$existing = Test-GatewayHealth
if ($existing) {
    Write-Output "Gateway already running: $existing"
    exit 0
}

if (-not (Test-Path $python)) {
    Write-Output "Missing venv python: $python"
    exit 1
}

$proc = Start-Process -FilePath $python `
    -ArgumentList @('-m', 'jarvis_one.cli.main', 'up', '--profile', $Profile) `
    -WorkingDirectory $repo -WindowStyle Hidden `
    -RedirectStandardOutput $logOut -RedirectStandardError $logErr -PassThru
Set-Content -Path $pidFile -Value $proc.Id -Encoding ascii

for ($i = 0; $i -lt [Math]::Max(1, $WaitSeconds); $i++) {
    Start-Sleep -Seconds 1
    $health = Test-GatewayHealth
    if ($health) {
        Write-Output "Gateway started (pid=$($proc.Id), profile=$Profile): $health"
        Write-Output "Logs: $logOut ; $logErr"
        exit 0
    }
    if ($proc.HasExited) {
        Write-Output "Gateway exited early with code $($proc.ExitCode). See $logErr"
        exit 1
    }
}

Write-Output "Gateway did not answer /api/health within ${WaitSeconds}s (pid=$($proc.Id)). See $logErr"
exit 1
