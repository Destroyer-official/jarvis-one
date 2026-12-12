# Verify Burp + AI-agent wiring. Run: powershell -ExecutionPolicy Bypass -File verify-burp.ps1
$ok = $true

# 1. Proxy 8080
try { $p = Test-NetConnection -ComputerName 127.0.0.1 -Port 8080 -WarningAction SilentlyContinue; Write-Output "proxy 8080: $($p.TcpTestSucceeded)"; if (-not $p.TcpTestSucceeded) { $ok = $false } }
catch { Write-Output "proxy 8080: False"; $ok = $false }

# 2. MCP 9876 SSE
try {
  $r = curl.exe -i --max-time 4 http://127.0.0.1:9876/sse 2>&1 | Out-String
  $sse = $r -match 'text/event-stream'
  Write-Output "mcp 9876 sse: $sse"
  if (-not $sse) { $ok = $false }
} catch { Write-Output "mcp 9876 sse: False"; $ok = $false }

# 3. Configs present
@('opencode.json','.vscode\mcp.json','.agents\mcp_config.json','.gemini\settings.json','.mcp.json','codex-mcp.toml','AGENTS.md','SKILL.md','Custom-AI-Agent-full-1.0.0.jar') | ForEach-Object {
  $exists = Test-Path -LiteralPath (Join-Path $PSScriptRoot $_)
  Write-Output "$_ : $exists"
  if (-not $exists) { $ok = $false }
}

# 4. supergateway
try { npx -y supergateway --help 2>&1 | Select-Object -First 1 | Out-Null; Write-Output "supergateway: True" }
catch { Write-Output "supergateway: False"; $ok = $false }

if ($ok) { Write-Output "READY: all green" } else { Write-Output "NOT READY: start Burp, load Custom-AI-Agent-full-1.0.0.jar, enable MCP on 127.0.0.1:9876" }
