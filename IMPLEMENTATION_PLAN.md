# JARVIS ONE implementation and release plan

## Audit
The Python gateway serves gateway/web/static. apps/web is a separate research dashboard. The system_os plugin owns approved argv execution, system_ops contains additional diagnostics, and the Baileys bridge forwards inbound events to the gateway. The existing orchestrator, model router, plugin forge and session memory remain the integration points. Existing local edits touch routing and Windows execution. Baseline Python 3.15 collection failed in 17 modules because optional embedding code imports torch eagerly. The running swap endpoint lists six models.

## Delivery order
1. Decouple embedding imports from gateway startup. Run unit and integration suites, record missing extras and regressions.
2. Harden shell deadlines, stdin, descendant cleanup, output handling and audit results. Exercise CMD, PowerShell, application lifecycle and failure recovery in disposable workspaces.
3. Validate dynamic planning, repair, cross-session isolation, plugin validation and rollback. Run live model tool selection with harmless goals.
4. Check search and page fetching against live documentation. Bound external waits and preserve source attribution. Test unavailable providers.
5. Check inbound authorization, replay handling, confirmations and bridge delivery. Require paired-device evidence for release.
6. Bound console requests and prevent overlapping polls. Check responsive views, keyboard navigation, errors, reconnects and both frontend builds.
7. Release only after clean install, full suite, live workflow and concurrency runs, measured latency and resource usage, and verified rollback. Report skipped checks separately.

## Implementation and verification record
- Python 3.12 in artifacts/venv matches the supported range. Pytest now allocates independent scratch directories. The default 3.15 installation lacks several dependencies.
- Approved shell invocations use noninteractive stdin, bounded reads from temporary files and cancellation signalling. Windows uses taskkill /T with a direct kill fallback. File growth before exit and detached processes remain limitations. Shell timeout, output truncation, recovery and parent/child cancellation were exercised.
- Research fetch moves DNS off the event loop, caps decoded bodies at 2 MiB and bounds the download. Redirects are not followed. Repeat the opt-in integration test with JARVIS_LIVE_RESEARCH=1 and llama-swap on loopback port 8080.
- Browser checks use scripts/check_console.py against an isolated loopback gateway with JARVIS_TEST_TOKEN matching its temporary token. Seven views were exercised at 390, 768 and 1440 pixels. The research dashboard is separate and still uses its sample paper catalog.
- The initial full run passed 1,290 tests with four skips. Later targeted runs covered gateway auth, shell cancellation, WhatsApp, research and the browser. Counts overlap. Rerun the complete suite on a clean final candidate.
- Release remains open. Supply the missing voice/vision assets and optional Ollama backend, exercise paired-device delivery with a consenting recipient, quantify latency under concurrent model swaps, verify desktop workflows and rollback, and test live multi-step planning, repair and tool creation across restarts.

## Final local verification, 19 December 2026

The follow-up supersedes the earlier test counts and temporary-file capture description. Python 3.12 ran 1,308 tests with no failures or skips in 727.98 seconds. Two upstream deprecation warnings remain for pynvml and torch.jit.load. Evidence is in artifacts/goal-release2.log. Run pytest against tests/unit and tests/integration with PYTHONPATH=src and JARVIS_LIVE_AGENT, JARVIS_LIVE_VOICE, JARVIS_LIVE_VISION, JARVIS_LIVE_RESEARCH and JARVIS_QWEN3_TTS_REAL set to 1. The optional setup IDs are sherpa_fixture, vision_qwen3_local, tts_qwen3_local and ollama_structured.

- Verified local model planning, OS inventory, persisted worklist recovery, plugin generation and rejection of an invalid upgrade. Repair permissions, duplicate resume, process cancellation and rollback have regression coverage. A disposable Windows application was launched and closed.
- Live retrieval and synthesis passed after adding provider fallback and one bounded retry for empty results. Network availability remains external.
- Verified Sherpa speech input, Kokoro and Qwen synthesis, LFM and Qwen vision, PaddleOCR and Ollama structured output.
- The fresh assistant-profile gateway passed authenticated Chrome checks at 390, 768 and 1440 pixels. The default profile correctly blocked shell execution. Eight concurrent slots exercised 25 CMD, 12 PowerShell and 12 health checks plus timeout and nonzero exit recovery. Median durations were 530, 2616 and 411 ms respectively. See artifacts/goal-host-assistant.log.
- The dashboard passed a clean npm install, lint, build and Chrome navigation checks. Three Node bridge tests passed. The paired sidecar reported connected with its breaker closed. No real contact delivery was attempted.
- Remaining release evidence includes external message delivery, sustained resource-pressure testing and deployment verification. During combined heavy model loading one gateway request exceeded eight seconds. The fresh test gateway was stopped. The existing port 8000 service may still have earlier Python modules in memory.

## Follow-up on the seven WhatsApp requests

Implemented a registered download measurement tool, planner guidance, launch verification, same-session result recall and bounded automatic retry. Added regression coverage in tests/unit/test_download_speed.py and a live authenticated replay in scripts/check_download_speed.py.

Verified the assistant-profile gateway after restart. All 13 modules loaded and the WhatsApp sidecar reported connected. The seven local gateway turns returned four measurements and three matching follow-ups. The Fast.com measurement took 32.69 seconds during the full test run. Follow-ups took 0.26 to 1.00 seconds. The direct and PowerShell tests include connection setup and use a smaller transfer than Fast.com, so values may differ. No outbound WhatsApp delivery was tested.

## Live verification after model and latency fixes

The full Windows run with all live flags enabled passed 1,315 tests in 826.90 seconds with no skips or warnings. This supersedes the previous dependency warnings. The focused scripts/check_live_models.py run passed all three checks in 83.07 seconds. Use the same script with --full to repeat the complete live suite. Logs are in artifacts/final-all-live.log and artifacts/live-model-check.log.

The authenticated seven-turn download replay completed in 2.89 seconds for the direct probe, 15.17 seconds for Fast.com, 2.89 to 3.50 seconds for PowerShell and 0.09 to 0.25 seconds for follow-ups. Three isolated disk, time and system chats each recalled their own answer in under 0.1 seconds. These are observed gateway timings, excluding WhatsApp delivery.
