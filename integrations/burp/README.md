# Burp AI Agent — Universal Free-Agent Pack 🚀

> **Democratizing AI-powered security research and bug bounty hunting.**
> Drive Burp Suite using **100% free, open-source local models** (Ollama, LM Studio, Qwen 2.5 Coder, Llama 3.1, DeepSeek-R1) and your favorite free AI agent (Antigravity, OpenCode, VS Code / Cline, Cursor, Windsurf, Claude Code). No paid scanners or expensive token subscriptions required.

---

## 🎯 The Mission
Commercial vulnerability scanners and proprietary enterprise AI tools often cost thousands of dollars per seat, locking out independent security researchers, students, and bug bounty hunters. 

However, modern open-source models (like Qwen 2.5 Coder and DeepSeek-R1) are exceptionally capable of:
- Inspecting HTTP traffic and discovering hidden attack surfaces.
- Tracing authorization and session flaws (IDOR, Broken Access Control, CSRF).
- Analyzing input reflection and context boundaries.
- Generating submission-ready bug bounty reports (Bugcrowd, HackerOne).

This repository provides the universal bridge and configuration pack to connect **any AI agent** directly to **Burp Suite** via the Model Context Protocol (MCP).

---

## 🏗️ Architecture

```
┌────────────────────────────────────────────────────────────────────────┐
│                      YOUR FAVORITE AI AGENT                            │
│  Antigravity IDE │ OpenCode │ VS Code (Cline/Roo) │ Cursor │ Windsurf │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ stdio / SSE (Model Context Protocol)
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                MCP BRIDGE (supergateway / native SSE)                  │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ HTTP SSE (http://127.0.0.1:9876/sse)
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                   BURP SUITE (Community or Pro)                        │
│          Loaded with: Custom-AI-Agent-full-1.0.0.jar                   │
│                                                                        │
│   [Proxy History]  [Site Map]  [Params/Reflect]  [Repeater]  [Issues]  │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ (Optional) Local Inference
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                     FREE LOCAL AI ENGINE                               │
│       Ollama (http://localhost:11434)  │  LM Studio (Port 1234)        │
│          Models: Qwen 2.5 Coder, DeepSeek-R1, Llama 3.1                │
└────────────────────────────────────────────────────────────────────────┘
```

---

## ⚡ Quick Start (3 Steps)

### Step 1: Verify Your Environment
Run the automated diagnostic script to verify dependencies:

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File .\verify-burp-ai.ps1
```

**Linux / macOS:**
```bash
chmod +x ./verify-burp-ai.sh
./verify-burp-ai.sh
```

---

### Step 2: Load Extension in Burp Suite
1. Launch Burp Suite (Community or Professional).
2. Go to **Extensions** > **Installed** > **Add**.
3. Extension Type: **Java**.
4. Extension File: Select [`Custom-AI-Agent-full-1.0.0.jar`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/Custom-AI-Agent-full-1.0.0.jar) in this folder.
5. Open the newly added **AI Agent** tab:
   - Go to **Settings** > **MCP Server**.
   - Enable the server on `127.0.0.1:9876`.
   - Under **Privacy Settings**, select **STRICT** or **BALANCED** (automatically redacts sensitive cookies and authorization tokens).

---

### Step 3: Run with Free Local AI (Ollama)
Install [Ollama](https://ollama.com) and pull your model:
```bash
ollama pull qwen2.5-coder:7b
```
*(For complete setup details, see [FREE_MODELS_GUIDE.md](file:///c:/Users/shant/OneDrive/Documents/burp_ai/FREE_MODELS_GUIDE.md))*

---

## 🔌 Universal Agent Setup Matrix

All agent configurations are pre-wired in this workspace:

| Agent / Environment | Pre-configured File | Verification Command / Step |
|---|---|---|
| **Antigravity IDE** | [`.agents/mcp_config.json`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.agents/mcp_config.json)<br>[`.agents/skills/burp-scan/SKILL.md`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.agents/skills/burp-scan/SKILL.md) | Refresh MCP panel in Antigravity or ask to query Burp history |
| **VS Code (Cline / Roo Code)** | [`.vscode/mcp.json`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.vscode/mcp.json) | Auto-discovered in Cline / Roo MCP server list |
| **VS Code (GitHub Copilot)** | [`.github/copilot-instructions.md`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.github/copilot-instructions.md) | Enabled automatically for workspace chats |
| **OpenCode** | [`opencode.json`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/opencode.json) | `opencode` automatically attaches `burp-ai-agent` |
| **Cursor IDE** | [`.cursor/mcp.json`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.cursor/mcp.json)<br>[`.cursorrules`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.cursorrules) | Cursor Settings > MCP > Refresh |
| **Windsurf / Cascade** | [`.codeium/windsurf/mcp_config.json`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.codeium/windsurf/mcp_config.json)<br>[`.windsurfrules`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.windsurfrules) | Auto-loaded by Cascade |
| **Claude Code** | [`.mcp.json`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.mcp.json)<br>[`CLAUDE.md`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/CLAUDE.md) | Run `claude mcp list` |
| **Gemini CLI** | [`.gemini/settings.json`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/.gemini/settings.json) | Run `gemini /mcp list` |
| **Codex** | [`codex-mcp.toml`](file:///c:/Users/shant/OneDrive/Documents/burp_ai/codex-mcp.toml) | Append snippet to `~/.codex/config.toml` |

---

## 🛡️ Key Available MCP Tools

- **Passive Analysis**:
  - `scope_check`: Validate target authorization before testing.
  - `proxy_http_history` & `proxy_http_history_regex`: Query traffic intercepted by Burp Proxy.
  - `site_map` & `site_map_regex`: Inspect discovered tree of URLs and parameters.
  - `params_extract`: Parse and extract GET/POST/JSON parameters.
  - `find_reflected`: Discover reflected values in response bodies.
  - `jwt_decode`: Inspect and parse JSON Web Tokens.
- **Active Testing (`[unsafe]` - Requires confirmation)**:
  - `http1_request` / `http2_request`: Send modified test requests through Burp.
  - `repeater_tab`: Spawn Repeater tabs with requests and payloads.
  - `intruder`: Send requests to Burp Intruder for custom fuzzing.
- **Reporting**:
  - `issue_create`: Log verified findings directly into Burp's Issue Tracker.

---

## 💡 Quick Prompts to Try First

Open your agent and try these starter prompts (more in [PROMPTS.md](file:///c:/Users/shant/OneDrive/Documents/burp_ai/PROMPTS.md)):

```
"From Burp proxy history, list all unique in-scope API endpoints and identify any taking numeric user IDs without authorization headers."
```

```
"Check proxy history for reflected parameters and report any cases where input is rendered inside HTML without sanitization."
```

```
"Draft a professional HackerOne bug report from request ID 42 including vulnerability description, reproduction steps, and remediation."
```

---

## 🔒 Safety & Responsible Disclosure

1. **Authorized Scope Only**: Never scan or test systems you do not own or do not have explicit, written authorization to assess.
2. **Passive First**: Start every assessment with passive traffic analysis.
3. **Approval for Active Requests**: Always keep Unsafe Mode off by default; review and approve any active requests sent by the model.
