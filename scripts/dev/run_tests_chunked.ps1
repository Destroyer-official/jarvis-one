<#
.SYNOPSIS
    Runs the pytest suite in chunks, each in its own process with a unique
    --basetemp, retrying a natively-crashed chunk exactly once.

.DESCRIPTION
    Full single-process pytest runs intermittently die from native crashes
    (torch/safetensors embedder load, 0xC0000005) and parallel agents sharing
    the fixed artifacts\pytest-tmp basetemp from pyproject.toml collide on
    locked chroma sqlite files. This script avoids both:

      * Chunks: unit-a-g, unit-h-o, unit-p-z (split on the first letter of
        test_*.py under tests\unit), then integration (tests\integration).
        Chunk membership is globbed at runtime, so new test files land in a
        chunk automatically. Files not matching test_<letter>* go to unit-p-z
        so nothing is silently dropped. tests\e2e is intentionally excluded.
      * Every attempt gets a unique basetemp:
        artifacts\pytest-tmp-chunk-<guid> (never the shared pyproject one).
      * PYTHONPATH=<repo>\src and PYTHONIOENCODING=utf-8 are set for the
        child processes (previous values restored on exit).
      * Native crash exit codes (-1073741819 / 3221225477 = 0xC0000005,
        -1073740791 = 0xC0000409) retry that chunk exactly once in a fresh
        process with a fresh basetemp. Ordinary test failures are NOT retried.
      * Output is teed to artifacts\test-chunks\<chunk>.attempt<N>.log.
      * artifacts\test-chunks\summary.json is (re)written before each chunk,
        after each attempt, and after each chunk, so an interrupted run
        (Ctrl-C / harness restart) still leaves an accurate partial summary.

    Exit code: 0 = every selected chunk passed, 1 = some chunk ultimately
    failed or crashed (or the run errored), 2 = -ChunkFilter matched nothing.

.PARAMETER ChunkFilter
    Select a subset instead of the full suite. Accepted forms, in order:
      1. Exact chunk name: unit-a-g | unit-h-o | unit-p-z | integration
      2. Wildcard against chunk names:  unit-*
      3. A single test file (exact basename, bare stem, or unique substring):
         test_paths.py | test_paths | paths
    Ambiguous single-file matches and no-match both exit 2.

.PARAMETER Python
    Python executable / command to run pytest with. Default: python (PATH).

.PARAMETER KeepBaseTemp
    Keep the per-attempt artifacts\pytest-tmp-chunk-<guid> directories.
    By default they are deleted after each attempt (paths are still recorded
    in summary.json and in the per-chunk logs).

.EXAMPLE
    .\scripts\dev\run_tests_chunked.ps1
    Full suite, chunked. Roughly: a-g, h-o, p-z, integration.

.EXAMPLE
    .\scripts\dev\run_tests_chunked.ps1 -ChunkFilter test_paths.py
    Smoke-check the mechanics on one small file.

.EXAMPLE
    .\scripts\dev\run_tests_chunked.ps1 -ChunkFilter unit-p-z -KeepBaseTemp
    One chunk, basetemps retained for inspection.
#>

[CmdletBinding()]
param(
    [string]$ChunkFilter = '',
    [string]$Python = 'python',
    [switch]$KeepBaseTemp
)

# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

$RepoRoot   = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$SrcPath    = Join-Path $RepoRoot 'src'
$LogDir     = Join-Path $RepoRoot 'artifacts\test-chunks'
$SummaryPath = Join-Path $LogDir 'summary.json'

# 0xC0000005 (access violation, signed + unsigned forms) and 0xC0000409
# (stack buffer overrun). Compared against the final attempt's exit code.
$CrashExitCodes = @(-1073741819, 3221225477, -1073740791)

$null = New-Item -ItemType Directory -Force -Path $LogDir

function ConvertTo-RelativePath {
    param([string]$Path)
    if ($Path.StartsWith($RepoRoot)) {
        return $Path.Substring($RepoRoot.Length).TrimStart('\', '/') -replace '\\', '/'
    }
    return $Path
}

function Get-SummaryCounts {
    # Zeroed counts object; also used for the grand totals in summary.json.
    return [pscustomobject][ordered]@{
        passed     = 0
        failed     = 0
        skipped    = 0
        errors     = 0
        xfailed    = 0
        xpassed    = 0
        deselected = 0
    }
}

function Parse-PytestSummary {
    # Parse the pytest -q final line, e.g.
    #   "1 failed, 4 passed, 2 skipped in 3.21s"  /  "2 passed in 0.13s"
    # Returns @{ Counts = <counts object>|$null; Raw = <line>|$null }.
    param([string[]]$Lines)

    $counts = $null
    $raw = $null
    foreach ($line in $Lines) {
        if ($line -match '\bin\s+[\d.]+s\b' -and
            $line -match '\d+\s+(passed|failed|skipped|errors?|xfailed|xpassed|deselected)\b') {
            $parsed = Get-SummaryCounts
            foreach ($m in [regex]::Matches($line, '(\d+)\s+(passed|failed|skipped|errors?|xfailed|xpassed|deselected)\b')) {
                $key = $m.Groups[2].Value
                if ($key -eq 'error') { $key = 'errors' }
                $parsed.$key = [int]$m.Groups[1].Value
            }
            $counts = $parsed
            $raw = $line.Trim()
        }
        elseif ($line -match 'no tests ran') {
            $counts = Get-SummaryCounts
            $raw = $line.Trim()
        }
    }
    return @{ Counts = $counts; Raw = $raw }
}

function Write-Summary {
    param($State)
    # Totals are recomputed from finished/running chunk entries each time,
    # so the file on disk is complete and consistent after every chunk.
    $totals = Get-SummaryCounts
    foreach ($chunk in $State.chunks) {
        if ($null -ne $chunk.summary) {
            foreach ($prop in $totals.PSObject.Properties.Name) {
                $totals.$prop += [int]$chunk.summary.$prop
            }
        }
    }
    $State.totals = $totals
    ($State | ConvertTo-Json -Depth 8) | Set-Content -Path $SummaryPath -Encoding UTF8
}

function Get-ChunkDefinitions {
    # Globbed at runtime; nothing is hard-coded per file.
    $unitDir = Join-Path $RepoRoot 'tests\unit'
    $integrationDir = Join-Path $RepoRoot 'tests\integration'

    $buckets = @{ 'unit-a-g' = @(); 'unit-h-o' = @(); 'unit-p-z' = @() }
    $unitFiles = @(Get-ChildItem -Path $unitDir -Filter 'test_*.py' -File | Sort-Object Name)
    foreach ($file in $unitFiles) {
        $letter = ''
        if ($file.Name -match '^test_(.)') { $letter = $matches[1].ToLower() }
        if ($letter -ge 'a' -and $letter -le 'g') { $name = 'unit-a-g' }
        elseif ($letter -ge 'h' -and $letter -le 'o') { $name = 'unit-h-o' }
        else { $name = 'unit-p-z' }   # p-z plus anything unclassified
        $buckets[$name] += $file
    }

    $chunks = @()
    foreach ($name in @('unit-a-g', 'unit-h-o', 'unit-p-z')) {
        $chunks += [pscustomobject]@{
            Name  = $name
            Files = @($buckets[$name] | ForEach-Object { ConvertTo-RelativePath $_.FullName })
        }
    }
    $integrationFiles = @(Get-ChildItem -Path $integrationDir -Filter 'test_*.py' -File -ErrorAction SilentlyContinue | Sort-Object Name)
    $chunks += [pscustomobject]@{
        Name  = 'integration'
        Files = @($integrationFiles | ForEach-Object { ConvertTo-RelativePath $_.FullName })
    }
    return $chunks
}

function Resolve-SelectedChunks {
    param($AllChunks, [string]$Filter)

    if ([string]::IsNullOrWhiteSpace($Filter)) {
        return @($AllChunks | Where-Object { $_.Files.Count -gt 0 })
    }

    # 1. Exact chunk name, then 2. wildcard against chunk names.
    $byName = @($AllChunks | Where-Object { $_.Name -eq $Filter })
    if ($byName.Count -eq 0) {
        $byName = @($AllChunks | Where-Object { $_.Name -like $Filter })
    }
    if ($byName.Count -gt 0) { return @($byName | Where-Object { $_.Files.Count -gt 0 }) }

    # 3. Single test file: exact basename, stem, or unique substring.
    $allFiles = @($AllChunks | ForEach-Object { $_.Files })
    $byFile = @($allFiles | Where-Object {
        $base = [System.IO.Path]::GetFileName($_)
        $stem = [System.IO.Path]::GetFileNameWithoutExtension($_)
        ($base -eq $Filter) -or ($stem -eq $Filter) -or ($_ -like "*$Filter*")
    } | Sort-Object -Unique)
    if ($byFile.Count -eq 1) {
        $stem = [System.IO.Path]::GetFileNameWithoutExtension($byFile[0])
        return @([pscustomobject]@{ Name = "single-$stem"; Files = $byFile })
    }
    if ($byFile.Count -gt 1) {
        throw "ChunkFilter '$Filter' is ambiguous; it matches $($byFile.Count) test files: $($byFile -join ', '). Use an exact basename."
    }
    throw "ChunkFilter '$Filter' matched no chunk (unit-a-g, unit-h-o, unit-p-z, integration) and no test file."
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

$state = [pscustomobject][ordered]@{
    runId       = [guid]::NewGuid().ToString('N')
    startedAt   = (Get-Date).ToString('o')
    finishedAt  = $null
    repoRoot    = $RepoRoot
    chunkFilter = $ChunkFilter
    python      = $Python
    keepBaseTemp = [bool]$KeepBaseTemp
    crashExitCodes = $CrashExitCodes
    chunks      = @()
    totals      = Get-SummaryCounts
    exitCode    = $null
    error       = $null
}

$oldLocation = (Get-Location).Path
$oldPythonPath = $env:PYTHONPATH
$oldPythonIoEncoding = $env:PYTHONIOENCODING
$finalExitCode = 1

try {
    Set-Location $RepoRoot

    # Fresh child-process environment; restored in finally.
    if ([string]::IsNullOrEmpty($oldPythonPath)) {
        $env:PYTHONPATH = $SrcPath
    }
    elseif ($oldPythonPath -notlike "*$SrcPath*") {
        $env:PYTHONPATH = "$SrcPath;$oldPythonPath"
    }
    else {
        $env:PYTHONPATH = $oldPythonPath
    }
    $env:PYTHONIOENCODING = 'utf-8'

    $allChunks = @(Get-ChunkDefinitions)
    foreach ($chunk in $allChunks) {
        if ($chunk.Files.Count -eq 0) {
            Write-Warning "Chunk '$($chunk.Name)' has no test files; skipping."
        }
    }

    try {
        $selectedChunks = @(Resolve-SelectedChunks -AllChunks $allChunks -Filter $ChunkFilter)
    }
    catch {
        $state.error = $_.Exception.Message
        $state.finishedAt = (Get-Date).ToString('o')
        $state.exitCode = 2
        Write-Summary -State $state
        Write-Host $_.Exception.Message -ForegroundColor Red
        $finalExitCode = 2
        $selectedChunks = @()
    }

    if ($selectedChunks.Count -eq 0 -and $finalExitCode -eq 1) {
        # Empty selection: filter matched only an empty chunk, or no test
        # files exist at all. Never let this fall through as a silent pass.
        if ([string]::IsNullOrWhiteSpace($ChunkFilter)) {
            $state.error = 'No test chunks selected: no test files found under tests\unit or tests\integration.'
        }
        else {
            $state.error = "ChunkFilter '$ChunkFilter' matched no chunk with test files."
        }
        $state.finishedAt = (Get-Date).ToString('o')
        $state.exitCode = 2
        Write-Summary -State $state
        Write-Host $state.error -ForegroundColor Red
        $finalExitCode = 2
    }

    # Incremental summary: exists (with running entries) even if killed mid-run.
    Write-Summary -State $state

    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'   # native stderr must not terminate the pipeline
    try {
        foreach ($chunk in $selectedChunks) {
            Write-Host ""
            Write-Host "=== Chunk: $($chunk.Name) ($($chunk.Files.Count) file(s)) ===" -ForegroundColor Cyan

            $entry = [pscustomobject][ordered]@{
                name         = $chunk.Name
                status       = 'running'
                files        = @($chunk.Files)
                fileCount    = $chunk.Files.Count
                attempts     = 0
                retried      = $false
                exitCodes    = @()
                basetemps    = @()
                logs         = @()
                summary      = $null
                summaryRaw   = $null
                durationSec  = 0
                startedAt    = (Get-Date).ToString('o')
                finishedAt   = $null
            }
            $state.chunks += $entry
            Write-Summary -State $state

            $finalCode = $null
            for ($attempt = 1; $attempt -le 2; $attempt++) {
                $entry.attempts = $attempt
                $baseTemp = Join-Path $RepoRoot ("artifacts\pytest-tmp-chunk-" + [guid]::NewGuid().ToString('N'))
                $logFile = Join-Path $LogDir "$($chunk.Name).attempt$attempt.log"
                $entry.basetemps += ConvertTo-RelativePath $baseTemp
                $entry.logs += ConvertTo-RelativePath $logFile

                Write-Host "[attempt $attempt] $Python -m pytest -q $($chunk.Files -join ' ') --basetemp=$baseTemp"
                $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
                $captured = @()
                & $Python -m pytest -q $chunk.Files "--basetemp=$baseTemp" -p no:cacheprovider 2>&1 |
                    Tee-Object -FilePath $logFile |
                    ForEach-Object {
                        $line = [string]$_
                        Write-Host $line
                        $captured += $line
                    }
                $stopwatch.Stop()
                $code = $LASTEXITCODE
                if ($null -eq $code) { $code = 1 }
                $finalCode = $code
                $entry.durationSec += [math]::Round($stopwatch.Elapsed.TotalSeconds, 3)
                $entry.exitCodes += $code

                $parsed = Parse-PytestSummary -Lines $captured
                if ($null -ne $parsed.Counts) {
                    $entry.summary = $parsed.Counts
                    $entry.summaryRaw = $parsed.Raw
                }
                Write-Summary -State $state

                if (-not $KeepBaseTemp) {
                    try {
                        if (Test-Path $baseTemp) { Remove-Item -Recurse -Force -Path $baseTemp }
                    }
                    catch {
                        Write-Warning "Could not delete basetemp '$baseTemp' (kept): $($_.Exception.Message)"
                    }
                }

                if ($CrashExitCodes -contains $code -and $attempt -eq 1) {
                    $entry.retried = $true
                    Write-Host "[attempt $attempt] Native crash (exit $code); retrying chunk '$($chunk.Name)' once with a fresh basetemp..." -ForegroundColor Yellow
                    Write-Summary -State $state
                    continue
                }
                break
            }

            if ($CrashExitCodes -contains $finalCode) {
                $entry.status = 'crashed'
            }
            elseif ($finalCode -eq 0) {
                $entry.status = 'passed'
            }
            else {
                $entry.status = 'failed'
            }
            $entry.finishedAt = (Get-Date).ToString('o')
            Write-Summary -State $state
            Write-Host "--- $($chunk.Name): $($entry.status) (attempts=$($entry.attempts), exit=$($entry.exitCodes -join ','), $($entry.summaryRaw)) ---"
        }
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }

    # Consolidated summary.
    Write-Host ""
    Write-Host "================ Test chunk summary ================" -ForegroundColor Cyan
    foreach ($chunk in $state.chunks) {
        $attemptsText = if ($chunk.retried) { "$($chunk.attempts) (retried after crash)" } else { "$($chunk.attempts)" }
        Write-Host ("{0,-22} {1,-8} attempts={2,-24} exit={3,-24} {4}" -f `
            $chunk.name, $chunk.status.ToUpper(), $attemptsText, ($chunk.exitCodes -join ','), $chunk.summaryRaw)
        Write-Host ("{0,-22} log: {1}" -f '', ($chunk.logs -join ', '))
    }
    $t = $state.totals
    Write-Host ("TOTAL: {0} passed, {1} failed, {2} skipped, {3} errors, {4} xfailed, {5} xpassed, {6} deselected" -f `
        $t.passed, $t.failed, $t.skipped, $t.errors, $t.xfailed, $t.xpassed, $t.deselected)
    Write-Host "Summary JSON: $(ConvertTo-RelativePath $SummaryPath)"

    $state.finishedAt = (Get-Date).ToString('o')
    if ($finalExitCode -eq 2) {
        # Bad -ChunkFilter / empty selection already recorded above; an empty
        # chunk list must not be recomputed into a spurious pass here.
        $state.exitCode = 2
    }
    else {
        $anyNotPassed = @($state.chunks | Where-Object { $_.status -ne 'passed' }).Count -gt 0
        $state.exitCode = if ($anyNotPassed) { 1 } else { 0 }
        $finalExitCode = $state.exitCode
    }
    Write-Summary -State $state
}
catch {
    $state.error = $_.Exception.Message
    $state.finishedAt = (Get-Date).ToString('o')
    $state.exitCode = 1
    try { Write-Summary -State $state } catch { Write-Warning "Could not write summary.json: $($_.Exception.Message)" }
    Write-Host "run_tests_chunked failed: $($_.Exception.Message)" -ForegroundColor Red
    $finalExitCode = 1
}
finally {
    $env:PYTHONPATH = $oldPythonPath
    $env:PYTHONIOENCODING = $oldPythonIoEncoding
    Set-Location $oldLocation
}

exit $finalExitCode
