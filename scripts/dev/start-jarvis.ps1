#Requires -Version 5.0
<#
.SYNOPSIS
Start full interactive JARVIS ONE (Session 1 GPU + desktop apps + WhatsApp bridge).
.DESCRIPTION
Checks whether the LocalSystem Windows service (JARVISOneGateway, Session 0) is
occupying port 8000 (which disables desktop app control and Vulkan GPU offload),
then starts the gateway in assistant profile and the WhatsApp bridge.
#>
param(
    [string]$Profile = 'assistant'
)

$ErrorActionPreference = 'Stop'
$svc = Get-Service -Name 'JARVISOneGateway' -ErrorAction SilentlyContinue
if ($svc -and $svc.Status -eq 'Running') {
    Write-Output "JARVISOneGateway Windows service is currently running in Session 0."
    try {
        Stop-Service -Name 'JARVISOneGateway' -Force -ErrorAction Stop
        Start-Sleep -Seconds 2
        Write-Output "Stopped JARVISOneGateway cleanly."
    } catch {
        Write-Warning "Cannot stop JARVISOneGateway without Administrator rights."
        Write-Warning "Run 'Stop-Service JARVISOneGateway' in an elevated PowerShell first for full GPU + GUI desktop control, then re-run this script."
        exit 1
    }
}

$swapScript = Join-Path $PSScriptRoot 'start-llama-swap.ps1'
if (Test-Path $swapScript) {
    try { & $swapScript } catch { Write-Warning "llama-swap startup skipped: $_" }
}
& (Join-Path $PSScriptRoot 'start-gateway.ps1') -Profile $Profile
& (Join-Path $PSScriptRoot 'start-whatsapp-bridge.ps1')
