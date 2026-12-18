#Requires -Version 5.0
<#
.SYNOPSIS
Start llama-swap + upstream Vulkan llama-server on loopback 127.0.0.1:8080.
#>
param(
    [int]$Port = 8080,
    [int]$WaitSeconds = 30
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$exe = Join-Path $repo 'artifacts\tools\llama-swap\llama-swap.exe'
$cfg = Join-Path $repo 'configs\llama-swap.yaml'
$logDir = Join-Path $repo 'data\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'llama-swap.log'

if (-not (Test-Path $exe)) {
    Write-Warning "llama-swap.exe not found at $exe"
    exit 1
}

try {
    $null = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/models" -TimeoutSec 2 -ErrorAction Stop
    Write-Output "llama-swap already listening on http://127.0.0.1:$Port/v1"
    exit 0
} catch {
}

Write-Output "Starting llama-swap on 127.0.0.1:$Port..."
Start-Process -FilePath $exe -ArgumentList @('-config', $cfg, '-listen', "127.0.0.1:$Port") -WorkingDirectory $repo -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError (Join-Path $logDir 'llama-swap.err.log')

$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/models" -TimeoutSec 2 -ErrorAction Stop
        Write-Output "llama-swap ready on http://127.0.0.1:$Port/v1"
        exit 0
    } catch {
        Start-Sleep -Milliseconds 500
    }
}

Write-Warning "Timed out waiting for llama-swap on 127.0.0.1:$Port; check $log"
exit 1
