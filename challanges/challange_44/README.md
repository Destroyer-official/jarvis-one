# Challange 44 — Gateway & MCP Security Boundary Audit

Verifies live security contracts:
1. Unauthenticated `GET http://127.0.0.1:8765/mcp` returns `401` (fail-closed bearer auth).
2. Bad `Origin: https://evil.example` on `:8765/mcp` is rejected (`401`/`403` DNS-rebinding defense).
3. Unauthenticated `POST /api/whatsapp/inbound` fails closed (`401`/`403`).
4. `security_burp` plugin reports honest `available` status without crashing or fabricating results.

