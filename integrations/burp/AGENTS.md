# Burp AI Agent — Universal Free-Agent Pack

Mission: any capable free agent (OpenCode, VS Code Copilot/Cline/Roo, Antigravity, Gemini CLI, Claude Code, Codex) drives Burp Suite for authorized testing. No paid vuln scanner required.

## 1. Prerequisites (one time)
1. Start Burp Suite Pro.
2. Extensions > Installed > Add > Java > select `Custom-AI-Agent-full-1.0.0.jar` (v1.0.0, SHA256 verified).
3. AI Agent tab > Settings > MCP Server > Enable on `127.0.0.1:9876`, local-only (no Bearer unless you enable External Access).
4. Verify: `curl -i --max-time 3 http://127.0.0.1:9876/sse` shows `text/event-stream`.

## 2. Free backend (no API keys)
- Best free: Ollama — install, then `ollama serve` + `ollama pull llama3.1`. In AI Agent Settings pick Ollama backend.
- Alt free local: LM Studio (load model, start server).
- In-Burp AI tab > Privacy: START with STRICT or BALANCED. STRICT anonymizes hosts, redacts cookies/tokens.
- Scoped MCP Access: confine tools to in-scope hosts.

## 3. Per-agent wiring (configs already in this folder)
- OpenCode: `opencode.json` auto-loads `burp-ai-agent` via supergateway.
- VS Code (Copilot / Cline / Roo / any MCP extension): `.vscode/mcp.json` auto-discovered. Cline/Roo also accept same stdio entry.
- Antigravity IDE/CLI: copy `.agents/mcp_config.json` to workspace `.agents/mcp_config.json` (local) or merge into `~/.gemini/config/mcp_config.json` (global). Then `/mcp` panel > Refresh.
- Gemini CLI: `.gemini/settings.json` is read as workspace settings. Or merge into `~/.gemini/settings.json`. Verify with `/mcp list`.
- Claude Code: `.mcp.json` project file, or `claude mcp add -t sse burpsuite http://localhost:9876/`. Verify with `claude mcp list`.
- Codex: append `codex-mcp.toml` snippet to `~/.codex/config.toml`. Verify with `codex mcp list`.

All use the same transport: `npx -y supergateway --sse http://127.0.0.1:9876/sse` except Claude native SSE.

## 4. How to scan (SKILL.md)
Read `SKILL.md` (burp-scan skill): scope -> passive (`proxy_http_history`) -> active (`http1_request` with payloads) -> OOB (Collaborator) -> `issue_create` with severity/confidence + evidence. 62 vuln classes, 200+ payloads.

Starter prompts:
- `From Burp history, list endpoints with numeric IDs and missing Authorization — flag IDOR candidates, do not send active requests yet.`
- `Using Burp MCP, passively summarize auth/SSRF/logic-flaw signals from current proxy history.`
- `Write a vulnerability report from Burp evidence with reproduction, impact, remediation.`

## 5. Safety rules (mandatory)
- ONLY test systems, labs, staging, or domains you are explicitly authorized to test.
- Passive first. Active payloads (`[unsafe]` tools) ONLY with explicit user approval and in-scope target.
- Keep Unsafe Mode OFF unless you need it; approve each model-emitted tool call (read-only auto, rest confirm).
- If upgrading from 0.9.x, rotate MCP token + session cookies (upstream SEC-04 / PRIV-05 advisories, fixed in 1.0.0).
