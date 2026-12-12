# security_burp

**Purpose:** authorized security testing through Burp Suite's MCP bridge.
**Integration:** `integrations/burp/` (extension JAR + client configs).
**Status:** adapter is Phase 7; the current MCP client is a stub.
**Transport:** MCP over SSE at `http://127.0.0.1:9876/sse`.
**Planned tools:** `burp_*` (history, request, issue creation).

Safety requirements:

- authorized labs / owned systems only
- passive-first; unsafe tools require explicit approval
- scope allowlist enforced before every request
- cookies/tokens redacted from logs
- disabled by default
