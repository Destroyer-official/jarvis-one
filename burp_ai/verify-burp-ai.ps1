# =====================================================================
# Burp AI Agent - Universal Health Check & Diagnostic Script
# =====================================================================

$ErrorActionPreference = "Continue"

Write-Host ""
Write-Host "=====================================================================" -ForegroundColor Cyan
Write-Host "         Burp AI Agent - Free AI Model Environment Verification       " -ForegroundColor Yellow
Write-Host "=====================================================================" -ForegroundColor Cyan
Write-Host ""

$workspace = $PSScriptRoot
if (-not $workspace) { $workspace = Get-Location }

# 1. Check Node.js and npx
Write-Host "[1/6] Checking Node.js & npx..." -ForegroundColor Cyan
$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
$npxCmd = Get-Command npx -ErrorAction SilentlyContinue

if ($nodeCmd -and $npxCmd) {
    $nodeVer = & node -v
    Write-Host "  [+] Node.js found: $($nodeCmd.Source) ($nodeVer)" -ForegroundColor Green
    Write-Host "  [+] npx found: $($npxCmd.Source)" -ForegroundColor Green
} else {
    Write-Host "  [-] Node.js or npx is missing! Install Node.js from https://nodejs.org/" -ForegroundColor Red
}

# 2. Check Java
Write-Host "`n[2/6] Checking Java Runtime..." -ForegroundColor Cyan
$javaCmd = Get-Command java -ErrorAction SilentlyContinue
if ($javaCmd) {
    $javaVer = & java -version 2>&1 | Select-Object -First 1
    Write-Host "  [+] Java found: $($javaCmd.Source) ($javaVer)" -ForegroundColor Green
} else {
    Write-Host "  [-] Java is missing or not in PATH. Required to run Burp Suite." -ForegroundColor Red
}

# 3. Check Extension JAR & Integrity
Write-Host "`n[3/6] Checking Custom AI Agent Extension JAR..." -ForegroundColor Cyan
$jarFile = Join-Path $workspace "Custom-AI-Agent-full-1.0.0.jar"
$shaFile = Join-Path $workspace "Custom-AI-Agent-full-1.0.0.jar.sha256"

if (Test-Path $jarFile) {
    $fileSizeMB = [math]::Round(((Get-Item $jarFile).Length / 1MB), 2)
    Write-Host "  [+] JAR file present: Custom-AI-Agent-full-1.0.0.jar ($fileSizeMB MB)" -ForegroundColor Green
    
    if (Test-Path $shaFile) {
        $expectedHash = ((Get-Content $shaFile | Select-Object -First 1) -split '\s+')[0].Trim().ToLower()
        $actualHash = (Get-FileHash -Path $jarFile -Algorithm SHA256).Hash.ToLower()
        
        if ($expectedHash -eq $actualHash) {
            Write-Host "  [+] SHA256 integrity verified ($actualHash)" -ForegroundColor Green
        } else {
            Write-Host "  [!] Warning: Checksum mismatch!" -ForegroundColor Red
            Write-Host "      Expected: $expectedHash" -ForegroundColor Yellow
            Write-Host "      Actual:   $actualHash" -ForegroundColor Yellow
        }
    } else {
        Write-Host "  [!] Checksum file missing." -ForegroundColor Yellow
    }
} else {
    Write-Host "  [-] Custom-AI-Agent-full-1.0.0.jar NOT found in workspace root!" -ForegroundColor Red
}

# 4. Check Burp Suite MCP SSE Endpoint
Write-Host "`n[4/6] Checking Burp Suite MCP Server (http://127.0.0.1:9876/sse)..." -ForegroundColor Cyan
$mcpReachable = $false
try {
    $tcpClient = New-Object System.Net.Sockets.TcpClient
    $asyncResult = $tcpClient.BeginConnect("127.0.0.1", 9876, $null, $null)
    $success = $asyncResult.AsyncWaitHandle.WaitOne(1500)
    
    if ($success -and $tcpClient.Connected) {
        $tcpClient.EndConnect($asyncResult)
        $tcpClient.Close()
        $mcpReachable = $true
        Write-Host "  [+] Burp MCP Server is ACTIVE and listening on port 9876!" -ForegroundColor Green
    } else {
        $tcpClient.Close()
    }
} catch {
    $mcpReachable = $false
}

if (-not $mcpReachable) {
    Write-Host "  [-] Burp MCP Server is NOT responding on 127.0.0.1:9876." -ForegroundColor Yellow
    Write-Host "      To enable it:" -ForegroundColor Yellow
    Write-Host "      1. Open Burp Suite Pro/Community." -ForegroundColor Gray
    Write-Host "      2. Go to: Extensions > Installed > Add > Java > select Custom-AI-Agent-full-1.0.0.jar" -ForegroundColor Gray
    Write-Host "      3. Go to: 'AI Agent' tab > Settings > MCP Server > Enable on 127.0.0.1:9876." -ForegroundColor Gray
}

# 5. Check Free Local Model Backends (Ollama / LM Studio)
Write-Host "`n[5/6] Checking Free Local AI Model Backends..." -ForegroundColor Cyan

# Ollama check
$ollamaDetected = $false
$ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
if ($ollamaCmd) {
    Write-Host "  [+] Ollama CLI is installed." -ForegroundColor Green
}

try {
    $ollamaReq = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -Method Get -TimeoutSec 2 -ErrorAction Stop
    if ($ollamaReq.models) {
        $ollamaDetected = $true
        $modelNames = ($ollamaReq.models | ForEach-Object { $_.name }) -join ", "
        Write-Host "  [+] Ollama service is RUNNING at http://localhost:11434!" -ForegroundColor Green
        Write-Host "      Installed models: $modelNames" -ForegroundColor Green
    }
} catch {
    # Ollama not running
}

# LM Studio check
$lmStudioDetected = $false
try {
    $lmReq = Invoke-RestMethod -Uri "http://localhost:1234/v1/models" -Method Get -TimeoutSec 2 -ErrorAction Stop
    if ($lmReq) {
        $lmStudioDetected = $true
        Write-Host "  [+] LM Studio local OpenAI-compatible server is RUNNING on http://localhost:1234!" -ForegroundColor Green
    }
} catch {
    # LM Studio not running
}

if (-not $ollamaDetected -and -not $lmStudioDetected) {
    Write-Host "  [!] No local AI backend currently active." -ForegroundColor Yellow
    Write-Host "      Recommended: Install Ollama (https://ollama.com) and run:" -ForegroundColor Gray
    Write-Host "      ollama pull qwen2.5-coder:7b  OR  ollama pull llama3.1:8b" -ForegroundColor Cyan
}

# 6. Check Agent Configurations
Write-Host "`n[6/6] Checking Agent Configuration Files..." -ForegroundColor Cyan

$configs = @(
    @{ Name = "Antigravity IDE (MCP)"; Path = ".agents\mcp_config.json" },
    @{ Name = "Antigravity IDE (Skill)"; Path = ".agents\skills\burp-scan\SKILL.md" },
    @{ Name = "Antigravity IDE (Rules)"; Path = ".agents\rules\burp_security.md" },
    @{ Name = "VS Code / Cline / Roo"; Path = ".vscode\mcp.json" },
    @{ Name = "GitHub Copilot (VS Code)"; Path = ".github\copilot-instructions.md" },
    @{ Name = "OpenCode"; Path = "opencode.json" },
    @{ Name = "Cursor IDE (MCP)"; Path = ".cursor\mcp.json" },
    @{ Name = "Cursor IDE (Rules)"; Path = ".cursorrules" },
    @{ Name = "Windsurf / Cascade"; Path = ".codeium\windsurf\mcp_config.json" },
    @{ Name = "Claude Code"; Path = ".mcp.json" },
    @{ Name = "Codex"; Path = "codex-mcp.toml" },
    @{ Name = "Gemini CLI"; Path = ".gemini\settings.json" }
)

foreach ($cfg in $configs) {
    $fullPath = Join-Path $workspace $cfg.Path
    if (Test-Path $fullPath) {
        Write-Host "  [+] $($cfg.Name): Ready ($($cfg.Path))" -ForegroundColor Green
    } else {
        Write-Host "  [-] $($cfg.Name): Missing ($($cfg.Path))" -ForegroundColor Red
    }
}

Write-Host "`n=====================================================================" -ForegroundColor Cyan
Write-Host "                      Verification Complete!                         " -ForegroundColor Yellow
Write-Host "=====================================================================" -ForegroundColor Cyan
Write-Host ""
