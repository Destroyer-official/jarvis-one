#Requires -Version 5.0
<#
.SYNOPSIS
Register the ONLOGON scheduled task "JARVIS WhatsApp Bridge" (requires elevation).

.DESCRIPTION
Starts scripts/dev/start-whatsapp-bridge.ps1 hidden at user logon so the
linked-device bridge reconnects automatically after reboot/logon. The bridge
is fail-closed: without JARVIS_GATEWAY_TOKEN it refuses inbound, and with an
empty allowlist it drops everything until you configure your number.

Remove with:
  schtasks.exe /Delete /TN "JARVIS WhatsApp Bridge" /F
#>
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$startScript = Join-Path $repo 'scripts\dev\start-whatsapp-bridge.ps1'
if (-not (Test-Path $startScript)) {
    Write-Output "Missing $startScript"
    exit 1
}
$taskName = 'JARVIS WhatsApp Bridge'
$tr = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$startScript`""
& schtasks.exe /Create /TN $taskName /TR $tr /SC ONLOGON /RL LIMITED /F
if ($LASTEXITCODE -ne 0) {
    Write-Output "Failed to register scheduled task '$taskName' (exit $LASTEXITCODE). Run this script from an elevated PowerShell."
    exit $LASTEXITCODE
}
Write-Output "Registered ONLOGON task '$taskName'."
& schtasks.exe /Query /TN $taskName /FO LIST
