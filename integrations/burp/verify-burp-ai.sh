#!/usr/bin/env bash
# =====================================================================
# Burp AI Agent - Universal Health Check & Diagnostic Script (Linux/macOS)
# =====================================================================

GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${CYAN}=====================================================================${NC}"
echo -e "${YELLOW}         Burp AI Agent - Free AI Model Environment Verification       ${NC}"
echo -e "${CYAN}=====================================================================${NC}"
echo ""

WORKSPACE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# 1. Node & npx
echo -e "${CYAN}[1/6] Checking Node.js & npx...${NC}"
if command -v node >/dev/null 2>&1 && command -v npx >/dev/null 2>&1; then
    echo -e "  ${GREEN}[+] Node.js found: $(node -v)${NC}"
    echo -e "  ${GREEN}[+] npx found: $(which npx)${NC}"
else
    echo -e "  ${RED}[-] Node.js or npx is missing! Install Node.js.${NC}"
fi

# 2. Java
echo -e "\n${CYAN}[2/6] Checking Java Runtime...${NC}"
if command -v java >/dev/null 2>&1; then
    echo -e "  ${GREEN}[+] Java found: $(java -version 2>&1 | head -n 1)${NC}"
else
    echo -e "  ${RED}[-] Java is missing or not in PATH.${NC}"
fi

# 3. Extension JAR
echo -e "\n${CYAN}[3/6] Checking Custom AI Agent Extension JAR...${NC}"
JAR_FILE="$WORKSPACE/Custom-AI-Agent-full-1.0.0.jar"
SHA_FILE="$WORKSPACE/Custom-AI-Agent-full-1.0.0.jar.sha256"

if [ -f "$JAR_FILE" ]; then
    echo -e "  ${GREEN}[+] JAR file present: Custom-AI-Agent-full-1.0.0.jar${NC}"
    if [ -f "$SHA_FILE" ]; then
        EXPECTED_HASH=$(awk '{print $1}' "$SHA_FILE" | tr '[:upper:]' '[:lower:]')
        if command -v sha256sum >/dev/null 2>&1; then
            ACTUAL_HASH=$(sha256sum "$JAR_FILE" | awk '{print $1}' | tr '[:upper:]' '[:lower:]')
        elif command -v shasum >/dev/null 2>&1; then
            ACTUAL_HASH=$(shasum -a 256 "$JAR_FILE" | awk '{print $1}' | tr '[:upper:]' '[:lower:]')
        fi
        if [ "$EXPECTED_HASH" = "$ACTUAL_HASH" ]; then
            echo -e "  ${GREEN}[+] SHA256 integrity verified ($ACTUAL_HASH)${NC}"
        else
            echo -e "  ${RED}[!] Warning: Checksum mismatch!${NC}"
        fi
    fi
else
    echo -e "  ${RED}[-] Custom-AI-Agent-full-1.0.0.jar NOT found!${NC}"
fi

# 4. Burp Suite MCP Endpoint
echo -e "\n${CYAN}[4/6] Checking Burp Suite MCP Server (http://127.0.0.1:9876/sse)...${NC}"
if curl -s -m 2 http://127.0.0.1:9876/sse >/dev/null 2>&1; then
    echo -e "  ${GREEN}[+] Burp MCP Server is ACTIVE on port 9876!${NC}"
else
    echo -e "  ${YELLOW}[-] Burp MCP Server is NOT responding on 127.0.0.1:9876.${NC}"
    echo -e "      To enable it:"
    echo -e "      1. In Burp Suite: Extensions > Installed > Add > select Custom-AI-Agent-full-1.0.0.jar"
    echo -e "      2. AI Agent tab > Settings > MCP Server > Enable on 127.0.0.1:9876."
fi

# 5. Local LLM Backend
echo -e "\n${CYAN}[5/6] Checking Free Local AI Model Backends...${NC}"
if curl -s -m 2 http://localhost:11434/api/tags >/dev/null 2>&1; then
    echo -e "  ${GREEN}[+] Ollama service is RUNNING on http://localhost:11434!${NC}"
elif curl -s -m 2 http://localhost:1234/v1/models >/dev/null 2>&1; then
    echo -e "  ${GREEN}[+] LM Studio server is RUNNING on http://localhost:1234!${NC}"
else
    echo -e "  ${YELLOW}[!] No local AI backend detected.${NC}"
    echo -e "      Install Ollama (https://ollama.com) and run: ollama pull qwen2.5-coder:7b"
fi

# 6. Configs
echo -e "\n${CYAN}[6/6] Checking Agent Configuration Files...${NC}"
configs=(
    ".agents/mcp_config.json"
    ".agents/skills/burp-scan/SKILL.md"
    ".agents/rules/burp_security.md"
    ".vscode/mcp.json"
    ".github/copilot-instructions.md"
    "opencode.json"
    ".cursor/mcp.json"
    ".cursorrules"
    ".codeium/windsurf/mcp_config.json"
    ".mcp.json"
    "codex-mcp.toml"
    ".gemini/settings.json"
)

for cfg in "${configs[@]}"; do
    if [ -f "$WORKSPACE/$cfg" ]; then
        echo -e "  ${GREEN}[+] $cfg: Ready${NC}"
    else
        echo -e "  ${RED}[-] $cfg: Missing${NC}"
    fi
done

echo -e "\n${CYAN}=====================================================================${NC}"
echo -e "${YELLOW}                      Verification Complete!                         ${NC}"
echo -e "${CYAN}=====================================================================${NC}"
