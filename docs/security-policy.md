# Security Policy

JARVIS ONE runs on your machine with access to your files, desktop and network.
The defaults are deliberately conservative. This document is the contract.

## 1. Principles

1. **Local-first.** No cloud model or API is used unless you install an opt-in
   client and configure it.
2. **Default deny.** Dangerous operations require explicit approval; nothing
   sensitive runs autonomously.
3. **Honest status.** An unavailable capability reports `available: false` and a
   concrete reason. It never fabricates success.
4. **Least privilege.** Tools get the narrowest access that still works.
5. **Auditability.** Security and automation actions are appended to JSONL logs.

## 2. Safety levels

| Level | Meaning | Examples |
|---|---|---|
| `safe` | Read-only or purely local computation | `vision.status`, `models.backends`, `automation.status` |
| `caution` | Reads private data or changes UI state | screenshots, window listing, transcription |
| `dangerous` | Writes, launches processes, network testing | `automation.act`, `security.call` active tools |

`configs/jarvis.yaml` sets `safety.require_approval_for: [caution, dangerous]`.
The approval check happens in the policy layer **and** in the plugin, so a
route added later cannot bypass it by calling the handler directly.

## 3. Desktop automation

- Disabled by default. `automation_desktop.enabled: false`.
- `safe_mode: true` by default: actions are logged and simulated, not executed.
- `automation.arm` requires `approved=true` and resets a per-session step
  budget (`max_steps`, plus `max_plan_steps` inside `run_plan`).
- `automation.disarm` is the kill switch. It is checked between plan steps.
- Actions are restricted to an allowlist (mouse, keyboard, launch, terminate,
  window management). Unknown actions are rejected.
- Each action is written to `data/logs/automation_audit.jsonl`. Typed text is
  stored as `[N chars]`, never its content.
- There is no autonomous loop. `run_plan` executes an explicit list you supply
  and stops on the first failure, disarm or step limit.

Never expose the gateway to an untrusted network with automation enabled.

## 4. Authorized security testing (Burp)

- Disabled by default: `security_burp.enabled: false`.
- Passive-only by default: `allow_active: false`.
- Every target is checked against `configs/security_scope.yaml`
  (deny-by-default allowlist). Out-of-scope hosts are blocked before a request
  is made.
- Active/write MCP tools require `approved=true`; the plugin also honours the
  `allow_active` switch.
- Requests and findings are redacted (`platform/redaction.py`) and audited to
  `data/logs/security_audit.jsonl`.
- Only test systems you own or have written permission to test.

## 5. Secrets and privacy

- Secrets belong in `.env` or the environment, never in `configs/`.
- Do not commit model weights, databases, screenshots, audit logs or backups.
  `.gitignore` covers these by default.
- Camera and microphone are off unless explicitly started
  (`voice.microphone_enabled: false`, `vision` capture is per-call).
- Backups contain `configs/` and `data/`; keep them somewhere private.

## 5b. WhatsApp remote control channel

- **PC is the server.** A local Node/Baileys linked-device bridge
  (`integrations/whatsapp-bridge/`) POSTs to the loopback gateway; no public
  listener, no cloud hosting. Linked-device session files live under
  `artifacts/whatsapp/auth` (gitignored) - treat them like an SSH key.
- **Fail-closed token:** bridge refuses to POST unless `JARVIS_GATEWAY_TOKEN`
  is >=32 chars; the plugin refuses inbound when no gateway token is
  configured. Recommended: a dedicated bot number; self-chat off by default.
- **Allowlist only:** exact digits-only E.164 match (`whatsapp.allow_from` +
  `JARVIS_WHATSAPP_ALLOW`); empty denies everyone; non-allowlisted senders
  get no reply. Groups off by default and never honour approvals; forwarded
  or quoted messages are chat data only; `@lid`-only senders are denied.
- **Chat cannot act.** Free text uses the local model with no tool access and
  is not persisted to long-term memory unless `whatsapp.persist_chat: true`.
- **Approval codes only:** `/run` accepts safe/caution tools only (dangerous,
  forge, Burp, desktop automation, clipboard, file trash/move, env/registry,
  autostart are refused). Caution tools mint an 8-char Crockford base32 code
  (180 s TTL, SHA-256 hash stored, single-use, sender+chat+args bound, 1
  pending per sender, burned after 5 wrong attempts). Actions are refused in
  groups. An `approved` field on the wire is ignored.
- **Limits and audit:** 10 inbound/min/sender, message-id dedup (bridge 10
  min + gateway 600 s), body-free `SecurityAuditLog` at
  `data/logs/whatsapp_audit.jsonl` (hashed sender/chat/message ids, lengths,
  decisions, approval ids). Logs never contain message bodies or codes.
- **Kill switches / revocation:** `JARVIS_WHATSAPP_DISABLE=1` (or bridge
  stop), disable the plugin, clear the allowlist; revoke server-side on the
  phone (Linked devices -> Log out) before deleting local auth files.
  Optional shared secret for the loopback control API:
  `JARVIS_WHATSAPP_BRIDGE_TOKEN` / `whatsapp.bridge_token`.
- **Risk note:** Baileys is an unofficial WhatsApp Web client; account
  ban/ToS risk exists - use a dedicated bot number, never your primary
  account.

## 6. Logs

| Log | Contents |
|---|---|
| `data/logs/jarvis.log` | Kernel/gateway application log |
| `data/logs/audit.jsonl` | General tool audit |
| `data/logs/security_audit.jsonl` | Security tool calls, scope decisions, hashes |
| `data/logs/automation_audit.jsonl` | Desktop actions, approval decisions, durations |
| `data/logs/whatsapp_audit.jsonl` | WhatsApp inbound/send decisions, approval ids, hashed ids, lengths (never bodies) |

Logs are append-only JSONL. Rotate or delete them yourself; they are excluded
from backups.

## 7. Reporting a problem

If you find a security issue, do not open a public issue with exploit details.
Describe the affected component and impact, and keep reproduction details
private until a fix is available.
