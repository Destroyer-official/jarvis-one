# Phase 7 Report — Security (Burp Suite MCP)

- **Date:** 2026-12-13
- **Status:** Complete against a synthetic MCP server; real Burp not available in this environment
- **Plugin:** `plugins/security_burp/`
- **Platform:** `platform/mcp_client.py`, `platform/security_scope.py`, `platform/redaction.py`, `platform/auditlog.py`
- **Tests:** `tests/unit/test_security_plugin.py` (22 tests) + gateway e2e (20 checks) + `scripts/dev/test_mcp_sse_client.py`

---

## 1. What was built

| Piece | Purpose |
|---|---|
| `platform/mcp_client.py` | Real MCP **SSE** client with a dedicated session-owning task, request queue, per-call timeouts and descriptive offline errors |
| `platform/security_scope.py` | Deny-by-default host allowlist, scheme checks, private-network policy, URL extraction from tool arguments |
| `platform/redaction.py` | Recursive redaction of cookies, auth headers, bearer/basic tokens, API keys; size/depth caps |
| `platform/auditlog.py` | Rotating JSONL audit log for every security action |
| `plugins/security_burp/plugin.py` | `security.*` tools with classification and approval gates |
| `configs/security_scope.yaml` | Authorized-target template (localhost only by default) |

### MCP client design

The official SDK's SSE streams are task-bound. The client therefore starts one
worker task that owns the `sse_client` + `ClientSession`, calls
`session.initialize()` inside it, and executes queued request factories there.
Callers await futures with a timeout. This avoids "cancel scope in a different
task" failures when FastAPI request handlers are created per-call.

Verified against a real SSE stream with `scripts/dev/test_mcp_sse_client.py`
(`initialize`, `tools/list`, `tools/call`, clean close, offline error).

## 2. Safety model

1. **Deny by default.** Only hosts in `allowed_hosts` are accepted. Wildcards
   match subdomains only. Scope is checked on named URL/host fields *and* on any
   absolute URL found inside free text (raw HTTP requests, history entries).
2. **Passive by default.** Every remote tool is classified:
   - `read` — `scope_check`, `site_map*`, `proxy_http_history`, `get_*`, …
   - `write` — `issue_create`, annotations, scope/project mutations
   - `active` — request senders, repeater, intruder, scanner, collaborator, …
   Unknown tools are treated as **active**.
3. **Two keys for active work.** `allow_active: true` must be configured *and*
   each call must pass `approved: true`. Active tools are blocked otherwise.
4. **No secrets out.** Results and audit arguments pass through `redact()`;
   tests assert that tokens never reach the response or the audit file.
5. **Everything audited.** One JSONL record per call:
   `allowed`, `blocked_scope`, `blocked_policy`, `approval_required`,
   `dry_run`, `disabled`, `unavailable`, `error`.
6. **Honest failure.** Burp offline → `available: false` with the connection
   error; no fake success. `enabled: false` blocks network calls.

## 3. Tools

| Tool | Safety | Description |
|---|---|---|
| `security.status` | safe | Config, scope, connection state; `probe=true` connects and lists tools |
| `security.scope_check` | safe | URL/host allowlist decision with reason |
| `security.tools` | safe | List remote tools + read/write/active classification |
| `security.call` | dangerous | Gated MCP call (`approved`, `dry_run`) |
| `security.audit_tail` | safe | Recent audit records |

Gateway routes: `/api/security/{status,scope_check,tools,call,audit}`.
Events: `security.audit` on every allow/deny decision.

## 4. Verification

| Check | Result |
|---|---|
| MCP SSE client vs synthetic server | connect, list, call, close — all pass |
| Offline connection | descriptive error; no hang |
| Unit suite | **81 passed** (22 new security tests) |
| Gateway e2e | **20/20 passed** (status, scope allow, scope deny, tools offline) |
| Out-of-scope call | blocked before contacting the server |
| Active tool | blocked when `allow_active: false`; approval required when enabled |
| Redaction | tokens absent from response and audit file |
| Audit rotation | archives produced after size limit |

## 5. Configuration

```yaml
security_burp:
  enabled: false           # must be explicitly enabled to contact Burp
  mcp_url: http://127.0.0.1:9876/sse
  scope_file: configs/security_scope.yaml
  audit_log: data/logs/security_audit.jsonl
  allow_active: false      # passive-only until explicitly turned on
  require_approval: true
```

Enable Burp's MCP server on `127.0.0.1:9876`, set `enabled: true`, add target
hosts to `configs/security_scope.yaml`, then `GET /api/security/tools` to see
the live tool list.

## 6. Limitations / honest notes

- **Not validated against a live Burp instance** — Burp was not running here.
  The transport and policy layer are validated with a synthetic MCP server; the
  remote tool names and schemas come from Burp at runtime.
- **Remote argument schemas are passed through**; the plugin validates scope
  and approval but does not second-guess tool-specific fields.
- **`security.call` is marked `dangerous`** so agent frameworks that respect
  safety levels will ask before using it.
- The general-purpose `tools/mcp_tool_client.py` legacy stub is untouched; it
  is not on the `security.*` path. A later cleanup can replace it with
  `platform/mcp_client.py`.

## 7. Next: Phase 8 — Legacy apps + desktop automation

1. Expose `apps/` functionality through plugins with explicit availability.
2. Implement `automation_desktop` behind the same approval/audit pattern.
3. Attach the model router to the plugin context and expose the deep-research
   LLM loop from Phase 6.
