#Requires -Version 5.0
<#
.SYNOPSIS
Stop the JARVIS WhatsApp bridge Node sidecar.
#>
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$pidFile = Join-Path $repo 'artifacts\whatsapp\bridge.pid'
$stopped = $false
if (Test-Path $pidFile) {
    $bridgePid = (Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($bridgePid -and ($bridgePid -as [int])) {
        $p = Get-Process -Id ([int]$bridgePid) -ErrorAction SilentlyContinue
        if ($p -and $p.ProcessName -match '^node$') {
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
            Write-Output "Stopped WhatsApp bridge pid=$($p.Id)"
            $stopped = $true
        }
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
}
# Fallback: only a node process whose command line names this repo's bridge path.
$bridgeFull = (Join-Path $repo 'integrations\whatsapp-bridge\bridge.mjs')
Get-CimInstance Win32_Process -Filter "Name='node.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*$bridgeFull*" } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Output "Stopped stray WhatsApp bridge pid=$($_.ProcessId)"
        $stopped = $true
    }
if (-not $stopped) { Write-Output 'No WhatsApp bridge process found.' }
exit 0
