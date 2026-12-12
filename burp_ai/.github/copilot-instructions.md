# GitHub Copilot Instructions: Burp Suite MCP

When operating in this workspace, you have access to Burp Suite via the MCP server `burp-ai-agent` defined in `.vscode/mcp.json`.

## Guidelines
- Use MCP tools to inspect proxy traffic (`proxy_http_history`), examine parameters (`params_extract`), and check reflected input (`find_reflected`).
- Always ensure targets are in-scope using `scope_check`.
- Favor passive security analysis before proposing active payload testing.
- Format vulnerability reports with Severity, Affected Endpoint, Proof of Concept, and Remediation.
