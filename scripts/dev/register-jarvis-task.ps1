#Requires -Version 5.0
<#
.SYNOPSIS
Register the ONLOGON scheduled task "JARVIS ONE Interactive" (requires elevation).

.DESCRIPTION
Starts scripts/dev/start-jarvis.ps1 in the signed-in user session (Session 1)
so Vulkan GPU offload, desktop GUI automation, local voice/vision, and the
WhatsApp bridge start automatically at logon without running in Session 0.

Remove with:
  schtasks.exe /Delete /TN "JARVIS ONE Interactive" /F
#>
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$startScript = Join-Path $repo 'scripts\dev\start-jarvis.ps1'
if (-not (Test-Path $startScript)) {
    Write-Output "Missing $startScript"
    exit 1
}
$taskName = 'JARVIS ONE Interactive'
$tr = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$startScript`" -Profile assistant"
& schtasks.exe /Create /TN $taskName /TR $tr /SC ONLOGON /RL HIGHEST /F
if ($LASTEXITCODE -ne 0) {
    Write-Output "Failed to register scheduled task '$taskName' (exit $LASTEXITCODE). Run this script from an elevated PowerShell."
    exit $LASTEXITCODE
}
Write-Output "Registered ONLOGON task '$taskName'."
& schtasks.exe /Query /TN $taskName /FO LIST
