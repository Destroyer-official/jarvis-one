#Requires -Version 5.1
<#
.SYNOPSIS
Idempotently install Pack A user-space tools (Scoop, WinGet, Everything.exe) without elevation.

.DESCRIPTION
Checks and installs (non-elevated, user-space only):
  1. Scoop (https://get.scoop.sh)
  2. WinGet (Repair-WinGetPackageManager or official Microsoft AppInstaller msixbundle)
  3. Everything (Everything.exe via Scoop extras/everything or WinGet voidtools.Everything)

Never bypasses UAC, admin prompts, or Store policies. Prints honest [OK]/[WARN]/[FAIL]
status lines and verifies final availability with Get-Command scoop, winget, Everything.
#>
param(
    [switch]$SkipEverything,
    [switch]$Strict
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

function Sanitize-ProcessEnvPathVar {
    param([string]$Name)
    $val = [Environment]::GetEnvironmentVariable($Name, 'Process')
    if (-not $val) { return }
    $valid = @($val -split ';' | Where-Object { $_ -and (Test-Path $_) })
    if ($valid.Count -gt 0) {
        [Environment]::SetEnvironmentVariable($Name, ($valid -join ';'), 'Process')
    } else {
        [Environment]::SetEnvironmentVariable($Name, $null, 'Process')
    }
}

function Write-Status {
    param([string]$Tag, [string]$Message)
    Write-Output "[$Tag] $Message"
}

function Refresh-UserPath {
    $scoopShims = Join-Path $env:USERPROFILE 'scoop\shims'
    $winApps = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
    foreach ($dir in @($scoopShims, $winApps)) {
        if ((Test-Path $dir) -and (-not ($env:PATH -split ';' | Where-Object { $_ -ieq $dir }))) {
            $env:PATH = "$dir;$env:PATH"
        }
    }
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
        if ($p -and (Test-Path $p)) {
            return $p
        }
    }
    $wingetPkgRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path $wingetPkgRoot) {
        $found = Get-ChildItem -Path $wingetPkgRoot -Filter 'Everything.exe' -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

Refresh-UserPath

$results = [ordered]@{
    scoop      = @{ available = $false; path = $null; detail = '' }
    winget     = @{ available = $false; path = $null; detail = '' }
    everything = @{ available = $false; path = $null; detail = '' }
}

# ── 1. Scoop (user-space, non-elevated) ─────────────────────────────────────
Write-Output '=== 1/3 Scoop ==='
$scoopCmd = Get-Command scoop -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $scoopCmd -and (Test-Path (Join-Path $env:USERPROFILE 'scoop\shims\scoop.cmd'))) {
    Refresh-UserPath
    $scoopCmd = Get-Command scoop -ErrorAction SilentlyContinue | Select-Object -First 1
}

if ($scoopCmd) {
    Write-Status 'OK' "Scoop already installed: $($scoopCmd.Source)"
    $results.scoop = @{ available = $true; path = $scoopCmd.Source; detail = 'already installed' }
} else {
    try {
        $curPolicy = Get-ExecutionPolicy -Scope CurrentUser -ErrorAction SilentlyContinue
        if ($curPolicy -in @('Restricted', 'AllSigned', 'Undefined')) {
            Write-Status 'INFO' "Setting ExecutionPolicy CurrentUser to RemoteSigned (was $curPolicy)"
            Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser -Force -ErrorAction Stop
        }
        Write-Status 'INFO' 'Installing Scoop from https://get.scoop.sh (user-space)...'
        # Prevent PowerShell Add-Type failures caused by stale LIB/INCLUDE dirs on dev machines.
        Sanitize-ProcessEnvPathVar -Name 'LIB'
        Sanitize-ProcessEnvPathVar -Name 'INCLUDE'
        $installer = Invoke-RestMethod -Uri 'https://get.scoop.sh' -UseBasicParsing -ErrorAction Stop
        $scoopAppDir = Join-Path $env:USERPROFILE 'scoop\apps\scoop\current'
        if ((Test-Path $scoopAppDir) -and (Test-Path (Join-Path $env:USERPROFILE 'scoop\shims\scoop.cmd'))) {
            Write-Status 'INFO' 'Existing partial Scoop installation detected; verifying shim...'
            Refresh-UserPath
        } else {
            Invoke-Expression $installer
            Refresh-UserPath
        }
        $scoopCmd = Get-Command scoop -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($scoopCmd) {
            Write-Status 'OK' "Scoop installed: $($scoopCmd.Source)"
            $results.scoop = @{ available = $true; path = $scoopCmd.Source; detail = 'installed' }
        } else {
            Write-Status 'FAIL' 'Scoop installer completed but scoop command was not found on PATH.'
            $results.scoop = @{ available = $false; path = $null; detail = 'not found after install' }
        }
    } catch {
        Write-Status 'FAIL' "Scoop install failed: $($_.Exception.Message)"
        $results.scoop = @{ available = $false; path = $null; detail = $_.Exception.Message }
    }
}

# ── 2. WinGet (non-elevated) ────────────────────────────────────────────────
Write-Output '=== 2/3 WinGet ==='
$wingetCmd = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $wingetCmd -and (Test-Path (Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\winget.exe'))) {
    Refresh-UserPath
    $wingetCmd = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1
}

if ($wingetCmd) {
    $ver = (& $wingetCmd.Source --version 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -eq 0 -and $ver) {
        Write-Status 'OK' "WinGet already available: $($wingetCmd.Source) ($ver)"
        $results.winget = @{ available = $true; path = $wingetCmd.Source; detail = $ver }
    } else {
        Write-Status 'WARN' "WinGet stub found at $($wingetCmd.Source) but failed to run: $ver"
        $wingetCmd = $null
    }
}

if (-not $wingetCmd) {
    $wingetErr = @()
    # Attempt 2a: If Microsoft.DesktopAppInstaller is already installed, re-register its manifest (non-elevated)
    # so the WindowsApps\winget.exe execution alias is recreated.
    $existingPkg = Get-AppxPackage -Name 'Microsoft.DesktopAppInstaller' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($existingPkg -and $existingPkg.InstallLocation) {
        $manifest = Join-Path $existingPkg.InstallLocation 'AppxManifest.xml'
        if (Test-Path $manifest) {
            try {
                Write-Status 'INFO' "Re-registering existing AppInstaller $($existingPkg.Version) manifest for current user..."
                Add-AppxPackage -Register $manifest -DisableDevelopmentMode -ErrorAction Stop
                Refresh-UserPath
                $wingetCmd = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1
                if (-not $wingetCmd) {
                    $directWinget = Join-Path $existingPkg.InstallLocation 'winget.exe'
                    if (Test-Path $directWinget) {
                        $verTest = (& $directWinget --version 2>&1 | Out-String).Trim()
                        if ($LASTEXITCODE -eq 0 -and $verTest) {
                            $wingetCmd = [PSCustomObject]@{ Source = $directWinget; Name = 'winget.exe'; Version = $verTest }
                        }
                    }
                }
            } catch {
                $wingetErr += "Register existing AppInstaller $($existingPkg.Version): $($_.Exception.Message)"
            }
        }
    }

    # Attempt 2b: Official Repair-WinGetPackageManager if module is present
    if (-not $wingetCmd -and (Get-Command Repair-WinGetPackageManager -ErrorAction SilentlyContinue)) {
        try {
            Write-Status 'INFO' 'Running Repair-WinGetPackageManager...'
            Repair-WinGetPackageManager -AllUsers:$false -Force -Latest -ErrorAction Stop
            Refresh-UserPath
            $wingetCmd = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1
        } catch {
            $wingetErr += "Repair-WinGetPackageManager: $($_.Exception.Message)"
        }
    } elseif (-not $wingetCmd) {
        $wingetErr += 'Repair-WinGetPackageManager cmdlet not installed'
    }

    # Attempt 2c: Official Microsoft AppInstaller release bundle (user-scope Add-AppxPackage)
    if (-not $wingetCmd -and -not $existingPkg) {
        $tmpDir = Join-Path $env:TEMP 'jarvis_pack_a_winget'
        try {
            New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
            $bundlePath = Join-Path $tmpDir 'Microsoft.DesktopAppInstaller_8wekyb3d8bbwe.msixbundle'
            Write-Status 'INFO' 'Downloading official WinGet bundle from https://aka.ms/getwinget ...'
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
                & curl.exe -fL --silent --show-error -o $bundlePath 'https://aka.ms/getwinget'
                if ($LASTEXITCODE -ne 0) { throw "curl.exe failed with exit $LASTEXITCODE" }
            } else {
                Invoke-WebRequest -Uri 'https://aka.ms/getwinget' -OutFile $bundlePath -UseBasicParsing -ErrorAction Stop
            }
            Write-Status 'INFO' 'Registering AppInstaller bundle for current user (non-elevated)...'
            Add-AppxPackage -Path $bundlePath -ErrorAction Stop
            Refresh-UserPath
            $wingetCmd = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1
        } catch {
            $wingetErr += "AppInstaller bundle: $($_.Exception.Message)"
        } finally {
            Remove-Item -Path $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if ($wingetCmd) {
        $ver = (& $wingetCmd.Source --version 2>&1 | Out-String).Trim()
        if ($LASTEXITCODE -eq 0 -and $ver) {
            Write-Status 'OK' "WinGet installed: $($wingetCmd.Source) ($ver)"
            $results.winget = @{ available = $true; path = $wingetCmd.Source; detail = $ver }
        } else {
            $detail = "winget binary found but unusable: $ver | " + ($wingetErr -join '; ')
            Write-Status 'FAIL' $detail
            $results.winget = @{ available = $false; path = $wingetCmd.Source; detail = $detail }
        }
    } else {
        $detail = $wingetErr -join '; '
        Write-Status 'FAIL' "WinGet unavailable (non-elevated): $detail"
        Write-Status 'WARN' 'If Microsoft Store / AppInstaller dependencies (VCLibs, UI.Xaml) are missing, install App Installer from Microsoft Store manually.'
        $results.winget = @{ available = $false; path = $null; detail = $detail }
    }
}

# ── 3. Everything (Everything.exe) ──────────────────────────────────────────
Write-Output '=== 3/3 Everything ==='
if ($SkipEverything) {
    Write-Status 'SKIP' 'Skipped Everything install (-SkipEverything).'
} else {
    $evPath = Find-EverythingExe
    if ($evPath) {
        Write-Status 'OK' "Everything already installed: $evPath"
        $results.everything = @{ available = $true; path = $evPath; detail = 'already installed' }
    } elseif ($results.scoop.available) {
        try {
            Write-Status 'INFO' 'Ensuring Scoop extras bucket (needs git if missing)...'
            $scoopExe = $results.scoop.path
            $gitCmd = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $gitCmd) {
                Write-Status 'INFO' 'git not found; attempting scoop install git first...'
                & $scoopExe install main/git 2>&1 | ForEach-Object { Write-Output "  $_" }
                Refresh-UserPath
            }
            $buckets = (& $scoopExe bucket list 2>&1 | Out-String)
            if ($buckets -notmatch '(?m)\bextras\b') {
                & $scoopExe bucket add extras 2>&1 | ForEach-Object { Write-Output "  $_" }
            }
            Write-Status 'INFO' 'Installing extras/everything via Scoop...'
            & $scoopExe install extras/everything 2>&1 | ForEach-Object { Write-Output "  $_" }
            Refresh-UserPath
            $evPath = Find-EverythingExe
            if ($evPath) {
                Write-Status 'OK' "Everything installed via Scoop: $evPath"
                $results.everything = @{ available = $true; path = $evPath; detail = 'installed via scoop' }
            } else {
                Write-Status 'WARN' 'Scoop extras/everything did not produce Everything.exe.'
            }
        } catch {
            Write-Status 'WARN' "Scoop Everything install failed: $($_.Exception.Message)"
        }
    }

    if (-not $results.everything.available -and $results.winget.available) {
        try {
            Write-Status 'INFO' 'Installing voidtools.Everything via WinGet (user scope)...'
            & $results.winget.path install --id voidtools.Everything --exact --scope user --silent --accept-package-agreements --accept-source-agreements 2>&1 | ForEach-Object { Write-Output "  $_" }
            Refresh-UserPath
            $evPath = Find-EverythingExe
            if ($evPath) {
                Write-Status 'OK' "Everything installed via WinGet: $evPath"
                $results.everything = @{ available = $true; path = $evPath; detail = 'installed via winget' }
            }
        } catch {
            Write-Status 'WARN' "WinGet Everything install failed: $($_.Exception.Message)"
        }
    }

    if (-not $results.everything.available) {
        Write-Status 'FAIL' 'Everything.exe is not installed (no Scoop/WinGet source succeeded without elevation).'
        $results.everything = @{ available = $false; path = $null; detail = 'not installed' }
    }
}

# ── Summary ─────────────────────────────────────────────────────────────────
Write-Output '=== Verification (Get-Command scoop, winget, Everything) ==='
$cmds = Get-Command scoop, winget, Everything -ErrorAction SilentlyContinue
if ($cmds) {
    $cmds | Format-Table Name, Source, Version -AutoSize | Out-String | Write-Output
} else {
    Write-Output '(none found via Get-Command)'
}

$evFinal = Find-EverythingExe
if ($evFinal) {
    Write-Output "Everything.exe on disk: $evFinal"
} else {
    Write-Output 'Everything.exe on disk: (not found)'
}

Write-Output '=== Pack A Tool Summary ==='
foreach ($k in $results.Keys) {
    $r = $results[$k]
    $state = if ($r.available) { 'AVAILABLE' } else { 'MISSING' }
    Write-Output ("  {0,-12} {1,-10} {2} ({3})" -f $k, $state, ($r.path -as [string]), $r.detail)
}

if ($Strict -and ((-not $results.scoop.available) -or (-not $results.winget.available) -or ((-not $SkipEverything) -and (-not $results.everything.available)))) {
    exit 1
}
exit 0
