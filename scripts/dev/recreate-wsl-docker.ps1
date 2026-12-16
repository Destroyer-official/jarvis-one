<#
.SYNOPSIS
    Recreate the WSL Ubuntu-24.04 distro and restore Docker Engine inside it.

.DESCRIPTION
    Windows-side half of the Docker recreate tooling (see docker/README.md).
    The previous Ubuntu-24.04 distro hosting Docker Engine 29.1.3 + Compose
    2.40.3 was deleted on 2026-12-15 to reclaim C: space. This script gets it
    back in roughly 15 minutes:

      1. Checks wsl.exe is present and prints its version.
      2. Disk preflight: warns when the install drive has less than
         -MinFreeGB (default 40) free, because the distro VHDX grows there.
         Suggests -InstallLocation on another drive when that helps.
      3. If the distro is missing, installs it with
         `wsl --install -d Ubuntu-24.04 --no-launch` (plus `--location <dir>`
         when -InstallLocation is given AND this WSL build supports it -
         checked against `wsl --help`; on this machine, WSL 3.0.5, the flag
         is `--location`, there is no `--install-location`).
      4. STOPS after a fresh install (exit code 2): the first launch of a new
         distro needs an interactive UNIX username/password prompt that no
         script should block on. It prints the exact owner steps and exits.
         The same stop happens for a pre-existing but never-launched distro.
      5. Verifies systemd is running as PID 1 (via the distro's wsl.conf,
         fixed by the WSL-side script when needed; this script then runs
         `wsl --shutdown` and retries, at most twice).
      6. Invokes scripts/dev/setup-docker-in-wsl.sh inside the distro, which
         idempotently installs docker.io + docker-compose-v2, enables the
         docker service, adds the user to the docker group, and verifies
         with `docker version` + hello-world.

    Re-running this script is safe at any point: every step is idempotent
    and already-done steps are skipped or become no-ops.

.PARAMETER DistroName
    WSL distro to create/use. Default: Ubuntu-24.04.

.PARAMETER InstallLocation
    Optional directory for the distro VHDX (maps to `wsl --install
    --location`). Only passed when the installed WSL supports `--location`.
    Example: -InstallLocation D:\WSL\Ubuntu-24.04

.PARAMETER MinFreeGB
    Free-space threshold (GB) for the disk preflight warning. Default: 40.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\dev\recreate-wsl-docker.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\dev\recreate-wsl-docker.ps1 -InstallLocation D:\WSL\Ubuntu-24.04

.NOTES
    Exit codes: 0 = Docker restored and verified
                1 = error (see output)
                2 = owner action needed: interactive first launch (see output)
    No administrator rights are required.
    wsl.exe prints UTF-16LE; captured output is decoded accordingly.
#>
[CmdletBinding()]
param(
    [string]$DistroName = 'Ubuntu-24.04',
    [string]$InstallLocation = '',
    [int]$MinFreeGB = 40
)

$ErrorActionPreference = 'Stop'

function Write-Step { param([string]$Message) Write-Host "[recreate] $Message" -ForegroundColor Cyan }
function Write-WarnLine { param([string]$Message) Write-Host "[recreate] WARN: $Message" -ForegroundColor Yellow }
function Write-Ok { param([string]$Message) Write-Host "[recreate] $Message" -ForegroundColor Green }

function Exit-With {
    param([int]$Code, [string]$Message)
    if ($Code -eq 0) { Write-Ok $Message } else { Write-Host "[recreate] STOPPED (exit $Code): $Message" -ForegroundColor Red }
    exit $Code
}

function ConvertFrom-WslBytes {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return '' }
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -eq 0) { return '' }
    # wsl.exe writes UTF-16LE (BOM-less). Sniff for NUL density, else UTF-8.
    $sample = [Math]::Min($bytes.Length, 512)
    $nulCount = 0
    for ($i = 0; $i -lt $sample; $i++) { if ($bytes[$i] -eq 0) { $nulCount++ } }
    if ($nulCount -gt ($sample / 8)) {
        $text = [System.Text.Encoding]::Unicode.GetString($bytes)
    } else {
        $text = [System.Text.Encoding]::UTF8.GetString($bytes)
    }
    return ($text -replace "`0", '')
}

function Quote-NativeArg {
    param([string]$Arg)
    if ($Arg -match '[\s"]') { return '"' + ($Arg -replace '"', '\"') + '"' }
    return $Arg
}

# Run wsl.exe, capture stdout+stderr (decoded), with a hard timeout so a
# distro stuck at an interactive prompt can never hang this script.
function Invoke-WslCapture {
    param(
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [int]$TimeoutSeconds = 120
    )
    $tmpDir = [System.IO.Path]::GetTempPath()
    $id = [Guid]::NewGuid().ToString('N')
    $outFile = Join-Path $tmpDir "wsl-out-$id.txt"
    $errFile = Join-Path $tmpDir "wsl-err-$id.txt"
    $inFile = Join-Path $tmpDir "wsl-in-$id.txt"
    New-Item -ItemType File -Path $inFile -Force | Out-Null

    $quoted = @($ArgumentList | ForEach-Object { Quote-NativeArg $_ })
    $proc = Start-Process -FilePath 'wsl.exe' -ArgumentList $quoted `
        -RedirectStandardOutput $outFile -RedirectStandardError $errFile `
        -RedirectStandardInput $inFile -PassThru -NoNewWindow
    $timedOut = -not $proc.WaitForExit($TimeoutSeconds * 1000)
    if ($timedOut) {
        try { $proc.Kill() } catch { }
        $proc.WaitForExit() | Out-Null
    }
    $proc.Refresh()
    $exitCode = -1
    if (-not $timedOut) { $exitCode = $proc.ExitCode }

    $text = (ConvertFrom-WslBytes $outFile) + (ConvertFrom-WslBytes $errFile)
    foreach ($f in @($outFile, $errFile, $inFile)) {
        try { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue } catch { }
    }
    return @{ ExitCode = $exitCode; TimedOut = $timedOut; Text = $text }
}

function Get-WslDistroNames {
    $r = Invoke-WslCapture -ArgumentList @('--list', '--quiet') -TimeoutSeconds 60
    if ($r.TimedOut) { Exit-With 1 "`wsl --list --quiet` timed out; check WSL is healthy." }
    $names = @()
    foreach ($line in ($r.Text -split "`r?`n")) {
        $t = $line.Trim()
        # Explanatory output ('Windows Subsystem ... has no installed
        # distributions') contains spaces; distro names never do.
        if ($t -match '^[A-Za-z0-9][A-Za-z0-9._-]*$') { $names += $t }
    }
    return $names
}

function Get-LxssEntry {
    $base = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
    if (-not (Test-Path $base)) { return $null }
    foreach ($key in (Get-ChildItem $base -ErrorAction SilentlyContinue)) {
        $props = Get-ItemProperty $key.PSPath -ErrorAction SilentlyContinue
        if ($props -and $props.DistributionName -eq $DistroName) { return $props }
    }
    return $null
}

function Test-DistroInitialized {
    # Primary signal: after the interactive first launch, WSL records the
    # created user's uid as DefaultUid in the Lxss registry key.
    $lxss = Get-LxssEntry
    if ($lxss -and $null -ne $lxss.DefaultUid -and [int]$lxss.DefaultUid -ge 1000) {
        return $true
    }
    # Fallback signal: a human account (uid >= 1000) exists in /etc/passwd.
    # The probe runs as root with stdin at EOF and a hard timeout, so even
    # if this boot triggers the interactive prompt it exits/killed quickly
    # instead of hanging.
    $probe = Invoke-WslCapture -ArgumentList @('-d', $DistroName, '-u', 'root', '--', 'getent', 'passwd') -TimeoutSeconds 45
    if ($probe.TimedOut -or $probe.ExitCode -ne 0) { return $false }
    foreach ($line in ($probe.Text -split "`r?`n")) {
        $parts = $line.Split(':')
        if ($parts.Count -ge 3) {
            $uid = 0
            if ([int]::TryParse($parts[2], [ref]$uid) -and $uid -ge 1000 -and $uid -lt 65534) {
                return $true
            }
        }
    }
    return $false
}

function Test-SystemdRunning {
    $r = Invoke-WslCapture -ArgumentList @('-d', $DistroName, '--', 'ps', '-p', '1', '-o', 'comm=') -TimeoutSeconds 60
    return (-not $r.TimedOut -and $r.ExitCode -eq 0 -and $r.Text.Trim() -eq 'systemd')
}

function Show-FirstLaunchInstructions {
    Write-Host ''
    Write-Host '================================================================' -ForegroundColor Yellow
    Write-Host ' OWNER ACTION NEEDED: one-time interactive first launch' -ForegroundColor Yellow
    Write-Host '================================================================' -ForegroundColor Yellow
    Write-Host ' The distro is installed but nobody has launched it yet, so no UNIX'
    Write-Host ' user exists. This script deliberately stops here instead of hanging'
    Write-Host ' on an interactive prompt. To finish the first launch:'
    Write-Host ''
    Write-Host "   1. Run:  wsl -d $DistroName"
    Write-Host '      (or click the distro in the Start menu)'
    Write-Host '   2. Wait for the install to finish, then answer the prompts:'
    Write-Host '        Enter new UNIX username:   (pick a name, remember it)'
    Write-Host '        New password:              (you will need this for sudo)'
    Write-Host '        Retype new password:'
    Write-Host '   3. When you see a shell prompt, type:  exit'
    Write-Host '   4. Re-run this script; it skips the install and sets up Docker:'
    Write-Host '        powershell -ExecutionPolicy Bypass -File scripts\dev\recreate-wsl-docker.ps1'
    Write-Host ''
    Write-Host ' Nothing else needs installing by hand. The re-run takes a few minutes.'
    Write-Host '================================================================'
}

# ---------------------------------------------------------------------------
# 1. wsl.exe present?
# ---------------------------------------------------------------------------
if (-not (Get-Command 'wsl.exe' -ErrorAction SilentlyContinue)) {
    Exit-With 1 'wsl.exe not found on PATH. Enable WSL first (elevated PowerShell: `wsl --install --no-distribution`), reboot, then re-run.'
}

$ver = Invoke-WslCapture -ArgumentList @('--version') -TimeoutSeconds 30
if (-not $ver.TimedOut -and $ver.ExitCode -eq 0) {
    $first = ($ver.Text -split "`r?`n" | Where-Object { $_.Trim() -ne '' } | Select-Object -First 1)
    if ($first) { Write-Step "WSL present: $($first.Trim())" }
} else {
    Write-Step 'WSL present (version probe inconclusive).'
}

# ---------------------------------------------------------------------------
# 2. Disk-space preflight (the VHDX grows on the install drive)
# ---------------------------------------------------------------------------
$targetDrive = 'C'
if ($InstallLocation -ne '') { $targetDrive = $InstallLocation.Substring(0, 1).ToUpper() }
$drive = Get-PSDrive -Name $targetDrive -ErrorAction SilentlyContinue
if ($drive -and $null -ne $drive.Free) {
    $freeGB = [Math]::Round($drive.Free / 1GB, 2)
    if ($freeGB -lt $MinFreeGB) {
        Write-WarnLine "${targetDrive}: has only $freeGB GB free (threshold $MinFreeGB GB). The distro VHDX grows on this drive as Docker images are pulled - the install/build may run out of space."
        # Suggest the other drive only when it would actually help.
        if ($InstallLocation -eq '' -and $targetDrive -eq 'C') {
            $dDrive = Get-PSDrive -Name 'D' -ErrorAction SilentlyContinue
            if ($dDrive -and $null -ne $dDrive.Free -and ([Math]::Round($dDrive.Free / 1GB, 2) -ge $MinFreeGB)) {
                $dFreeGB = [Math]::Round($dDrive.Free / 1GB, 2)
                Write-WarnLine "D: has $dFreeGB GB free. To keep the VHDX off C:, re-run with:"
                Write-WarnLine "  -InstallLocation D:\WSL\$DistroName"
            } else {
                Write-WarnLine 'D: does not have enough free space either, so moving the distro would not help right now. Free up space, or continue on C: anyway.'
            }
        }
        Write-WarnLine "Continuing anyway (warning only). Free space or delete the distro later with: wsl --unregister $DistroName"
    } else {
        Write-Step "${targetDrive}: $freeGB GB free (threshold $MinFreeGB GB) - OK."
    }
} else {
    Write-WarnLine "Could not determine free space on ${targetDrive}; continuing."
}

# ---------------------------------------------------------------------------
# 3. Install the distro if missing (without launching it)
# ---------------------------------------------------------------------------
$scriptRoot = $PSScriptRoot
if ([string]::IsNullOrEmpty($scriptRoot)) { $scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path }
$repoRoot = Split-Path -Parent (Split-Path -Parent $scriptRoot)
$setupScriptWin = Join-Path $scriptRoot 'setup-docker-in-wsl.sh'
if (-not (Test-Path -LiteralPath $setupScriptWin)) {
    Exit-With 1 "WSL-side script not found: $setupScriptWin"
}

$distros = @(Get-WslDistroNames)
$justInstalled = $false
$launchedInteractively = $false

if ($distros -contains $DistroName) {
    Write-Step "Distro '$DistroName' already installed; skipping install."
} else {
    Write-Step "Distro '$DistroName' not found. Installing (download can take a few minutes)..."

    # Only encode flags this WSL build actually supports (checked live).
    $help = Invoke-WslCapture -ArgumentList @('--help') -TimeoutSeconds 60
    $helpText = $help.Text
    $supportsNoLaunch = ($helpText -match '--no-launch')
    $supportsLocation = ($helpText -match '--location[\s<]')

    $installArgs = @('--install', '-d', $DistroName)
    if ($InstallLocation -ne '') {
        if (-not $supportsLocation) {
            Exit-With 1 "This WSL build does not support '--location' (see `wsl --help`), so -InstallLocation cannot be used. Re-run without it, or install the distro manually to the wanted path."
        }
        if (-not (Test-Path -LiteralPath $InstallLocation)) {
            New-Item -ItemType Directory -Path $InstallLocation -Force | Out-Null
        }
        $installArgs += @('--location', $InstallLocation)
    }
    if ($supportsNoLaunch) {
        $installArgs += '--no-launch'
    } else {
        Write-WarnLine 'This WSL build has no --no-launch flag; the install will launch the distro interactively. Complete the username/password prompts if they appear, then type exit.'
        $launchedInteractively = $true
    }

    Write-Step "Running: wsl $($installArgs -join ' ')"
    & wsl.exe @installArgs
    if ($LASTEXITCODE -ne 0) {
        Exit-With 1 "wsl --install failed with exit code $LASTEXITCODE. Check the name with `wsl --list --online`, your network connection, and free disk space, then re-run."
    }
    $justInstalled = -not $launchedInteractively

    $distrosAfter = @(Get-WslDistroNames)
    if ($distrosAfter -notcontains $DistroName) {
        Exit-With 1 "Install reported success but '$DistroName' is not in `wsl --list`. Re-run this script."
    }
    Write-Ok "Distro '$DistroName' installed."
}

if ($justInstalled) {
    Show-FirstLaunchInstructions
    exit 2
}

# ---------------------------------------------------------------------------
# 4. Pre-existing distro: has its interactive first launch happened?
# ---------------------------------------------------------------------------
if (-not (Test-DistroInitialized)) {
    Show-FirstLaunchInstructions
    exit 2
}
$lxss = Get-LxssEntry
if ($lxss -and $lxss.BasePath) {
    Write-Step "Distro '$DistroName' found at $($lxss.BasePath) and already initialized."
} else {
    Write-Step "Distro '$DistroName' found and already initialized."
}

# ---------------------------------------------------------------------------
# 5. Verify systemd, then invoke the WSL-side script
# ---------------------------------------------------------------------------
if (Test-SystemdRunning) {
    Write-Ok 'systemd verified as PID 1.'
} else {
    Write-WarnLine 'systemd is not running as PID 1 yet. The WSL-side script will enable it in /etc/wsl.conf; this script then runs `wsl --shutdown` and retries automatically.'
}

# Windows path -> WSL path (/mnt/<drive>/...), e.g. D:\code\ai -> /mnt/d/code/ai
$driveLetter = $repoRoot.Substring(0, 1).ToLower()
$trimmedRoot = $repoRoot.Substring(2).TrimStart('\')
$linuxRepoRoot = '/mnt/' + $driveLetter + '/' + ($trimmedRoot -replace '\\', '/')
$linuxScriptPath = $linuxRepoRoot + '/scripts/dev/setup-docker-in-wsl.sh'

# LF guard: .gitattributes forces eol=lf for *.sh, but if this file was
# edited/saved with CRLF on Windows, bash would fail with '\r' errors.
$shBytes = [System.IO.File]::ReadAllBytes($setupScriptWin)
if ($shBytes -contains 13) {
    Write-WarnLine "CRLF line endings detected in $setupScriptWin. Convert the file to LF (the repo .gitattributes should do this on checkout) or bash will fail."
}

Write-Step "Invoking in-distro setup: wsl -d $DistroName -- bash $linuxScriptPath"
$reconfigs = 0
while ($true) {
    & wsl.exe -d $DistroName -- bash $linuxScriptPath
    $code = $LASTEXITCODE
    if ($code -eq 0) { break }
    if ($code -eq 3 -and $reconfigs -lt 2) {
        # In-distro script fixed /etc/wsl.conf; WSL must restart to boot systemd.
        $reconfigs++
        Write-WarnLine 'systemd config updated inside the distro. Shutting down WSL so it boots with systemd, then retrying...'
        & wsl.exe --shutdown
        Start-Sleep -Seconds 3
        if (Test-SystemdRunning) {
            Write-Ok 'systemd is now PID 1 after restart.'
            continue
        }
        Exit-With 1 'systemd still not PID 1 after wsl.conf fix + restart. Inside the distro, check /etc/wsl.conf contains a [boot] section with systemd=true, run `wsl --shutdown` from PowerShell, then re-run this script.'
    }
    Exit-With 1 "setup-docker-in-wsl.sh exited with code $code. See its output above; re-running this script is safe (all steps are idempotent)."
}

Write-Ok 'Docker restored inside WSL. Next steps (also printed by the in-distro script):'
Write-Host '  1. Open a new WSL shell (or run `newgrp docker`) so group membership applies.'
Write-Host '  2. In WSL, from the repo root:'
Write-Host '       export JARVIS_GATEWAY_TOKEN="$(python3 -c ''import secrets; print(secrets.token_urlsafe(32))'')"'
Write-Host '       docker compose --profile core up --build'
Write-Host '  3. From PowerShell, e.g.:  wsl -d Ubuntu-24.04 -- docker compose --profile core up --build'
Write-Host '  To reclaim the space again later:  wsl --unregister Ubuntu-24.04'
exit 0
