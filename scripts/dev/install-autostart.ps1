#Requires -Version 5.1
<#
.SYNOPSIS
Register, inspect, or remove non-elevated Windows login auto-start entries for JARVIS ONE.

.DESCRIPTION
Manages per-user HKCU:\Software\Microsoft\Windows\CurrentVersion\Run entries (no admin required):
  1. JARVISFullStack  - Unified startup stack (`scripts\dev\start-jarvis-stack.ps1`):
                        llama-swap (:8080), Gateway (:8000 + Brain MCP :8765 + daemons),
                        WhatsApp Bridge (:18082), Global Hotkey Bar, and Everything.exe.
                        Registered when `-Install -FullStack` is passed.
  2. JARVISHotkeyBar  - Global Hotkey Bar (`jarvis_one commandbar --url http://127.0.0.1:8000`)
                        Provides Ctrl+Space toggle, Ctrl+Alt+K kill-all, Alt+D mic toggle.
                        Note: F12 emergency hard-stop is armed inside Win32 HumanInterruptHook
                        during active desktop automation runs.
  3. JARVISEverything - Everything.exe minimized in tray (registered only if Everything.exe is on disk).

Does NOT touch or kill existing gateway, WhatsApp, or llama-swap processes.

.EXAMPLE
  .\scripts\dev\install-autostart.ps1 -Install -FullStack
  .\scripts\dev\install-autostart.ps1 -Install
  .\scripts\dev\install-autostart.ps1 -Status
  .\scripts\dev\install-autostart.ps1 -Uninstall
#>
param(
    [switch]$Install,
    [switch]$FullStack,
    [switch]$SkipWhatsapp,
    [switch]$Status,
    [switch]$Uninstall,
    [string]$GatewayUrl = 'http://127.0.0.1:8000',
    [string]$Profile = 'assistant',
    [switch]$LaunchNow
)

$ErrorActionPreference = 'Stop'

$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$fullStackEntry = 'JARVISFullStack'
$hotkeyEntry = 'JARVISHotkeyBar'
$everythingEntry = 'JARVISEverything'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$stackScript = Join-Path $PSScriptRoot 'start-jarvis-stack.ps1'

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
    $wingetPkgRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path $wingetPkgRoot) {
        $found = Get-ChildItem -Path $wingetPkgRoot -Filter 'Everything.exe' -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

function Ensure-RunKey {
    if (-not (Test-Path $runKey)) {
        New-Item -Path $runKey -Force | Out-Null
    }
}

function Show-Status {
    Write-Output "Registry key: $runKey"
    $props = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
    foreach ($name in @($fullStackEntry, $hotkeyEntry, $everythingEntry)) {
        $val = if ($props -and ($props.PSObject.Properties.Name -contains $name)) { $props.$name } else { $null }
        if ($val) {
            Write-Output "  [REGISTERED] $name = $val"
        } else {
            Write-Output "  [MISSING]    $name"
        }
    }
    $pyw = Resolve-PythonW
    $ev = Find-EverythingExe
    $swapExe = Join-Path $repo 'artifacts\tools\llama-swap\llama-swap.exe'
    $node = Get-Command node.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    Write-Output "Detected start-jarvis-stack.ps1: $(if (Test-Path $stackScript) { $stackScript } else { '(not found)' })"
    Write-Output "Detected llama-swap.exe:         $(if (Test-Path $swapExe) { $swapExe } else { '(not found)' })"
    Write-Output "Detected pythonw/python:         $(if ($pyw) { $pyw } else { '(not found)' })"
    Write-Output "Detected node.exe:               $(if ($node) { $node.Source } else { '(not found)' })"
    Write-Output "Detected Everything.exe:         $(if ($ev) { $ev } else { '(not installed)' })"
}

if (-not ($Install -or $Status -or $Uninstall)) {
    $Status = $true
}

if ($Uninstall) {
    Ensure-RunKey
    $props = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
    foreach ($name in @($fullStackEntry, $hotkeyEntry, $everythingEntry)) {
        if ($props -and ($props.PSObject.Properties.Name -contains $name)) {
            Remove-ItemProperty -Path $runKey -Name $name -ErrorAction Stop
            Write-Output "[REMOVED] $name from $runKey"
        } else {
            Write-Output "[SKIP]    $name was not registered"
        }
    }
    if (-not ($Install -or $Status)) {
        exit 0
    }
}

if ($Install) {
    Ensure-RunKey
    $launcherDir = Join-Path $repo 'artifacts\launchers'
    New-Item -ItemType Directory -Path $launcherDir -Force | Out-Null

    if ($FullStack) {
        if (-not (Test-Path $stackScript)) {
            throw "Full stack launcher script not found: $stackScript"
        }
        $extraArgs = "-Profile $Profile -GatewayUrl `"$GatewayUrl`""
        if ($SkipWhatsapp) {
            $extraArgs += ' -SkipWhatsapp'
        }
        $vbsStackPath = Join-Path $launcherDir 'start_full_stack.vbs'
        $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $vbsStackContent = @"
' Auto-generated by scripts/dev/install-autostart.ps1 -Install -FullStack (non-elevated HKCU Run)
' Launches unified JARVIS ONE startup stack idempotently without spawning duplicates.
Dim shell
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = "$repo"
shell.Run """$psExe"" -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""$stackScript"" $extraArgs", 0, False
"@
        Set-Content -Path $vbsStackPath -Value $vbsStackContent -Encoding ASCII
        $fullStackCmd = "wscript.exe //B //NoLogo `"$vbsStackPath`""
        Set-ItemProperty -Path $runKey -Name $fullStackEntry -Value $fullStackCmd -Type String
        Write-Output "[INSTALLED] $fullStackEntry = $fullStackCmd"

        if ($LaunchNow) {
            Start-Process -FilePath 'wscript.exe' -ArgumentList @('//B', '//NoLogo', "`"$vbsStackPath`"") -WindowStyle Hidden
            Write-Output "[STARTED]   Launched $fullStackEntry"
        }
        Write-Output 'Note: start-jarvis-stack.ps1 idempotently launches llama-swap (:8080), Gateway (:8000 + Brain MCP :8765), WhatsApp Bridge (:18082), Hotkey Bar, and Everything.exe.'
    } else {
        $pyw = Resolve-PythonW
        if (-not $pyw) {
            throw 'No pythonw.exe or python.exe found to register JARVISHotkeyBar.'
        }
        # Use a tiny launcher command so working directory is repo root and PYTHONPATH includes src if needed.
        $cmdPath = Join-Path $launcherDir 'start_hotkey_bar.vbs'
        $vbsContent = @"
' Auto-generated by scripts/dev/install-autostart.ps1 (non-elevated HKCU Run)
' Launches JARVIS ONE Global Hotkey Bar (Ctrl+Space toggle, Ctrl+Alt+K stop, Alt+D mic)
' F12 emergency hard-stop is enforced by Win32 HumanInterruptHook during desktop automation.
Dim shell
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = "$repo"
shell.Run """$pyw"" -m jarvis_one commandbar --url $GatewayUrl", 0, False
"@
        Set-Content -Path $cmdPath -Value $vbsContent -Encoding ASCII
        $hotkeyCmd = "wscript.exe //B //NoLogo `"$cmdPath`""
        Set-ItemProperty -Path $runKey -Name $hotkeyEntry -Value $hotkeyCmd -Type String
        Write-Output "[INSTALLED] $hotkeyEntry = $hotkeyCmd"

        if ($LaunchNow) {
            Start-Process -FilePath 'wscript.exe' -ArgumentList @('//B', '//NoLogo', "`"$cmdPath`"") -WindowStyle Hidden
            Write-Output "[STARTED]   Launched $hotkeyEntry"
        }

        $ev = Find-EverythingExe
        if ($ev) {
            $evCmd = "`"$ev`" -startup -minimized"
            Set-ItemProperty -Path $runKey -Name $everythingEntry -Value $evCmd -Type String
            Write-Output "[INSTALLED] $everythingEntry = $evCmd"
        } else {
            Write-Output "[SKIP]      Everything.exe not found on disk; skipped $everythingEntry (install via scripts/setup/install_pack_a_tools.ps1)."
        }
        Write-Output 'Note: Global Hotkey Bar registers Ctrl+Space (toggle), Ctrl+Alt+K (kill all), Alt+D (mic); F12 hard-stop is handled by HumanInterruptHook in win32_actuation.py.'
    }
}

if ($Status) {
    Show-Status
}
exit 0
