#Requires -Version 5.0
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$pidFile = Join-Path $repo 'artifacts\gateway\gateway.pid'
if (Test-Path $pidFile) {
    $pidVal = [int](Get-Content $pidFile -Raw).Trim()
    $proc = Get-Process -Id $pidVal -ErrorAction SilentlyContinue
    if ($proc) {
        Stop-Process -Id $pidVal -Force
        Write-Output "Stopped JARVIS gateway pid=$pidVal"
    } else {
        Write-Output "Gateway pid=$pidVal was not running"
    }
    Remove-Item $pidFile -ErrorAction SilentlyContinue
} else {
    Write-Output "No gateway pid file found"
}
