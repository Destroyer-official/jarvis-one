#Requires -Version 5.0
<#
.SYNOPSIS
Start the JARVIS WhatsApp bridge (Node/Baileys sidecar) hidden, with logging.

.DESCRIPTION
Idempotent: if the bridge control API already answers on 127.0.0.1:18082/status
the script reports its status and exits. Otherwise it launches node bridge.mjs
with stdout/stderr redirected to artifacts/whatsapp/bridge.log and
artifacts/whatsapp/bridge.err.log and records the PID in
artifacts/whatsapp/bridge.pid.

Environment variables (JARVIS_GATEWAY_TOKEN, JARVIS_WHATSAPP_ALLOW,
JARVIS_WHATSAPP_BRIDGE_TOKEN, ...) are read from the current process first,
then the Machine scope, then the User scope, so a hidden/ONLOGON launch picks
up the values configured with setx.

The bridge is fail-closed: without a >=32-char JARVIS_GATEWAY_TOKEN it starts
and shows QR but refuses to forward inbound messages.
#>
param(
    [int]$WaitSeconds = 8
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$bridgeDir = Join-Path $repo 'integrations\whatsapp-bridge'
$artifactDir = Join-Path $repo 'artifacts\whatsapp'
$logOut = Join-Path $artifactDir 'bridge.log'
$logErr = Join-Path $artifactDir 'bridge.err.log'
$pidFile = Join-Path $artifactDir 'bridge.pid'
$statusUrl = 'http://127.0.0.1:18082/status'

New-Item -ItemType Directory -Force -Path $artifactDir | Out-Null

foreach ($name in @(
    'JARVIS_GATEWAY_TOKEN',
    'JARVIS_WHATSAPP_ALLOW',
    'JARVIS_WHATSAPP_BRIDGE_TOKEN',
    'JARVIS_WHATSAPP_GROUPS',
    'JARVIS_WHATSAPP_SELFCHAT',
    'JARVIS_WHATSAPP_DISABLE',
    'JARVIS_WHATSAPP_AUTH_DIR',
    'JARVIS_WHATSAPP_GATEWAY_TIMEOUT_MS'
)) {
    if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) {
        $machine = [Environment]::GetEnvironmentVariable($name, 'Machine')
        $user = [Environment]::GetEnvironmentVariable($name, 'User')
        $value = if ($machine) { $machine } else { $user }
        if ($value) { [Environment]::SetEnvironmentVariable($name, $value, 'Process') }
    }
}

function Get-BridgeStatus {
    try {
        $headers = @{}
        if ($env:JARVIS_WHATSAPP_BRIDGE_TOKEN) {
            $headers['Authorization'] = "Bearer $($env:JARVIS_WHATSAPP_BRIDGE_TOKEN)"
        }
        $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 -Headers $headers -Uri $statusUrl
        $status = $resp.Content | ConvertFrom-Json
        return "connected=$($status.connected) disabled=$($status.disabled) circuit_open=$($status.circuit_open) gateway_auth_failed=$($status.gateway_auth_failed)"
    } catch {
        return $null
    }
}

$existing = Get-BridgeStatus
if ($existing) {
    Write-Output "WhatsApp bridge already running: $existing"
    exit 0
}

if (-not (Test-Path (Join-Path $bridgeDir 'node_modules'))) {
    Write-Output "node_modules missing in $bridgeDir - run 'npm install' there first (see integrations/whatsapp-bridge/README.md)."
    exit 1
}

$node = (Get-Command node.exe -ErrorAction SilentlyContinue).Source
if (-not $node) {
    Write-Output 'node.exe not found on PATH.'
    exit 1
}

$proc = Start-Process -FilePath $node -ArgumentList 'bridge.mjs' `
    -WorkingDirectory $bridgeDir -WindowStyle Hidden `
    -RedirectStandardOutput $logOut -RedirectStandardError $logErr -PassThru
Set-Content -Path $pidFile -Value $proc.Id -Encoding ascii

for ($i = 0; $i -lt [Math]::Max(1, $WaitSeconds); $i++) {
    Start-Sleep -Seconds 1
    $status = Get-BridgeStatus
    if ($status) {
        Write-Output "WhatsApp bridge started (pid=$($proc.Id)): $status"
        Write-Output "Logs: $logOut ; $logErr"
        Write-Output 'QR (until paired): artifacts\whatsapp\qr.png'
        exit 0
    }
    if ($proc.HasExited) {
        Write-Output "WhatsApp bridge exited early with code $($proc.ExitCode). See $logErr"
        exit 1
    }
}
Write-Output "WhatsApp bridge launched (pid=$($proc.Id)) but /status did not answer within ${WaitSeconds}s. See $logOut / $logErr"
exit 2
