# Claude Code: Burp AI Security Agent

This project equips Claude Code with Burp Suite integration via the Model Context Protocol (MCP).

## MCP Connection
- Configured in `.mcp.json` using SSE: `http://127.0.0.1:9876/sse`
- To verify in Claude Code: `claude mcp list`

## Primary Workflow
1. **Verify Scope**: Call `scope_check` on the target host before starting.
2. **Passive Review**: Query `proxy_http_history` with filters (ignore images, CSS, JS).
3. **Analyze Parameters**: Use `params_extract` and `find_reflected` to discover attack surface.
4. **Token Decoding**: Decode JWTs and session cookies using `jwt_decode`.
5. **Issue Creation**: When confirming a vulnerability, use `issue_create` to log directly into Burp Suite.

## Safety & Ethics
- Passive-first analysis. Do not execute active payloads without explicit user confirmation.
- Only test authorized targets and bug bounty scopes.
