# Zero-Cost Security Research Guide: Running Free Open-Source AI with Burp Suite

This guide explains how to power Burp Suite and your AI agent using **100% free, locally hosted open-source models**. You do not need commercial API keys (OpenAI, Anthropic) or expensive vulnerability scanner licenses.

---

## 1. Why Free Open-Source Models Work for Security Research

Modern open-source reasoning and coding models excel at:
- **Passive HTTP Analysis**: Spotting authorization discrepancies, missing checks, and reflected input.
- **Pattern Matching**: Identifying serialized data, API route layouts, and sensitive data leakage.
- **Contextual Reasoning**: Comparing two similar HTTP requests (e.g. User A vs User B) to identify IDOR.
- **Triage Documentation**: Drafting comprehensive vulnerability reports with CVSS scores, remediation advice, and reproduction steps.

---

## 2. Top Recommended Free Models

| Model | Size / VRAM | Strengths | Ollama Pull Command |
|---|---|---|---|
| **Qwen 2.5 Coder** (7B / 14B) | ~5 GB / ~10 GB | Superior tool calling, JSON parsing, code auditing | `ollama pull qwen2.5-coder:7b` |
| **DeepSeek-R1** (8B / 14B) | ~6 GB / ~10 GB | Deep chain-of-thought reasoning for complex business logic | `ollama pull deepseek-r1:8b` |
| **Llama 3.1** (8B) | ~5.5 GB | Balanced instruction following, broad knowledge base | `ollama pull llama3.1:8b` |
| **Mistral / Devstral** (7B) | ~5 GB | Fast, low latency on laptops without dedicated GPUs | `ollama pull mistral:7b` |

*Note: For machines with 16 GB+ RAM or 8 GB+ VRAM, 7B/8B Q4_K_M quantized models run smoothly and produce high-quality results.*

---

## 3. Step-by-Step Setup: Ollama (Recommended)

### Step 1: Install Ollama
Download and run the installer for your OS:
- Windows / macOS / Linux: [https://ollama.com/download](https://ollama.com/download)

### Step 2: Download Your Preferred Model
Open your terminal (PowerShell or Bash) and run:
```bash
# Recommended default for coding and tool execution
ollama pull qwen2.5-coder:7b

# (Optional) For deep multi-step security reasoning
ollama pull deepseek-r1:8b
```

### Step 3: Start the Ollama Service
By default, Ollama runs in the background at `http://localhost:11434`.
Verify with:
```bash
curl http://localhost:11434/api/tags
```

---

## 4. Configuring Burp Suite's Built-in AI Agent with Ollama

The extension `Custom-AI-Agent-full-1.0.0.jar` includes a native AI tab that can connect directly to Ollama:

1. In Burp Suite, click the **AI Agent** tab.
2. Go to **Settings** > **Model Provider**.
3. Select **Ollama** (or Custom OpenAI Compatible).
   - **Base URL**: `http://localhost:11434/v1`
   - **Model**: `qwen2.5-coder:7b` (or `llama3.1:8b`)
   - **API Key**: `ollama` (any placeholder string)
4. Under **Privacy Settings**:
   - Select **STRICT** or **BALANCED** (automatically redacts cookies and authorization headers before sending data to models).
5. Enable **MCP Server**:
   - Host: `127.0.0.1`
   - Port: `9876`

---

## 5. Alternative Local Engine: LM Studio

If you prefer a desktop GUI with a built-in model browser:
1. Download [LM Studio](https://lmstudio.ai/).
2. Search and download `Qwen2.5-Coder-7B-Instruct-GGUF` or `DeepSeek-R1-Distill-Qwen-8B-GGUF`.
3. Go to the **Developer / Local Server** tab in LM Studio (`<->` icon).
4. Start the server on port `1234`.
5. Point your tools or extension to `http://localhost:1234/v1`.

---

## 6. Zero-Cost Agent Configurations

### Antigravity IDE
- Uses the configured MCP server in `.agents/mcp_config.json`.
- Automatically loads the scanning skill from `.agents/skills/burp-scan/SKILL.md`.
- Can run with free Gemini models or local models.

### OpenCode
- Uses `opencode.json`.
- Supports local Ollama models directly via OpenCode configuration:
  ```json
  {
    "model": "ollama/qwen2.5-coder:7b"
  }
  ```

### VS Code with Cline or Roo Code
- Install the **Cline** or **Roo Code** extension in VS Code.
- In Settings > API Provider: Select **Ollama**.
- Base URL: `http://localhost:11434`
- Model ID: `qwen2.5-coder:7b`
- Cline automatically reads the MCP server defined in `.vscode/mcp.json`.

---

## 7. Performance Best Practices for Local Models

1. **Keep Prompts Focused**: Ask your agent to review a specific endpoint or single vulnerability class at a time (e.g. "Examine endpoints taking user_id for IDOR") rather than dumping entire site histories.
2. **Filter Out Static Assets**: Always ignore `.js`, `.css`, `.png`, `.svg` files when querying `proxy_http_history`.
3. **Use Deterministic MCP Tools First**: Let Burp extract parameters (`params_extract`) and reflections (`find_reflected`) so the local model receives clean, structured data.
