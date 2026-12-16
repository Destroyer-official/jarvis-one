# JARVIS WhatsApp Bridge

Node sidecar that links a WhatsApp number to the local JARVIS gateway as a
Baileys **linked device**. Inbound messages that pass the pre-filter below are
POSTed to `http://127.0.0.1:8000/api/whatsapp/inbound`; the gateway's
`{reply?, actions?}` response is sent back on WhatsApp (`reply` only, in
4000-char slices; `actions` content is ignored, only its count is logged).

Built to `artifacts/whatsapp-security-plan.md` §2.1 (allowlist), §2.4 (gateway
token) and §2.6 (kill switches). **Message bodies are never logged** — only
message hashes, sender last-4 + sender hash, lengths and decisions.

## Dependencies — why `@whiskeysockets/baileys`

`@whylabs/baileys` was checked against the npm registry (2026-12-16) and
returns **404**. The maintained package is `@whiskeysockets/baileys`
(pinned `^7.2.3` here, exact versions in `package-lock.json` — never float on
`latest`). The old fallback `@adiwajshing/baileys` is stale (v5.0.0) and was
not used. Other deps: `qrcode` (QR PNG), `qrcode-terminal` (console QR),
`pino` (silent Baileys logger). No Express — the control server is `node:http`.

`package.json` declares `engines.node >=18`, but Baileys 7.x itself requires
**Node >= 20** (its preinstall enforces this). Use Node 20+.

## Recommended topology: a dedicated bot number

**Use a second number for the bot** (separate SIM/eSIM, its own WhatsApp
account). You message it 1:1 from your personal phone; its number is the
allowlisted sender you configure. Blast radius if the bot account/creds leak
is limited to a number nobody trusts, and it never touches your personal
account, contacts, or 2FA/recovery destinations. Set a WhatsApp two-step
PIN on both accounts and keep the phone screen-lock on.

### Self-chat mode (own account) — off by default, real risks

With `JARVIS_WHATSAPP_SELFCHAT=1` the bridge also accepts `fromMe` messages
you send to yourself ("Message yourself") on your **personal** account. The
security plan recommends against this in v1:

- `fromMe` only proves *some session of your account* sent it — your phone,
  another linked device, or a compromised bridge sending to itself are
  indistinguishable. It never proves your finger typed it.
- The linked bridge then receives **every** message to your personal account
  across all chats and groups, not just self-chat.
- Compromise of the auth dir = send/read as *you*, to all your contacts.

Self-chat stays off unless you explicitly set `JARVIS_WHATSAPP_SELFCHAT=1`.

## Install

```powershell
cd D:\code\Side_projects\ai\integrations\whatsapp-bridge
npm install
node --check bridge.mjs
```

> This PC's bundled `npm` is currently broken (`Cannot find module
> '...\node_modules\npm\bin\npm-prefix.js'` — `node.exe` exists without its
> `node_modules`). Verified workaround used to bootstrap on this machine:
>
> ```powershell
> New-Item -ItemType Directory -Force -Path "$env:LOCALAPPDATA\Temp\opencode\npm-bootstrap" | Out-Null
> curl.exe -sL -o "$env:LOCALAPPDATA\Temp\opencode\npm-bootstrap\npm.tgz" https://registry.npmjs.org/npm/-/npm-12.2.3.tgz
> tar -xzf "$env:LOCALAPPDATA\Temp\opencode\npm-bootstrap\npm.tgz" -C "$env:LOCALAPPDATA\Temp\opencode\npm-bootstrap"
> node "$env:LOCALAPPDATA\Temp\opencode\npm-bootstrap\package\bin\npm-cli.js" install --no-audit --no-fund
> ```
>
> (npm 12 may warn that Baileys'/protobufjs' install scripts were blocked;
> run `node node_modules\@whiskeysockets\baileys\engine-requirements.js`
> manually — exit 0 on Node >= 20.)

## Pairing (exact steps)

Prerequisites: gateway running on loopback with a token set (see env below),
bot number obtainable in WhatsApp on some phone, personal phone ready.

1. In one PowerShell session, generate a token and set the same value in the
   **gateway's** env and the bridge env (≥ 32 characters, plan §2.4):

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   $env:JARVIS_GATEWAY_TOKEN = "<paste-token-here>"
   $env:JARVIS_WHATSAPP_ALLOW = "447911123456"   # YOUR personal number, digits only, no '+'
   # leave JARVIS_WHATSAPP_GROUPS, JARVIS_WHATSAPP_SELFCHAT, JARVIS_WHATSAPP_DISABLE unset
   ```

2. Start the bridge:

   ```powershell
   cd D:\code\Side_projects\ai\integrations\whatsapp-bridge
   node bridge.mjs      # equivalent to `npm start`; use this where bundled npm is broken (see Install)
   ```

3. A QR code prints to the console **and** is saved as a PNG at
   `artifacts\whatsapp\qr.png` (repo-root relative; override with
   `JARVIS_WHATSAPP_QR_PNG`). Treat that PNG like a credential until it is
   scanned or expires — anyone who scans it owns the bot number. Never share
   a photo/screenshot of it. (It is deleted automatically once connected.)
   For a live auto-refreshing QR window, run `scripts\dev\show-whatsapp-qr.ps1`.

4. On the phone holding the **bot** account: WhatsApp → Settings →
   **Linked devices** → **Link a device** → scan the QR.

5. Verify in the same PowerShell:

   ```powershell
   curl.exe http://127.0.0.1:18082/status
   # {"connected":true,"me":"...","gateway_token_configured":true,...}
   ```

   And on the bot phone, Linked devices should show exactly one JARVIS
   bridge entry.

6. From your **personal** phone (the allowlisted number), DM the bot number.
   Replies come back on WhatsApp. A message from any other number gets **no
   reply** (dropped at the bridge pre-filter).

### Revoking (the only real unlink)

Phone (bot account) → Linked devices → JARVIS bridge → **Log out** first
(server-side revocation), *then* stop the bridge, *then* delete the auth dir
(`artifacts\whatsapp\auth`, or your `JARVIS_WHATSAPP_AUTH_DIR`). Deleting
local files alone does not invalidate copied credentials.

> Auth-dir note: the default here is `artifacts\whatsapp\auth` per the build
> spec. Plan §2.2 recommends a git-ignored, non-synced location such as
> `data\whatsapp-auth\` with owner-only ACLs
> (`icacls <dir> /inheritance:r /grant:r %USERNAME%:F`). Set
> `JARVIS_WHATSAPP_AUTH_DIR` accordingly for production. Either way the repo
> `.gitignore` must cover the auth dir and `qr.png` (handled by the parent
> change, not this folder — this folder's `.gitignore` covers its own
> `auth/` and `node_modules/`).

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `JARVIS_WHATSAPP_AUTH_DIR` | `<repo>/artifacts/whatsapp/auth` | Baileys `useMultiFileAuthState` dir. **This is the bot account — treat like an SSH key.** |
| `JARVIS_WHATSAPP_QR_PNG` | `artifacts/whatsapp/qr.png` (next to auth dir) | Where the pairing QR PNG is written. |
| `JARVIS_WHATSAPP_GATEWAY_URL` | `http://127.0.0.1:8000/api/whatsapp/inbound` | Must be loopback `http/https` or inbound POSTs are refused (§2.2/§2.4). Redirects are never followed. |
| `JARVIS_WHATSAPP_GATEWAY_TIMEOUT_MS` | `30000` | Timeout in ms for the gateway inbound POST. Chat/model replies can be slow; the old 5000 ms default dropped them. |
| `JARVIS_GATEWAY_TOKEN` | *(unset)* | **Mandatory, ≥ 32 chars.** Unset/short ⇒ bridge refuses every inbound POST (fail-closed, §2.4) while still serving `/status`. Never logged. |
| `JARVIS_WHATSAPP_ALLOW` | *(empty)* | Comma-separated MSISDNs, digits-only E.164 (no `+`). Exact match only — no wildcards/prefixes. **Empty = drop everything** except explicit self-chat (below). |
| `JARVIS_WHATSAPP_GROUPS` | off | Set `1` to forward group messages at all. Default: all `@g.us` dropped. Gateway must still never honour approvals in groups. |
| `JARVIS_WHATSAPP_SELFCHAT` | off | Set `1` to accept owner self-chat (`fromMe` to own number) even with an empty allowlist. See risks above. |
| `JARVIS_WHATSAPP_DISABLE` | off | Kill switch (§2.6): `1` ⇒ bridge refuses WhatsApp connections entirely and `/send` returns `503 whatsapp_disabled`. `JARVIS_WHATSAPP_ENABLED=false` does the same. Restart to re-enable. |
| `JARVIS_WHATSAPP_BRIDGE_PORT` | `18082` | Control server port, bound to `127.0.0.1` only. |
| `JARVIS_WHATSAPP_BRIDGE_TOKEN` | *(unset)* | Optional shared secret for the loopback control API. When set, `GET /status` and `POST /send` require `Authorization: Bearer <token>` (constant-time compare, 401 otherwise). Set the same value as the gateway plugin's `whatsapp.bridge_token` (config value or the `JARVIS__WHATSAPP__BRIDGE_TOKEN` env override). |

## Inbound pre-filter (order matters)

1. Drop `@broadcast` / `status@broadcast`; drop non-DM non-group chats.
2. Groups dropped unless `JARVIS_WHATSAPP_GROUPS=1`.
3. Text only (`conversation` / `extendedTextMessage`); media, reactions and
   protocol messages are dropped. Bodies > 4096 chars dropped.
4. `fromMe` dropped, **except** self-chat when `JARVIS_WHATSAPP_SELFCHAT=1`.
5. Sender identity only from server-set phone-number JID fields
   (`@s.whatsapp.net`, via `remoteJidAlt`/`participantAlt` on pinned
   Baileys 7.2.3). `@lid`-only senders with no resolvable number are dropped.
   `pushName`/contact names are never identity.
6. Exact digits-only allowlist match. Non-allowlisted senders get no reply.
7. Token gate: no/` <32`-char `JARVIS_GATEWAY_TOKEN` ⇒ refuse to POST,
   log the refusal. Gateway `401/403` ⇒ fatal, POSTs refused until restart.
8. Dedup by `(chatJid, participantJid, messageId)`, 10-minute window,
   in-memory cap 1000.
9. Forwarded messages (`contextInfo.isForwarded` / forwarding score) and
   quoted messages are forwarded **only as flagged data**
   (`forwarded:true`, `quoted:true`) — the gateway must never dispatch
   commands from them.

Payload POSTed to the gateway:

```json
{"from":"447911123456","chatId":"447911123456@s.whatsapp.net","text":"…",
 "messageId":"…","timestamp":"2026-12-16T05:00:00.000Z",
 "forwarded":false,"quoted":false,"group":false}
```

Gateway POST timeout is 5 s, single attempt (no retry loop; dedup makes a
WhatsApp redelivery safe). Response `reply` is sent back in 4000-char slices.

## Control server (`127.0.0.1` only)

Note: plan §0 says the bridge should listen on no port; the build spec for
this folder requires this localhost operator API instead. It binds
`127.0.0.1` only and has no other listener. Set
`JARVIS_WHATSAPP_BRIDGE_TOKEN` (and `whatsapp.bridge_token` in the gateway
config) so a local process cannot send messages or read the bridge status
without the shared secret; when unset the endpoints are open to local
processes, same residual as the rest of JARVIS on this PC.

- `GET /status` → `{connected, me, uptime, gateway_token_configured,
  gateway_auth_failed, disabled, circuit_open, allowlist_count,
  groups_enabled, selfchat_enabled}` (plus the first three are the core
  contract). Works even when disabled/token-less, so the state is observable.
- `POST /send` `{to, text}` — `to` must be a `@s.whatsapp.net` JID or digits
  (optionally `+`/spaces/dashes) → converted to `<digits>@s.whatsapp.net`.
  `text` is sent in 4000-char slices. Returns `503 whatsapp_disabled` when
  the kill switch is on, `503 not_connected` until paired/connected,
  `400` for invalid `to`/`text`/JSON.

## Start/stop scripts and logon task

From the repo root:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev\start-whatsapp-bridge.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev\stop-whatsapp-bridge.ps1
```

`start-whatsapp-bridge.ps1` is idempotent, runs the bridge hidden, copies
`JARVIS_GATEWAY_TOKEN` / `JARVIS_WHATSAPP_ALLOW` / `JARVIS_WHATSAPP_BRIDGE_TOKEN`
from the Machine or User environment when the current process lacks them,
redirects output to `artifacts\whatsapp\bridge.log` / `bridge.err.log`, writes
`bridge.pid`, and prints `/status`. To start it automatically at logon, run
elevated:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev\register-whatsapp-task.ps1
# remove: schtasks.exe /Delete /TN "JARVIS WhatsApp Bridge" /F
```

If `JARVIS_WHATSAPP_BRIDGE_TOKEN` is set for the bridge, the gateway plugin
must know the same value: set `whatsapp.bridge_token` in
`configs/jarvis.yaml` or export `JARVIS__WHATSAPP__BRIDGE_TOKEN` in the
service environment (the gateway runs as LocalSystem, so set it in the
Machine environment). Otherwise the plugin's `/status` probe and `/send`
calls get HTTP 401.

## Reconnect, circuit breaker, shutdown

- Exponential backoff 1 s → 60 s cap with jitter; attempt counter resets on
  a successful `open`.
- **Circuit breaker:** 10 failed reconnects within 10 minutes ⇒ reconnects
  stop entirely, logged loudly. Fix the cause and restart the bridge
  manually (also reduces WhatsApp ban risk from logout storms).
- `loggedOut` (401) ⇒ no reconnect; follow the revoke/re-pair steps above.
- `SIGINT`/`SIGTERM` close the socket and control server gracefully.

## Troubleshooting

- `/status` shows `gateway_token_configured:false` → set a ≥ 32-char
  `JARVIS_GATEWAY_TOKEN` in *both* gateway and bridge env, restart both.
  Inbound is being refused fail-closed until then.
- `/send` → `503 whatsapp_disabled` → unset `JARVIS_WHATSAPP_DISABLE` /
  `JARVIS_WHATSAPP_ENABLED=false`, restart.
- `/send` → `503 not_connected` → not paired yet, or circuit breaker open
  (`circuit_open:true` in `/status`); restart after fixing the cause.
- Messages arrive but nothing reaches JARVIS → check, in order: sender is
  the exact allowlisted digits (DM vs group flag), self-chat flag if you're
  messaging yourself, token configured, gateway log for
  `gateway_token_not_configured` / 401s. Bridge logs show only decisions,
  hashes and lengths — never bodies.
