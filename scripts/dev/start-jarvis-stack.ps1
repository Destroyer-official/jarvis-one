#Requires -Version 5.1
<#
.SYNOPSIS
Non-elevated, idempotent Windows-login startup stack for JARVIS ONE.

.DESCRIPTION
Brings up the full interactive Session 1 JARVIS ONE stack in order without
spawning duplicate processes or killing any running services:
  1. llama-swap        (127.0.0.1:8080, non-elevated Vulkan/CPU model router)
  2. Gateway           (127.0.0.1:8000; starts Brain MCP :8765, HeartbeatDaemon,
                        GoalQueueWorker, and proactive watchers)
  3. WhatsApp Bridge   (127.0.0.1:18082, skipped with -SkipWhatsapp)
  4. Global Hotkey Bar (Ctrl+Space toggle, Ctrl+Alt+K kill-all, Alt+D mic;
                        F12 emergency kill switch active inside desktop automation runs)
  5. Everything.exe    (-startup -minimized)

.EXAMPLE
  .\scripts\dev\start-jarvis-stack.ps1 -DryRun
  .\scripts\dev\start-jarvis-stack.ps1 -SkipWhatsapp
  .\scripts\dev\start-jarvis-stack.ps1 -Profile assistant
#>
param(
    [switch]$DryRun,
    [switch]$SkipWhatsapp,
    [string]$Profile = 'assistant',
    [string]$GatewayUrl = 'http://127.0.0.1:8000',
    [int]$LlamaSwapPort = 8080,
    [int]$WhatsappPort = 18082,
    [int]$BrainMcpPort = 8765
)

$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$swapScript = Join-Path $PSScriptRoot 'start-llama-swap.ps1'
$swapExe = Join-Path $repo 'artifacts\tools\llama-swap\llama-swap.exe'
$swapCfg = Join-Path $repo 'configs\llama-swap.yaml'
$gatewayScript = Join-Path $PSScriptRoot 'start-gateway.ps1'
$venvPython = Join-Path $repo 'artifacts\venv\Scripts\python.exe'
$waScript = Join-Path $PSScriptRoot 'start-whatsapp-bridge.ps1'
$waBridgeMjs = Join-Path $repo 'integrations\whatsapp-bridge\bridge.mjs'
$waNodeModules = Join-Path $repo 'integrations\whatsapp-bridge\node_modules'
$results = New-Object System.Collections.Generic.List[object]

function Add-StackResult {
    param([string]$Component, [string]$State, [string]$Detail)
    $results.Add([pscustomobject]@{
        Component = $Component
        State     = $State
        Detail    = $Detail
    })
    Write-Output ("[{0,-15}] {1,-20} {2}" -f $State, $Component, $Detail)
}

function Test-HttpOk {
    param([string]$Uri, [hashtable]$Headers = @{}, [int]$TimeoutSec = 2)
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri $Uri -Headers $Headers -TimeoutSec $TimeoutSec -ErrorAction Stop
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 300)
    } catch {
        return $false
    }
}

function Test-TcpPort {
    param([string]$HostName = '127.0.0.1', [int]$Port, [int]$TimeoutMs = 400)
    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect($HostName, $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) {
            $client.EndConnect($iar)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        if ($client) { $client.Dispose() }
    }
}

function Resolve-PythonW {
    $candidates = @(
        (Join-Path $repo 'artifacts\venv\Scripts\pythonw.exe'),
        (Join-Path $repo '.venv\Scripts\pythonw.exe')
    )
    foreach ($p in $candidates) {
        if (Test-Path $p) { return $p }
    }
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    $pyCmd = Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pyCmd) { return $pyCmd.Source }
    return $null
}

function Find-EverythingExe {
    $cmd = Get-Command Everything, Everything.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source)) {
        return $cmd.Source
    }
    $candidates = @(
        (Join-Path $env:USERPROFILE 'scoop\apps\everything\current\Everything.exe'),
        (Join-Path $env:USERPROFILE 'scoop\shims\everything.exe'),
        'C:\Program Files\Everything\Everything.exe',
        'C:\Program Files (x86)\Everything\Everything.exe',
        (Join-Path $env:LOCALAPPDATA 'Programs\Everything\Everything.exe')
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    $winGetRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path $winGetRoot) {
        $found = Get-ChildItem -Path $winGetRoot -Filter 'Everything.exe' -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

function Test-HotkeyBarRunning {
    try {
        $procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue
        foreach ($p in $procs) {
            if ($p.CommandLine -and $p.CommandLine -match 'jarvis_one\s+commandbar') {
                return $p.ProcessId
            }
        }
    } catch { }
    return $null
}

Write-Output "=== JARVIS ONE Startup Stack (repo=$repo, profile=$Profile, dryRun=$DryRun, skipWhatsapp=$SkipWhatsapp) ==="

# 1. llama-swap (:8080, non-elevated)
$swapUrl = "http://127.0.0.1:$LlamaSwapPort/v1/models"
if (Test-HttpOk -Uri $swapUrl) {
    Add-StackResult 'llama-swap' 'ALREADY_RUNNING' "$swapUrl"
} elseif (-not (Test-Path $swapScript)) {
    Add-StackResult 'llama-swap' 'MISSING' "Script not found: $swapScript"
} elseif (-not (Test-Path $swapExe)) {
    Add-StackResult 'llama-swap' 'MISSING' "Binary not found: $swapExe"
} elseif (-not (Test-Path $swapCfg)) {
    Add-StackResult 'llama-swap' 'MISSING' "Config not found: $swapCfg"
} elseif ($DryRun) {
    Add-StackResult 'llama-swap' 'WOULD_START' "& '$swapScript' -Port $LlamaSwapPort (exe=$swapExe, cfg=$swapCfg)"
} else {
    try {
        & $swapScript -Port $LlamaSwapPort
        Add-StackResult 'llama-swap' 'STARTED' "Listening on 127.0.0.1:$LlamaSwapPort"
    } catch {
        Add-StackResult 'llama-swap' 'FAILED' "$_"
    }
}

# 2. Gateway (:8000 -> also starts Brain MCP :8765, HeartbeatDaemon, GoalQueueWorker, proactive watchers)
$gwHealthUrl = ($GatewayUrl.TrimEnd('/')) + '/api/health'
$svc = Get-Service -Name 'JARVISOneGateway' -ErrorAction SilentlyContinue
if (Test-HttpOk -Uri $gwHealthUrl) {
    $mcpState = if (Test-TcpPort -Port $BrainMcpPort) { "brain-mcp :$BrainMcpPort UP" } else { "brain-mcp :$BrainMcpPort not listening" }
    Add-StackResult 'gateway' 'ALREADY_RUNNING' "$gwHealthUrl ($mcpState; owns HeartbeatDaemon, GoalQueueWorker, watchers)"
} elseif ($svc -and $svc.Status -eq 'Running') {
    Add-StackResult 'gateway' 'SERVICE_CONFLICT' "JARVISOneGateway Session-0 service is running; stop it manually in elevated PowerShell for Session-1 GPU + GUI control."
} elseif (-not (Test-Path $gatewayScript)) {
    Add-StackResult 'gateway' 'MISSING' "Script not found: $gatewayScript"
} elseif (-not (Test-Path $venvPython)) {
    Add-StackResult 'gateway' 'MISSING' "Venv python not found: $venvPython"
} elseif ($DryRun) {
    Add-StackResult 'gateway' 'WOULD_START' "& '$gatewayScript' -Profile $Profile (python=$venvPython; starts Brain MCP :$BrainMcpPort, HeartbeatDaemon, GoalQueueWorker, watchers)"
} else {
    try {
        & $gatewayScript -Profile $Profile
        Add-StackResult 'gateway' 'STARTED' "$gwHealthUrl (profile=$Profile)"
    } catch {
        Add-StackResult 'gateway' 'FAILED' "$_"
    }
}

# 3. WhatsApp Bridge (:18082)
if ($SkipWhatsapp) {
    Add-StackResult 'whatsapp-bridge' 'SKIPPED' '-SkipWhatsapp specified'
} else {
    $waHeaders = @{}
    $waToken = [Environment]::GetEnvironmentVariable('JARVIS_WHATSAPP_BRIDGE_TOKEN', 'Process')
    if (-not $waToken) { $waToken = [Environment]::GetEnvironmentVariable('JARVIS_WHATSAPP_BRIDGE_TOKEN', 'User') }
    if ($waToken) { $waHeaders['Authorization'] = "Bearer $waToken" }
    $waStatusUrl = "http://127.0.0.1:$WhatsappPort/status"
    $nodeCmd = Get-Command node.exe -ErrorAction SilentlyContinue | Select-Object -First 1

    if (Test-HttpOk -Uri $waStatusUrl -Headers $waHeaders) {
        Add-StackResult 'whatsapp-bridge' 'ALREADY_RUNNING' "$waStatusUrl"
    } elseif (-not (Test-Path $waScript)) {
        Add-StackResult 'whatsapp-bridge' 'MISSING' "Script not found: $waScript"
    } elseif (-not (Test-Path $waBridgeMjs)) {
        Add-StackResult 'whatsapp-bridge' 'MISSING' "Bridge entry not found: $waBridgeMjs"
    } elseif (-not (Test-Path $waNodeModules)) {
        Add-StackResult 'whatsapp-bridge' 'MISSING' "node_modules missing: $waNodeModules"
    } elseif (-not $nodeCmd) {
        Add-StackResult 'whatsapp-bridge' 'MISSING' 'node.exe not found on PATH'
    } elseif ($DryRun) {
        Add-StackResult 'whatsapp-bridge' 'WOULD_START' "& '$waScript' (node=$($nodeCmd.Source), bridge=$waBridgeMjs)"
    } else {
        try {
            & $waScript
            Add-StackResult 'whatsapp-bridge' 'STARTED' "$waStatusUrl"
        } catch {
            Add-StackResult 'whatsapp-bridge' 'FAILED' "$_"
        }
    }
}

# 4. Global Hotkey Bar (Ctrl+Space, Ctrl+Alt+K, Alt+D; F12 kill switch active in desktop automation runs)
$pyw = Resolve-PythonW
$hkPid = Test-HotkeyBarRunning
if ($hkPid) {
    Add-StackResult 'hotkey-bar' 'ALREADY_RUNNING' "pid=$hkPid (Ctrl+Space, Ctrl+Alt+K; F12 active during desktop automation)"
} elseif (-not $pyw) {
    Add-StackResult 'hotkey-bar' 'MISSING' 'pythonw.exe / python.exe not found'
} elseif ($DryRun) {
    Add-StackResult 'hotkey-bar' 'WOULD_START' "`"$pyw`" -m jarvis_one commandbar --url $GatewayUrl (Ctrl+Space, Ctrl+Alt+K; F12 active during desktop automation)"
} else {
    try {
        $proc = Start-Process -FilePath $pyw `
            -ArgumentList @('-m', 'jarvis_one', 'commandbar', '--url', $GatewayUrl) `
            -WorkingDirectory $repo -WindowStyle Hidden -PassThru
        Add-StackResult 'hotkey-bar' 'STARTED' "pid=$($proc.Id) (Ctrl+Space, Ctrl+Alt+K; F12 active during desktop automation)"
    } catch {
        Add-StackResult 'hotkey-bar' 'FAILED' "$_"
    }
}

# 5. Everything.exe (-startup -minimized)
$evProc = Get-Process -Name 'Everything' -ErrorAction SilentlyContinue | Select-Object -First 1
$evExe = Find-EverythingExe
if ($evProc) {
    Add-StackResult 'everything' 'ALREADY_RUNNING' "pid=$($evProc.Id)"
} elseif (-not $evExe) {
    Add-StackResult 'everything' 'MISSING' 'Everything.exe not found (install via scripts/setup/install_pack_a_tools.ps1)'
} elseif ($DryRun) {
    Add-StackResult 'everything' 'WOULD_START' "`"$evExe`" -startup -minimized"
} else {
    try {
        $proc = Start-Process -FilePath $evExe -ArgumentList @('-startup', '-minimized') -WindowStyle Hidden -PassThru
        Add-StackResult 'everything' 'STARTED' "pid=$($proc.Id) ($evExe)"
    } catch {
        Add-StackResult 'everything' 'FAILED' "$_"
    }
}

$missingCount = @($results | Where-Object { $_.State -eq 'MISSING' }).Count
$failedCount = @($results | Where-Object { $_.State -in @('FAILED', 'SERVICE_CONFLICT') }).Count
Write-Output ("Summary: total={0} missing={1} failed={2} dryRun={3}" -f $results.Count, $missingCount, $failedCount, $DryRun)
if ($missingCount -gt 0 -or $failedCount -gt 0) {
    exit 1
}
exit 0
