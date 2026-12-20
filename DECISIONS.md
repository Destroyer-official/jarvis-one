# Engineering decisions
- Retain the gateway, WorklistOrchestrator and existing local specialist endpoints. Preserve pre-existing edits. Keep arbitrary owner-approved argv support behind the existing channel and deletion checks.
- Load tensor dependencies only on the embedding path. Do not fetch models on startup.
- Use explicit deadlines and distinguish timeout from nonzero exit. Python documents pipe buffering and timeout cleanup at https://docs.python.org/3/library/subprocess.html . Windows job objects offer stronger containment for process trees https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects .
- Keep HTTP timeouts separate from workflow budgets https://www.python-httpx.org/advanced/timeouts/ . Use browser abort signals for console requests https://developer.mozilla.org/en-US/docs/Web/API/AbortSignal/timeout_static .
- Keep the existing Baileys batch handler and owner allowlist. Test inbound contracts locally without sending unsolicited messages https://baileys.wiki/docs/socket/receiving-updates/ .

## Verification decisions
- Use pytest-owned temporary directories because the fixed shared directory failed cleanup on Windows.
- Skip historical Baileys append events and messages without usable IDs. Only live notifications enter the command path. This may omit offline history. Keep the running paired sidecar undisturbed.
- Use the WebSocket subprotocol header to keep browser tokens out of URL access logs. Encoding gives no confidentiality. Use loopback or TLS, redact sensitive headers, and keep legacy query-token compatibility for existing clients.
- Use pnpm for local build validation because the machine npm launcher is missing its CLI. Declare the Three.js types already present in package-lock.json. Load the decorative canvas separately and omit it for reduced motion.
- Treat an authenticated sidecar health check as reachability evidence only. Do not send messages to real contacts during smoke tests.

## Follow-up engineering decisions

- Keep the local assistant profile and existing channel permissions. Recheck catalog safety, channel restrictions, snapshots and validation for every repaired action. Discard the previous single-step approval and ignore generated approval arguments. Persist the retry budget across restarts.
- Track the active execution task for each run. Concurrent resume calls return current state. Cancellation interrupts the worker and signals command cleanup. Captured output now uses bounded pipe reads, replacing the temporary files in the first pass. Detached programs are outside the guarantee.
- Offload memory retrieval and Kokoro inference from the event loop. Limit local reranking to a default batch of four and 512 tokens. Explicit configuration still takes precedence.
- Accept full source URLs from search. Retry another provider when the first returns only opaque paths. Pass deeper document retrieval through the same public-address checks and size limits as direct fetching. Report no evidence as a failed search.
- Check vision availability against the configured swap model list. Keep the in-process Qwen path available independently. Optional test assets stay out of default profiles. Verify pinned downloads against size and SHA-256 before installing.
- The initial WhatsApp bridge restart restored pairing, but later network timeouts reopened the breaker. Allow one probe after 15 minutes for a batch of pure network timeouts. Authentication failures, logout, mixed failures and unsuccessful probes remain stopped. Sidecar reachability alone cannot establish account readiness.
- The dashboard uses the existing 200-entry local catalog. Label metrics as unverified and remove invented full-paper paths. Render 12 records initially and load AVIS and architecture views on demand. Replace the decorative WebGL dependency with a projected point field that pauses when hidden or reduced motion is requested. The lockfile was validated with a clean npm 11 install through pnpm.

## WhatsApp task verification and result recall

- Prefer a registered measurement tool to a shell guess for download throughput. The normal planner can choose the same tool for compound tasks. Simple measurement requests use the existing single-intent route. Ping and process launch receipts provide no bandwidth evidence.
- The default probe downloads 5 MB over HTTPS from Cloudflare and retries once after a failure. The PowerShell option runs a fixed non-interactive script against the same endpoint. The Fast.com option waits for a completed result in a fresh browser. It can transfer significantly more data. Explicit provider choices never silently switch. These are download estimates, not upload measurements or guaranteed line capacity.
- Keep the existing channel restrictions, sender allowlist and approval checks. The probe takes an enumerated method only. It accepts no caller-supplied shell text, host or path.
- Only reuse a tool result directly when its session and latest assistant turn match. Send other short replies through the conversation model with history. Launch-only plans that still need an observation get a follow-up opportunity and report failure if no evidence is obtained.
- Use scripts/check_download_speed.py for opt-in live Windows verification against an authenticated loopback gateway. It transfers data and creates local run records. It never sends an outbound WhatsApp message.

## Live model verification and latency

- Use the maintained nvidia-ml-py package, which provides the pynvml Python module. Remove the deprecated pynvml distribution when upgrading an existing environment. Install voice dependencies to use packaged Silero ONNX models with no runtime Torch Hub fetch.
- Allow 120 seconds for cold model health checks after observing a 60-second timeout on the vision server. The vision HTTP client allows 165 seconds and the worklist step allows 180 seconds. This prevents premature fallback on slow startup. Warm requests still return as soon as inference finishes.
- Keep transient readings and their exact repetitions in working memory and SQLite. Skip vector indexing of those volatile values. Other conversations retain normal vector indexing and all session boundaries are unchanged.
- Run scripts/check_live_models.py in the configured virtual environment for live OCR, speech and gateway verification. Use --full for the full live suite with network access. Missing tests or warnings fail the live check. Base pytest discovery remains usable on machines without the optional model services.

## Short conversations and window control

- Route short social turns through the fast local backend even with prior turns. Include up to four recent messages while omitting expensive semantic retrieval and indexing for those turns.
- Target one visible window by executable identity. Reject zero or multiple matches and verify destruction of the original window handle after WM_CLOSE. Never escalate a failed window close to forced termination. Existing approval and channel restrictions still apply.
- Resolve an ambiguous close follow-up automatically only for a matching recent inspection-only close request in the same session. Otherwise ask for the target. Background processes can survive after an application window closes.
