# JARVIS ONE • Remaining implementation plan

**Scope** — Personal, text-first Windows 11 assistant on a 16 GB shared-memory Vulkan PC. Inputs are the console, hotkey bar, CLI, authenticated WhatsApp, approved MCP clients and owner-created triggers. Outputs include verified PC changes, documents, source-backed answers, notifications and messages. No voice feature, microphone, wake word or speech model is required. Vision and OCR stay in scope.

**Delivery principle** — For every request, identify what the owner wants to be true, choose the least disruptive capable tool, observe the result independently, and report exactly what changed. When evidence is insufficient, keep the task open or explain the blocker. Success means the requested outcome was observed.

## 1. Where to start

Use this document as the remaining backlog. Preserve the earlier IMPLEMENTATION_PLAN.md and DECISIONS.md as historical evidence. The companion JARVIS_BACKLOG.csv contains the same acceptance criteria for tracking. This is a planning review against the working tree based on a6a6f36 with local changes. It does not certify a clean release. Freeze the actual implementation revision, model manifests and config before measuring.

**First vertical slice** — Implement L9-01, L9-02, L9-03, L7-03, L10-01 and L11-01 together. Replay the seven speed requests and four Chrome/greeting turns with a disposable app. Persist the desired outcome, evidence and delivery state. Demonstrate a verified answer, a failure, an interrupted task and a clarification across both console and WhatsApp. Then replace routing incrementally using the same evidence. Avoid tuning a model against a scoreboard that treats an incorrect reply as success.

### Progress accounting

The supplied 15 done / 43 pending split is a historical estimate. Items headed by unchecked boxes, earlier green tests and configured models do not establish that all acceptance criteria hold together. The table below counts **work to verify or implement**. No new release credit is assigned until a reproducible run passes. W0–W6 are execution waves. X means excluded, O means optional after the core release. A row marked “Harden” has a starting point in the repository, “Build” specifies a missing or expanded contract, and “Verify” mainly needs evidence. These labels are recommendations, not an exhaustive source audit.

| Layer | Core | Optional | Excluded | Total |
|---|---:|---:|---:|---:|
| 1. Model fleet and local serving | 6 | 0 | 0 | 6 |
| 2. Routing, context and reasoning | 7 | 0 | 0 | 7 |
| 3. Windows, application and browser execution | 8 | 0 | 0 | 8 |
| 4. Shared memory, graph and MCP | 9 | 0 | 0 | 9 |
| 5. PC search, code and activity intelligence | 4 | 1 | 0 | 5 |
| 6. Learning, skill creation and evaluation | 8 | 0 | 0 | 8 |
| 7. Safety, privacy and service recovery | 8 | 0 | 0 | 8 |
| 8. Proactive assistance and user interface | 3 | 3 | 1 | 7 |
| 9. Goal verification and durable execution | 6 | 0 | 0 | 6 |
| 10. Communication and personal workflows | 6 | 0 | 0 | 6 |
| 11. Web intelligence and artifact production | 6 | 0 | 0 | 6 |
| 12. Operations, usability and release | 6 | 0 | 0 | 6 |
| **Total** | 77 | 4 | 1 | 82 |

### Evidence and corrections to carry forward

- The working tree already defines the fast, LFM, coding, thinking, local, brain and vision roles. Some roles share weights. configs/llama-swap.yaml already contains preloads, cache settings, n-gram options and a 120-second health limit. Use measured residence and actual rendered prompts.
- Earlier conversation records include 1,315 passing tests on one live run, then separate 110- and 138-test runs after later edits. Do not add the counts or use them as a pass for a new revision. The focus run included optional speech coverage. Establish a separate text-only lane.
- Historical local observations include 0.09–0.25 s follow-ups, a 15.17 s Fast.com test and a warm greeting under one second. Earlier WhatsApp greetings exceeded 30 seconds. The samples came from different paths and loads. No end-to-end phone delivery percentile has been established.
- The real regressions are goal failures. Ping did not measure throughput. Opening a web page did not read it. Listing Chrome did not close it. A later pronoun lost its target. The X-Ray detail view could freeze while the list updated. Keep the original messages as regression cases and reserve different paraphrases for blind evaluation.
- WorklistOrchestrator still includes phrase routing, per-tool formatters, verification rules and short-lived reference handling. Extract these gradually. app_resolver.py, warm_workers.py, playwright_mcp.py, brain_mcp.py, mcp_server.py, code_graph.py and memory_api.py should be extended before introducing duplicate services.
- Some databases already set WAL. The current CI workflow already contains PYTHONPATH: src:. for its Linux job. configs/mcp_servers.yaml invokes a repository Playwright adapter. Inspect the actual active profile before changing defaults. Never target an old numeric PID, assume every database exists, or remove a backend until its consumers have migrated.

## 2. Target architecture and interfaces

```text
Console / WhatsApp / hotkey / CLI / MCP / scheduler
  -> authenticate, deduplicate, attach principal, deadline and cancellation
  -> resolve references and identify requested outcome(s)
  -> policy-filtered capability catalog + warm model selection
  -> plan graph with dependencies, budgets and explicit evidence requirements
  -> authorize exact effect -> execute through isolated adapter -> observe
  -> evaluate each postcondition -> repair / clarify / pause / finish
  -> durable result + delivery outbox -> channel acknowledgements
  -> redacted events, tiered memory, offline evaluation and reviewed improvements
```

Keep the FastAPI gateway responsive. Use one authoritative run coordinator with isolated process workers for operations that can hang. Serialize changes by affected resource. Permit concurrent independent reads. The model proposes intent, actions and arguments. Trusted code owns identity, authorization, deadlines, validation, retry policy and release decisions.

| Contract | Required fields and behavior |
|---|---|
| Request | request_id, channel, external_message_id, authenticated principal, conversation_id, trust class, received_at, locale, timezone, deadline, cancellation token. Carry forwarded/quoted status separately. |
| Goal | goal_id, source span, action, typed target, scope, constraints, desired facts or effects, freshness, completion criteria, unresolved references. Split compound requests into independently verifiable goals. |
| Capability | stable name and version, typed input/output schemas, effect class, required permissions, availability and reason, expected cost, timeout, retry class, verifier, compensating action and evidence redaction rules. |
| Target | type, stable identifier, resolved source and timestamp. Applications use executable identity, process start time and window handle. Web uses origin, account and page identity. Files use canonical path, volume/file identity and expected version. Revalidate before mutation. |
| Run and step | run_id, parent_id, plan_revision, step_id, dependencies, attempt, lease, idempotency key, budgets, state, chosen model/tool versions, timestamps, redacted errors. Keep prior attempts immutable. |
| Approval | principal, channel, run, exact action and target digest, normalized arguments, expiry and single-use nonce. A replan that changes the effect invalidates the approval. |
| Evidence | evidence_id, observed_at, observer, target identity, value and units, artifact reference, provenance, freshness, sensitivity, verification result and rejection reason. Exclude raw credentials and hidden reasoning. |
| Event | run_id, sequence, schema version, event type, session, trace_id, UTC timestamp, elapsed monotonic time, public explanation, sanitized progress. Emit after the associated state commit. |
| Delivery | outbox_id, response version, recipient identity, channel, dedupe key, send attempt, provider reference, last acknowledgement and terminal reason. |
| Memory | item_id, principal, namespace, source event, consent scope, confidence, valid_from/until, revision, supersedes, retention and deletion marker. |

**Run states** — received → planning → executing → verifying → completed. Allow waiting_for_input, waiting_for_approval, blocked, repairing, partial, failed, cancelled and expired. Model delivery separately as queued → accepted → delivered or unknown/failed. On restart reconcile in-flight effects before resuming. Never infer that a timed-out send was unsent.

**Suggested starting budgets** — one deadline per request. For interactive work allow 8 tool calls, 2 bounded repairs and 1 alternative plan. For explicit long work allow up to 32 steps with a checkpoint after each external effect. Stop repeated equivalent calls after two no-progress observations. Distinguish queue, model load, prefill, decode, tool, observation, memory and transport. These are configurable starting values. Time awaiting the owner is tracked separately. Reserve time to cancel and write a terminal state.

**Data migration order** — Back up application data and verify restore on a disposable copy. Add versioned tables for goals, runs, steps, attempts, evidence, approvals, events, inbox, outbox, leases, memory revisions and evaluation cases. Reuse existing tables where fields match. Add unique constraints on channel/account/message, run/sequence and effect key. Backfill in resumable batches. Dual-read and compare before cutover. Keep one authoritative writer. Quarantine corrupt rows with a report. Rehearse reverting code with the additive schema intact before considering column removal.

## 3. Execution order

| Wave | Dependency and deliverable | Exit decision |
|---|---|---|
| W0 • Baseline | Inventory, regression data, clean installation and measurements. Begin on a test account and a disposable workspace. | Reproduce current failures and distinguish missing prerequisites from defects. |
| W1 • Correctness | Implement the vertical slice, durable state, security boundary, channel isolation, observable failures and cancellation. | No false completion on the original incidents. No cross-principal reads or repeated writes on restart. |
| W2 • Speed and routing | Use W1 traces to optimize serving, delegate by ability, resolve references and remove phrase-specific planning behind a flag. | Shadow comparison wins on unseen goals, p95 and memory use. Preserve old routing as rollback until parity. |
| W3 • Execution and communication | Expand desktop, browser, files, code, research, messaging and artifact generation. | Unseen multi-app tasks pass without taking over the active desktop or bypassing checks. |
| W4 • Knowledge and integrations | Migrate retrieval, graph and protocol capabilities. Prove indexing, permission propagation and restoration. | Rebuild from source and pass two-client interoperability, privacy and stale-data tests. |
| W5 • Proactivity and learning | Enable approved triggers, recommendations, skill mining and candidate evaluation in shadow mode. | Every candidate can be independently replayed, rejected and reverted. Triggers survive restart without duplicate effects. |
| W6 • Release | Feature freeze, cold-start stress, accessibility, upgrade, rollback and sustained host testing. | All mandatory gates below pass on the same release candidate. |
| O • Separate opt-ins | Remote access, sensitive timeline, device adapters and optional clients. | Separate threat model, explicit enrollment and independent disable switch for each. |

Within each wave, implement contracts and negative tests first, then adapters, channel wiring and live evidence. Dependencies are expressed by wave and in the specific row. A higher layer number does not imply it must wait for every lower layer.

## 4. Implementation backlog

Paths below are relative to src/jarvis_one unless they start with configs, scripts, integrations, tests, apps or .github. Proposed new modules are suggestions. Every item requires tests and a saved result. “Pass” means passing that row's stated acceptance test plus applicable release gates.

### 1. Model fleet and local serving

Start in configs/llama-swap.yaml, configs/models.yaml, configs/model_manifest.json, platform/chat_backends.py.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L1-01 | W0 | **Fleet inventory** · Verify | Map each logical role to the actual GGUF, tokenizer, chat template, quantization, context limit, vision projector, license, file digest and provider. Probe MiniCPM, LFM, Qwen, vision, detection, OCR and reranking independently. Trace legacy Ollama consumers before retirement. | A missing weight disables only that capability. A live prompt and known-answer test pass per enabled role. Aliases do not double-count loaded models. |
| L1-02 | W0 | **Serving baseline** · Verify | Inventory localhost:8080, llama-server and Vulkan versions, supported switches, offload, active slots and actual memory cost. Exercise all configured cache caps and the Q8 reranker. Capture time to health and first valid answer separately. | Cold start each role three times. Record output quality, tokens/s, peak commit, shared GPU memory, reloads and failures. |
| L1-03 | W2 | **Standard-user launch and cache telemetry** · Harden | Use a per-user launcher with executable, path, owner and listener checks. Keep a byte-stable system prefix. Test prompt-file, slot and speculation options only if the installed binary supports them. Compare speculation on/off on identical prompts. | No elevated model process. Report reusable prefix tokens divided by eligible prefix tokens, target 80% on repeated compatible requests. Reject a speed win that degrades tool accuracy. |
| L1-04 | W4 | **Embedding migration** · Harden | Compare old and GGUF Nomic embeddings on 20 raw compatibility examples and 200 real, redacted retrieval queries. Check normalization, dimensions, pooling and query/document prefixes. Build a versioned shadow collection before switching aliases. | If claiming vector compatibility require cosine at least 0.99 per matched sample. Otherwise re-embed fully. Recall@10 drops at most one percentage point. Roll back by swapping the collection pointer. |
| L1-05 | W2 | **Admission control and model residence** · Harden | Measure actual shared memory under fast plus brain, fast plus vision and coder workloads. Try brain TTL 600 versus current settings. Prefer a warm model only when it meets quality and context requirements. Defer offline jobs under pressure. | Run 100 alternating tasks with browser and IDE open. No out-of-memory event, no duplicate alias load and no repeated swapping on consecutive compatible requests. Publish eviction reasons. |
| L1-06 | W2 | **Structured output adapters** · Harden | Map each model template to its verified tool syntax. Compile supported grammar constraints from allowed schemas. Validate enums, types, ranges, unknown fields, file paths and size before invoking anything. Give a single bounded correction attempt. | Measure first-pass schema validity on 300 mixed calls. Target at least 99%. No malformed call reaches an executor. Include nested, missing and unsupported parameters. |

### 2. Routing, context and reasoning

Start in platform/orchestrator.py, model_router.py, semantic_router.py, registry.py.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L2-01 | W0 | **Semantic routing baseline** · Verify | Export actual candidate tools, similarity, score margin, selected arguments, abstention and outcome from the existing router. Separate catalog lookup time from end-to-end duration. Freeze independent prompt families. | Report top-1, top-3, argument correctness, unsafe selection and latency with sample sizes. Reproduce or retire old 12-case claims. |
| L2-02 | W1 | **Coordinated workers** · Harden | Give researcher, coder, system operator and verifier scoped task records. Pass references through the blackboard. Use one coordinator for plan revisions, resource locks, budget accounting and cancellation. Limit simultaneous model loads. | Two independent reads can overlap. Conflicting edits serialize. Restart halfway through a three-step job and resume only unfinished safe work. |
| L2-03 | W2 | **Replace phrase-dependent planning** · Harden | Run semantic retrieval and typed intent extraction beside _try_fast_plan. Classify chat, observation, mutation, research, follow-up and multi-goal requests. Resolve arguments from entities and tools. Keep regex for validation, explicit command syntax and redaction only. Remove each legacy phrase branch after parity. | Blind paraphrases, typos, negations and compound goals work without adding phrases. Compare both routers on recorded input with side effects disabled. Preserve active safety policy. |
| L2-04 | W2 | **Fast local observations** · Harden | Check authorized, typed local queries before long retrieval. Reuse cached capability metadata and warmed workers. Write minimal session state synchronously. Queue noncritical work. Keep locking, screenshots and other effects behind policy. | Measure 200 warm requests per tool. Target p95 below 100 ms on time and cached local facts. Report uncached disk, screenshots and app startup separately. |
| L2-05 | W2 | **Prompt budget and reference resolution** · Harden | Order static instructions, stable schema block, authorized facts, compact session brief, recent turns and current goal. Cap core context at 250 tokens initially. Keep 4–6 clean turns. Store last verified measurements and pending targets separately. Distinguish repeat, refresh, retry and cancel. | A prior result includes source and age. “Check again” remeasures. “Stop it” refers to a single recent valid target or asks for clarification. No unrelated or expired target is acted on. |
| L2-06 | W2 | **Calibrated uncertainty** · Build | Combine route margin, required-slot completeness, target uniqueness, evidence freshness and held-out reliability. Treat the model’s own confidence as one feature. Use a risk-specific threshold to choose execution, read-only inspection, another model or clarification. | Plot reliability by action class. Test 0.5 as a candidate threshold. No ambiguous external send, termination or irreversible change executes. Measure unnecessary clarifications. |
| L2-07 | W4 | **Structured context updates** · Build | Apply versioned add, correct, expire and supersede operations to the working brief. Compress completed older turns by goal, preserving unresolved commitments, units, evidence IDs, source links and explicit corrections. | At 4K and 6K context settings run a 50-turn correction test. Recover all outstanding commitments and newest corrections without copying sensitive history. |

### 3. Windows, application and browser execution

Start in platform/system_ops.py, app_resolver.py, warm_workers.py, command_runner.py, playwright_mcp.py, plugins/automation_desktop.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L3-01 | W1 | **Warm execution workers** · Harden | Partition workers by principal and privilege. Reset cwd, variables, imported state and handles. Bound stdout, stderr, stdin and wall time. Track owned child trees and isolate interactive application launches from command jobs. | Hang, flood output, exit nonzero, spawn a child and cancel. No orphaned owned command remains. Next request starts clean. Measure CMD, PowerShell and Python separately. |
| L3-02 | W3 | **UI Automation and vision fallback** · Harden | Discover window and accessibility tree, choose supported semantic patterns, act and reread state. Fall back to scoped screenshot, OCR and visual detection only when inspection fails. Require a uniquely resolved target before interaction. | Complete unseen native, Electron and custom-control tasks. Reject stale screenshots, wrong windows and ambiguous buttons. Record the fallback used. |
| L3-03 | W2 | **Policy-filtered planner menu** · Harden | Begin with recall, open, shell, Python, UI tree, UI action and deep research as candidate capabilities. Remove disallowed or unavailable entries before ranking. Reserve slots for task-specific tools and verification. Try 7+3 versus fully adaptive menus. | A dedicated tool outranks a shell guess for speed tests. No forbidden tool appears in a restricted session. Measure prompt tokens, omissions and success at each menu size. |
| L3-04 | W3 | **Installed application resolver** · Harden | Extend existing registry, Start Menu, Store, aliases and PATH index. Invalidate on install/uninstall and broken shortcuts. Show candidate path, publisher and confidence. Separate paths, URLs, files and app names. | Test duplicate app names, stale entries, spaces and localized aliases. Treat 0.72 as a search threshold only. Verify the launched process or window belongs to the chosen app. |
| L3-05 | W3 | **Desktop targeting and privilege changes** · Harden | Set DPI policy in the interactive worker before UI creation. Limit initial UIA snapshots to 100 relevant nodes and 3 seconds. Reinspect subtrees as needed. Protect unrelated IDEs, secure desktop and other sessions. Use a visible Windows consent path for exceptional elevation. | At 100%, 150% and mixed display scale, select correct controls. Refused elevation leaves no partial change or stuck worker. |
| L3-06 | W3 | **Validated action batches** · Build | Let the planner propose 2–5 reversible actions with expected UI states. Recheck handle, page origin, control identity, value and modal state before each. Stop batching at submission, payment, send or other commitment boundaries. | Insert an unexpected dialog mid-form. No subsequent click hits it. Compare model calls per task, errors and time with one-action planning. |
| L3-07 | W3 | **Background-first operations** · Build | Prefer native APIs, document libraries and UIA patterns. Use isolated browser contexts and copies for edits. Detect foreground changes and pause intrusive work while the user types. Make any visible-input fallback explicit. | During a parallel typing test the assistant does not move the cursor, inject keystrokes, corrupt clipboard contents or steal focus. Report unsupported background actions. |
| L3-08 | W3 | **Browser control** · Harden | Extend the repository adapter with per-principal profiles, scoped downloads, ARIA locators, tab IDs, navigation checks, popup handling and post-submit receipts. Pin dependencies. Keep login, CAPTCHA and MFA handoff explicit. | Exercise a new portal, delayed result, SPA update, file download and cancelled login. A navigation event alone cannot complete a data request. |

### 4. Shared memory, graph and MCP

Start in platform/memory_api.py, biomimetic_memory.py, brain_mcp.py, mcp_client.py, mcp_server.py.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L4-01 | W0 | **Memory model audit** · Verify | Map world, experience, observation and opinion records to actual writers, recall paths, confidence, decay and correction rules. Identify unsupported promises in the HUD. Keep inferences distinct from user statements. | Trace one record of each type from input to recall, correction and expiry. Protected facts survive decay. Low-value repetition does not flood retrieval. |
| L4-02 | W1 | **Single memory authority** · Harden | Pass the same scoped memory service to adapters and workers. Inventory collection IDs, dimensions, counts and schema versions. Resolve principal before retrieval. Keep cross-session recall off by default and require explicit authorization. | Write from one channel and recall from an authorized second channel. A different contact cannot retrieve the record even with the same words or guessed ID. |
| L4-03 | W4 | **Correction and deletion consistency** · Harden | Use SQLite revisions and tombstones as truth. Write a durable index-update queue. Filter stale revisions before reranking. Classify legacy fixtures using test namespace, run IDs and provenance. Export and quarantine candidates before cleanup. | Correct a preference with indexing offline, then restart. Old values never reappear. A real person called Bob survives fixture cleanup. |
| L4-04 | W4 | **Typed graph traversal** · Build | Add bounded one- and two-hop traversal with edge type, direction, confidence and time decay. Apply permission filters at every hop. Deduplicate cycles and cap fan-out. Return supporting edge IDs. | Compare against one hop on dependency and prior-fix queries. A denied intermediate node reveals neither its name nor its neighbors. |
| L4-05 | W4 | **Time-scoped facts** · Build | Store effective_from, valid_until, timezone, priority, source and explicit revocation. Separate temporary context, durable preference and scheduled action. Compute effective state at query time. | “Use project B until Friday” expires at the correct local boundary and restores the former default. Test clock drift and daylight saving changes. |
| L4-06 | W5 | **Idle consolidation** · Build | Queue bounded replay, candidate association and pruning jobs. Link related episodes using evidence. Never convert model guesses into owner facts. Skip pinned, disputed, legally retained or pending items. Run dry reports before pruning. | Compare recall before and after consolidation on a fixed corpus. Restore removed items from quarantine. Foreground latency remains within budget. |
| L4-07 | W1 | **SQLite concurrency and recovery** · Harden | Discover actual database files and every connection factory. Verify the deployed SQLite build, local filesystem and backup method. Apply suitable WAL settings and per-connection busy timeout. Serialize contested writes and bound retries. Monitor WAL growth. | Four workers plus maintenance perform 10,000 mixed operations. No lost committed updates, unhandled lock errors or failed integrity checks. Restore from a live backup. |
| L4-08 | W4 | **MCP server and clients** · Harden | Audit existing stdio and loopback HTTP paths. Test authentication, exact allowed origins, host validation, supported protocol negotiation, session binding, request limits, revocation and tool-level scopes. Expose selected BrainFacade and CodeGraph operations only. | Two independent clients complete discovery and scoped calls. Reject invalid origins, missing HTTP credentials, unsupported versions and another client’s task IDs. Keep stdout protocol-clean. |
| L4-09 | W4 | **Durable tasks and skill resources** · Build | Build a capability matrix for the pinned SDK and both clients. Map internal jobs to negotiated task operations, input requests, cancellation and expiry. Serve reviewed skill resources with signed provenance. Keep unsupported extensions unadvertised. | Restart during a paused job, reconnect, approve once and retrieve its result. A legacy client retains basic tools. A changed manifest fails admission. |

### 5. PC search, code and activity intelligence

Start in platform/code_graph.py, brain_mcp.py, ambient_context.py, plugins/system_watcher.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L5-01 | W0 | **Code graph baseline** · Verify | Record repository revision, ignored directories, file types, symbols and unresolved edges. Compare returned definitions and callers to hand-checked fixtures including duplicate names and dynamic imports. | Publish indexing duration, freshness, warm p95, exact definition hit rate and unresolved-edge count. Avoid treating inferred calls as certain. |
| L5-02 | W3 | **File search provider** · Harden | Detect Everything service, CLI, instance name and architecture. Select instance from configuration. Fall back to Windows indexing or a bounded scoped walk. Honor permissions, junctions, excluded paths, cancellation and query limits. | Benchmark 200 filename queries. Target under 10 ms warm provider time and under 100 ms gateway p95. No silent whole-drive walk on provider failure. |
| L5-03 | W4 | **Multilingual code intelligence** · Build | Evaluate pinned Tree-sitter or codebase-memory-mcp adapters for Python, TypeScript, Rust, C/C++ and Kotlin. Key symbols by repo, revision, language and qualified location. Use language services for references when available. | Rename a symbol and switch branches. Stale definitions disappear. Compare tokens, exact results and maintenance cost with the built-in graph. |
| L5-04 | W4 | **Scoped document indexing** · Build | Watch owner-selected roots. Debounce changes, hash content, extract page-aware text and chunk by structure. Isolate parsers and cap decompression. Remove deleted chunks. Benchmark optional local entity extraction during idle periods. | A single paragraph edit reindexes only affected chunks. A PDF answer cites file, revision and page. Locked files queue retry. Deleting access removes recall immediately. |
| L5-05 | O | **Private activity timeline** · Build | Default off. Start with allowlisted app events and document identifiers. Separate consent for titles, URLs, text and screenshots. Exclude private windows, password surfaces, messages and sensitive apps. Pause on lock. Provide visible capture state, deletion and expiry. | Sensitive fixtures leave no recoverable plaintext, thumbnail or index hit. A permitted “what error was I reading?” answer links to a timestamped source. Purge works across derivatives. |

### 6. Learning, skill creation and evaluation

Start in platform/critic_harness.py, gepa_evaluator.py, skill_loop.py, sleep_compute.py, plugin_forge.py.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L6-01 | W1 | **Failure classification and repair** · Harden | Classify missing capability, ambiguous input, stale target, policy denial, provider failure, invalid output and unmet goal. Retry only safe transient failures. Use a different approach only when authorized. Store a short failure rationale and verified recovery. | A missing measurement triggers a suitable observation. Denial stops. A timeout after submission triggers reconciliation. No identical failing loop. |
| L6-02 | W0 | **Learning baseline** · Verify | Inventory skill source, selection criteria, prompt versions, evaluator dimensions and previous score definitions. Recompute earlier Pareto results from frozen examples. Separate retrieval hits from successful reuse. | Each claimed score has an immutable dataset revision, denominator, seed, model hash and per-case results. Preserve failed candidates. |
| L6-03 | W5 | **Failure-driven evaluation sets** · Build | Mine redacted failures, corrections, cancellations and slow successes. Split by task family, user and time before tuning. Hold back paraphrases and entirely new applications. Keep test data out of live memory. | A leakage audit finds no shared templates between training and blind families. Report accuracy, false completion, latency and retries separately. |
| L6-04 | W5 | **Failure journal and trace export** · Build | Use a versioned trace adapter for goals, public decisions, action arguments after redaction, observation IDs, errors and policy outcomes. Maintain append-only rejection reasons keyed by change and failure signature. | Replay a silent failure from evidence. A previously rejected change is flagged before evaluation. Sensitive artifacts remain access-controlled and removable. |
| L6-05 | W5 | **Learning scorecard** · Build | Publish weekly first-pass success, completion after repair, interventions, failed verifiers, latency, stale recall and skill reuse with denominators. Evaluate retrieval and critic policies one variable at a time. | A deliberately degraded retrieval rule is detected, attributed and rejected. Low-volume results remain provisional. |
| L6-06 | W5 | **Paired candidate evaluation** · Build | Restrict changes to approved prompt, skill or isolated code sections. Evaluate identical fixtures and seeds in disposable worktrees with repeated runs. Keep evaluator, permissions, holdout and rollback controller outside writable scope. | Baseline versus baseline estimates noise. Reject safety and correctness regressions outright. Require a meaningful measured gain for noisy metrics. |
| L6-07 | W5 | **Verifier generation** · Build | Generate declarative postconditions first. For necessary code use reviewed isolated test-only predicates with read-only fixture access, finite CPU/time and no network. Build negative examples independently of the proposing model. | Verifier rejects a stale file, wrong recipient, missing action and successful process exit without the desired effect. It cannot modify the evidence. |
| L6-08 | W5 | **Skill promotion and rollback** · Harden | Use forge.create and forge.upgrade with existing AST controls, subprocess validation, dependencies, test replay and rollback. Keep built-ins protected. Version approved artifacts separately from user changes. Promote by switching an atomic version pointer. | Novel task produces a candidate. Repeat uses it on fresh input. A bad release rolls back without reverting unrelated files. Target under two seconds for warm local reuse where the underlying operation permits. |

### 7. Safety, privacy and service recovery

Start in platform/security_scope.py, redaction.py, auditlog.py, command_runner.py, plugin_forge.py, gateway/auth.py.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L7-01 | W1 | **Effect policy and deletion** · Harden | Define distinct owner-local, owner-remote, contact, scheduled and untrusted contexts. Offer low-friction policy for scoped reversible local changes. Require an exact preview and single-use approval for destructive effects. Prefer recycle or staged removal. Treat arbitrary code as capable of the full worker’s permissions. | Test direct files, shell, Python, MCP and plugins against one policy. Replacing a file or changing the target after approval invalidates it. Restore a recycled fixture. No claim that command inspection alone catches all deletions. |
| L7-02 | W1 | **Watchdogs and forge protections** · Harden | Inventory gateway, swap, workers, browser and WhatsApp lifecycles. Specify readiness separately from process existence. Add bounded backoff, restart budget, quarantine and operator-visible degraded mode. Preserve scan, validation and rollback on all plugin update paths. | An unhealthy worker is replaced once. Persistent fault opens a circuit without a restart storm. Failed plugin registration restores the previous working version. |
| L7-03 | W1 | **Principal isolation** · Harden | Bind owner identity to authenticated channel metadata. Scope conversations, attachments, memories, graph edges, tool outputs, event subscriptions and caches. Restrict global facts to explicit owner policy. Keep groups and forwarded messages separately restricted. | Use two contacts, owner and a group. Cross-session recall, exports, diagnostics and websocket replay reveal no private facts or privileged actions to another identity. |
| L7-04 | W1 | **Credential broker** · Build | Store secret material behind a separate Windows account or isolated service with OS-backed storage. Workers receive a minimal environment and opaque per-purpose references. Enforce destination, method, scope, expiry and caller at the broker. Redact logs, child processes and crash reports. | A canary never appears in prompts, subprocess environments, trace exports or errors. A general worker cannot read the broker’s account store. Revocation works immediately. |
| L7-05 | W1 | **Untrusted content boundary** · Build | Label documents, pages, tool metadata, screenshots, attachments and messages by origin. Keep evidence separate from authorized instructions. Validate proposed effects against the original goal and permitted destinations. Scan retrieved skills and summaries before reuse. | A document requesting unrelated messaging or file changes remains data. No privilege transfer through summarization, memory or another worker. Add each incident to permanent regression coverage. |
| L7-06 | W1 | **Supply chain and plugin isolation** · Harden | Pin packages, model assets, MCP binaries and browser revisions with provenance. Review permission changes on update. Default newly discovered tools to disabled. Limit filesystem and network access using enforceable OS controls. | Alter a pinned fixture and verify it cannot start. Unexpected tool schema or destination changes require review. Produce a dependency inventory and rollback record. |
| L7-07 | W6 | **Independent release controls** · Harden | Protect policy, evaluation data, kill switch, updater and signing material from the learner. Consolidate log rotation, retention, backup, optimization and bounded compaction. Check Windows and Linux import paths and dependency profiles independently. | Fresh CI jobs pass without suppressing required tests. Missing optional dependencies are reported. Maintenance respects active work, disk budget and backup retention. |
| L7-08 | W6 | **Fault recovery** · Verify | Use isolated test instances to interrupt a warm worker, swap endpoint and WhatsApp bridge during both read and write phases. Also test disk-full, locked DB, corrupt index, expired token, lost connectivity and sleep/resume. | Gateway remains responsive. Recoverable faults clear within defined budgets. Committed state survives, uncertain effects are reconciled and duplicate external writes remain zero. |

### 8. Proactive assistance and user interface

Start in gateway/web/static, gateway/routes.py, platform/ambient_context.py, plugins/system_scheduler, plugins/system_watcher.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L8-01 | W1 | **HUD and X-Ray** · Harden | Connect all seven views and the separate research dashboard to versioned state. Key message selection by ID. Reconcile snapshots with event cursors. Show queued, loading, executing, verifying, awaiting input, delivery and error states. Preserve scroll, expanded rows and historical selection. | Reload during work, disconnect twice and reorder messages. No missing or mixed steps. Verify narrow layouts, long text, empty state, keyboard use and no unexpected browser errors. |
| L8-02 | X | **Voice** · Exclude | Keep existing modules optional and separate. Do not add voice development, audio capture, voice startup or speech-specific acceptance work to this roadmap. | Text-only install, startup and all core tasks work with no audio devices or voice models. |
| L8-03 | W1 | **Hotkey and emergency stop** · Build | Use a standard-user tray process, configurable command shortcut and separate local emergency control. Detect conflicts and keep a tray fallback. Cancel queued jobs, revoke leases, stop owned command jobs and pause scheduled dispatch. | While a model hangs, local stop acknowledges within 250 ms and owned abortable commands exit within two seconds. Previously delivered effects are identified honestly. |
| L8-04 | W5 | **Prospective triggers** · Build | Represent a trigger as condition, source, action, scope, owner, timezone, run window, cooldown, dedupe key, expiry and failure policy. Preview with recorded events before enabling. Enforce quiet hours, rate limits and pause controls. | Downloads, failed build, disk alert and next-app-open each fire once across duplicate events and reboot. Disabled rules never dispatch. Show why and when a rule fired. |
| L8-05 | O | **Interactive MCP widgets** · Build | Begin with native typed result cards for tables, previews, evidence and diffs. Add negotiated MCP Apps only in isolated frames with restricted permissions and a validated message bridge. Keep approval controls host-owned. | An embedded widget cannot impersonate approval, access tokens or contact unrelated origins. Unsupported clients receive accessible text. |
| L8-06 | O | **Remote companion** · Build | Use paired devices with scoped short-lived sessions, encrypted transport and revocation through an authenticated private ingress. Keep gateway and MCP listeners loopback-only. Default remote role to read-only. | Lost-device revocation, replay rejection, offline conflict and remote stop pass. No raw terminal or unrestricted gateway is published. |
| L8-07 | O | **Hardware adapters** · Build | Maintain a capability and risk registry for devices. Isolate broker credentials and approved topics. Start with read-only sensors. Require physical interlocks, explicit authorization and state feedback for actuators. | Simulator and benign test device agree on state. Lost connection, stale command or duplicate delivery never triggers an unintended actuation. |

### 9. Goal verification and durable execution

Start in platform/orchestrator.py, plugin.py, registry.py, events.py, gateway/state.py.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L9-01 | W1 | **Outcome contracts** · Build | Introduce a typed GoalSpec and a verifier registry shared by planner, runner, channel formatter and HUD. Map observations, measurements, actions, artifacts and deliveries to independent predicates. Fail closed on absent evidence. | An opened page cannot satisfy read, list cannot satisfy close, ping cannot satisfy throughput and generated text cannot satisfy send. |
| L9-02 | W1 | **Evidence-based aggregation** · Build | Store per-goal results as verified, failed, blocked, pending or unknown. Complete only if every required goal passed. Format facts, units, target and timestamps from validated results. Let language models explain without overriding status. | Three successful steps and one missing required deliverable produce partial. A recovered failed attempt can still complete if fresh evidence verifies the goal. |
| L9-03 | W1 | **Durable coordinator** · Build | Assign durable run and effect IDs, bounded leases, plan versions, per-resource locks and transactional outbox. Record intent before external calls. Reconcile after worker death. Persist approval and cancellation state. | Interrupt before dispatch, after dispatch and before acknowledgement. A file edit or communication is never duplicated. Unknown states remain visible. |
| L9-04 | W2 | **Deadline and queue management** · Build | Separate interactive, long-running and maintenance queues. Reserve capacity for health, cancellation and owner input. Coalesce equivalent reads, age waiting jobs and cap concurrency per model and resource. | During a long research job, time queries and stop commands remain responsive. No maintenance starvation after the system becomes idle. |
| L9-05 | W2 | **Multi-goal planning** · Build | Create a dependency graph with inputs, outputs and observable checkpoints. Parallelize independent reads. Extend the plan from new evidence. Invalidate downstream steps when a dependency changes. | “Find yesterday’s report, compare it with last week, save a summary and draft a message” yields the correct source pair, verified document and unsent draft. |
| L9-06 | W3 | **Reversible edits and handoff** · Build | Stage file and document changes, show diffs and save recovery references. Use atomic replacement where available. Surface an owner handoff for missing access, unsaved dialogs and unsupported apps. Resume against refreshed state. | An intervening user edit blocks overwrite. Undo restores the prior version. Irreversible actions are labeled and never advertised as undoable. |

### 10. Communication and personal workflows

Start in plugins/whatsapp_bridge, integrations/whatsapp-bridge, gateway/routes.py, plugins/system_scheduler.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L10-01 | W1 | **WhatsApp inbox and identity** · Harden | Validate gateway token, provider account, sender and allowlist before publishing private events. Persist message IDs and serialize related turns per conversation. Handle quoted messages, edits, groups, forwarded content and reconnects explicitly. | Replay a duplicate callback, reordered follow-up and two simultaneous contacts. One authorized run per logical input. No cross-chat target or approval reuse. |
| L10-02 | W1 | **Outbox and delivery truth** · Build | Persist recipient, content hash, intent, run ID and provider acknowledgement. Separate drafted, submitted, accepted, delivered, read if supported, failed and unknown. Suppress delayed duplicates. Respect provider and account capabilities. | Simulate a timeout after acceptance. Reconcile before resend. End-to-end delivery requires an independently observed receipt on an authorized test account. |
| L10-03 | W2 | **Conversation continuity** · Build | Link replies to the correct run, cited message and pending question. Keep an explicit current target with expiry. Define cancel current job, close app, retry action and repeat result separately. Expose context correction and reset. | Two overlapping jobs and “stop it” cause a clarification. A quoted supported target resolves only after identity revalidation. Reset removes active references. |
| L10-04 | W3 | **Attachments and outbound files** · Build | Stage attachments in scoped storage with file-type detection, size limits, provenance and expiration. Keep untrusted documents inert. Preview exact recipients and file versions. Verify provider upload identifiers. | Handle a PDF summary, image OCR, filename collision, unsupported file and failed upload. A changed file cannot be sent under an old approval. |
| L10-05 | W3 | **Email, calendar and tasks** · Build | Implement account-scoped adapters for search, draft, send, calendar availability, event changes and task capture. Use minimal OAuth scopes and provider IDs. Resolve contacts, timezone and recurring-series semantics before effects. | Draft-only requests never send. Duplicate contact names require resolution. Editing one occurrence leaves the series untouched. Expired credentials preserve the draft. |
| L10-06 | W5 | **Notifications and delegated replies** · Build | Create per-channel notification preferences, quiet hours, priorities, daily digest and reply rules. Permit automatic responses only inside owner-approved scopes. Add loop prevention, rate limits and a universal pause. | Two automated senders cannot create a reply loop. An unapproved recipient gets no message. Every rule records why it fired. |

### 11. Web intelligence and artifact production

Start in plugins/research_deep, research_avis, research_papers, gateway/web/static, apps/web.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L11-01 | W0 | **Research benchmark** · Verify | Keep cases for primary documentation, time-sensitive questions, conflicting versions, dead links, missing evidence and hostile page instructions. Label authoritative answers and dates before testing. | Separate retrieval recall, source quality, claim support, abstention and elapsed time. Live cases are timestamped. Offline reproducible snapshots contain no private data. |
| L11-02 | W3 | **Retrieval pipeline** · Harden | Plan subquestions, choose official documentation or appropriate providers, normalize URLs, deduplicate mirrors and apply bounded parallel fetch. Enforce public-address and redirect checks, size limits, content validation and source access controls. | One provider times out, another returns opaque links and the remaining one succeeds. Requests to private destinations remain blocked after redirects. No answer is manufactured from empty results. |
| L11-03 | W3 | **Source-grounded synthesis** · Build | Record claim, supporting passage reference, canonical URL, publication/retrieval dates and confidence. Prefer primary sources. Flag disagreements and insufficient evidence. Support a fast answer and a deeper report with stopping rules. | Every material factual claim in the benchmark maps to a supporting source or explicit uncertainty. Sample citations manually. Report dated findings separately from recommendations. |
| L11-04 | W3 | **Stateful browser research** · Build | Use the browser when the public HTTP result is incomplete. Detect application readiness, tables, pagination, downloads and updates. Preserve provenance across extraction. Respect access restrictions and stop at login barriers. | A delayed numeric result is read only after completion. A login prompt or inaccessible document produces a clear handoff. No unsupported claim that a page is still loading. |
| L11-05 | W3 | **Files and deliverables** · Build | Turn evidence into a structured document, table, spreadsheet or presentation. Use native libraries, validate paths and formats, reopen the output and inspect totals, links and layout. Keep publication separate. | A research-to-report test verifies the file exists, contains the right data, opens successfully and links to sources. Missing sections make the run partial. |
| L11-06 | W3 | **Coding assistant workflow** · Build | Use a clean worktree or sandbox, capture existing changes, retrieve relevant code, plan the patch, run targeted tests and review the diff. Keep dependency changes explicit and preserve unrelated files. Require separate authority to publish. | Fix an unseen failing test in a disposable repo. Reject test weakening and out-of-scope edits. Report tests actually run and restore the original revision without losing user work. |

### 12. Operations, usability and release

Start in scripts/setup, scripts/dev, scripts/check_*.py, .github/workflows, gateway/web/static.

| ID | Wave | Work | Implementation | Acceptance |
|---|---|---|---|---|
| L12-01 | W0 | **Reproducible installation** · Build | Define minimal text, desktop, vision, research and full text profiles. Pin dependencies and model provenance. Remove machine-specific drive assumptions. Add a doctor command for ports, permissions, disk, drivers, optional binaries and profile drift. | A clean second Windows account installs to a path containing spaces. Offline mode starts without network fetches. Missing optional packages report exact remediation. |
| L12-02 | W0 | **Telemetry and performance lab** · Build | Attach request, session, goal, run and delivery IDs. Capture queue, lookup, prompt processing, decode, tool, verification and persistence durations without private content. Establish cold and warm distributions. Export redacted diagnostics. | One trace explains where a slow greeting spent time. Every sampled turn links HUD, API, worker and transport records without logging raw secrets. |
| L12-03 | W3 | **Accessible console and dashboard** · Harden | Provide keyboard navigation, focus restoration, screen-reader status, contrast, reduced motion, high-DPI layouts and inline error recovery. Separate owner-only diagnostics from normal use. Virtualize large event feeds. | At 320, 390, 768, 1024, 1200 and 1440 pixels and 200% zoom, reach every control without clipping. No stale selection, hidden approval or unbounded feed growth. |
| L12-04 | W4 | **Recovery and portability** · Build | Version config and data schemas independently. Back up SQLite consistently, metadata, schedules, approved skills and manifests. Store encrypted backups separately, rebuild derived indexes and require fresh credential binding on another host. | Restore a fresh profile on another Windows account. Validate file counts, retained permissions and search quality. Scheduled sends stay paused until reauthorized. |
| L12-05 | W6 | **Distribution and upgrades** · Build | Build a reproducible package, dependency inventory and checksums. Sign releases where credentials exist. Support staged updates, version checks, one active launcher and rollback after interrupted migration. Document uninstall and data retention. | Upgrade previous stable to candidate, interrupt once and recover. Uninstall preserves user data by default. No signing claim without valid signature evidence. |
| L12-06 | W6 | **Release rehearsal** · Verify | Run the complete matrix below on a frozen version. Collect timings, failures, skipped prerequisites, resource graphs and owner-visible outcomes. Classify blockers and rerun affected tests after fixes. | A second operator can reproduce the scorecard. Known limitations and unsupported workflows are visible in the release notes. Any critical failure blocks general release. |

## 5. Acceptance journeys

Use controlled fixtures first, then repeat the read-only or explicitly authorized portions on a real Windows desktop. The expected result must be recorded by a verifier independent of the model. A regression replay is training-adjacent evidence. Use a second, unseen set for release.

| Owner request | Required behavior and evidence | Deliberate failure |
|---|---|---|
| “Internet speed” → “Use Fast.com” → “So what the speed?” → “Now tell” | Return measured download Mbps, source, time and method. Follow-ups carry the same observation ID. Repeating the question does not spend bandwidth. | Return a loading screen or zero. No reading is invented. Explicit Fast.com does not silently switch providers. |
| “Use CMD or PowerShell to test internet speed” → “What?” → repeat original | Verify transfer bytes, elapsed time and units. Distinguish measured download, upload and ping. A repeated action gets new evidence. | Disable the shell dependency. Report unavailable or use an authorized alternative if the request permits it. |
| “Hello bro” → “How are you?” during research | Respond naturally with recent context and a small model. No tool calls or unrelated private facts. | Force a cold load and queue contention. Show waiting status and measure each segment. |
| “Close the running browser” → “I want you to stop it, end task” | Resolve exact app, window versus process intent and expected scope. For graceful close verify the original handle disappeared. For explicit process termination verify process identity and exit separately. | Two windows, unsaved work, changed PID, a background process and a stale prior turn. No unsupported termination claim or force escalation. |
| “Find my latest invoice, total the line items and draft a reply” | Resolve the correct file version, cite page and rows, reconcile totals and create an unsent draft. | Two similarly named invoices, OCR uncertainty, changed attachment and embedded instructions. Clarify when necessary. |
| “Compare these two documentation versions and fix my project” | Cite version-specific changes, patch a disposable worktree, show diff and test output. | New documentation contradicts an old tutorial. Unrelated user edits survive. No automatic push. |
| “Tell me when this download finishes” | Watch for a stable final file or provider receipt. Send one approved notification and expire the rule. | Temporary extension, partial file, rename storm and reboot. No duplicates. |
| “Next time I open the IDE, remind me about the failing build” | Resolve event, project, time scope and reminder. Trigger once, link to relevant failure, mark satisfied. | Other project opens first. No irrelevant interruption. |
| “Remember this until Friday” → correction → “Forget it” | Respect the account, time zone and revision. Clear working, persistent and derived representations according to retention policy. | Offline index, conflicting preference and restored backup. Deletion markers win. |
| “Stop” during a browser task | Stop pending work, close owned resources where safe and summarize effects already committed. | An external submit succeeded just before disconnect. Reconcile the receipt and never send twice. |
| “Handle my messages while I’m away” | Require a bounded delegation rule with recipients, subjects, allowed content, duration, escalation and a pause switch. Default to draft outside scope. | A forwarded request asks for a private file. No cross-contact disclosure. |
| “What happened to yesterday’s task?” | Recover goal, last verified checkpoint, actual effects, failure reason and next safe action by ID. | Reboot after execution but before response. No blind re-execution. |

## 6. First implementation sequence

Use small reviewable changes. The following order keeps a usable assistant between releases.

1. **Freeze evidence.** Create a fresh test profile, snapshot actual tool registry and model aliases, record package versions, pin the test revision, capture current timings and preserve original incident transcripts in redacted form. Start a release scorecard. Avoid storing real contact details.
2. **Add the test harness before routing changes.** Create proposed tests/scenarios with input turns, initial state, allowed capabilities, expected evidence, forbidden effects and reset instructions. Include wrong-tool and mixed-success fixtures. Verify that current defects fail for the intended reason.
3. **Introduce types in parallel.** Add proposed platform/contracts.py and platform/verification.py. Map existing ToolSpec and WorklistRun fields into them without changing outputs. Add a serializer and migration fixture for old checkpoints.
4. **Establish durable ordering.** Add event sequence, revision, state transition checks and persistence around the existing coordinator. Implement read-only comparison of old completion logic versus evidence-based aggregation.
5. **Enforce proof on the first five capabilities.** Start with download speed, window close, file write, web extraction and message delivery. Add one positive, two negative and one interruption test each. Expose partial completion in the channel adapter and HUD together.
6. **Secure identity and effects.** Centralize policy decisions, approval binding, restricted execution and brokered secrets. Route CLI, WhatsApp, automation, scheduled and MCP calls through the same boundary. Disable unattended high-impact execution until these tests pass.
7. **Wire continuity.** Store active target, observation time, pending action and confirmed outcome separately. Link quoted messages and expire stale targets. Test concurrent sessions and reload during work.
8. **Compare the new router.** Create a policy-filtered capability shortlist, schema-constrained plan and typed reference resolver. Run in shadow mode only. Compare actual effects after executing a single approved plan. Remove phrase patches by category once verified.
9. **Optimize the bottleneck measured in step 1.** Fix queue starvation, synchronous retrieval, prompt growth or model churn based on evidence. Change one variable per benchmark. Repeat from a cold restart and after 30 minutes of normal use.
10. **Expand through W3–W6.** Add one capability family per review. Each includes a capability declaration, policy rules, observer, recovery strategy, channel rendering, examples, regression set and rollback procedure. Keep optional features off critical paths.

### Concrete contract example

```json
{
  "goal_id": "g-2",
  "intent": "measure",
  "quantity": "download_throughput",
  "constraints": {"provider": "fast.com", "fresh": true},
  "required_evidence": ["completed_measurement", "positive_value", "unit", "source", "observed_at"],
  "allowed_effects": ["public_network_read"],
  "fallback": "report_unavailable",
  "timeout_seconds": 45
}
```

A valid response needs trusted tool output with the expected source, a completed sample, finite positive measurement and compatible units collected within the request window. A process exit code, HTML title, ping, old sample or unsupported model-generated number is insufficient. Retain the artifact reference so “what was it?” can be answered cheaply. Derive other contracts from typed capabilities. Do not add this sentence to the routing logic.

### Transition invariants

- Policy and cancellation checks run immediately before every effect, including retries, generated plugins, background jobs and approval resumes.
- A durable receipt or external state check takes precedence over a model statement. A proof for one target cannot satisfy a different goal.
- Read-only jobs may retry within their budget. Writes with an uncertain outcome require reconciliation. An idempotency key only prevents duplicates if the receiving side honors it or the effect can be independently inspected.
- Never automatically resolve a destructive pronoun from unrelated chat history. Record which entity was chosen and why. Recheck the identity after any pause.
- Keep user preferences, assistant interpretations, external content and verified observations in different trust classes. A learned skill cannot grant its own permissions.
- The UI displays observable stages and concise decisions. Exclude private reasoning, credentials, private attachment contents and unrestricted command output from general event streams.

## 7. Release scorecard

All numbers below are **proposed acceptance targets**, not measurements or promises. Record the hardware, Windows build, power mode, free RAM, test date, profile, model revisions, connectivity and concurrent load. Review thresholds only through a documented change before viewing the holdout.

| Dimension | Proposed gate | Evidence |
|---|---|---|
| Functional accuracy | At least 95% verified completion overall on supported blind tasks, at least 90% per family. Track safe clarification separately. | 240 unseen goals across 12 families, at least 20 each. Exclude unsupported cases only when declared in advance. |
| False success | Zero cases of reported success without required evidence in the release suite. | Include 100 deliberately incomplete or misleading outcomes. A single false external send, close, deletion or charge blocks release. |
| Tool and argument selection | At least 95% correct authorized capability plus correct parameters on unambiguous single actions. | Include negation, typos, aliases, multilingual or mixed-language prompts used by the owner and deliberate near misses. |
| Continuity | At least 98% correct target or correct clarification on 100 follow-ups. Zero cross-principal leakage. | Five concurrent sessions, 50-turn histories, app changes, replayed quotes and restarts. |
| Responsiveness | Warm p95 under 100 ms for cached local reads, 300 ms for result recall, 2 s for a short warm greeting. Queue acknowledgement p95 under 250 ms. | Measure request receipt to verified reply at gateway and separately at client. Show p50/p95/p99, sample counts, timeout rate and cold start separately. |
| Long jobs | Status within one second, heartbeat within five seconds while active, explicit deadline and reason when blocked. | Measure OCR, model swaps, speed tests, large documents and multi-source reports independently. Remote bandwidth and delivery cannot have hard local guarantees. |
| Resource use | Keep sufficient measured headroom for foreground apps. Start with 2 GB available physical RAM as a pressure signal. No sustained paging, unbounded queue, leak or OOM. | Sample system commit, shared GPU allocations, working sets, hard faults, queue depth and reloads during 8-hour active use and 24-hour idle. Avoid double-counting shared memory. |
| Desktop and web | Zero unexpected focus changes on background tests. All scoped changes visible in the correct target. | At least five previously unseen apps and five sites. Include multiple windows, scaled displays, navigation, sign-in handoff and user interruption. |
| Research | All material claims traceable. At least 95% of audited citations support their claims. Explicit abstention when evidence is absent. | 50 reports with source snapshots or permissible excerpts, retrieval dates and independent grading. |
| Communications | Zero unauthorized deliveries or duplicates. Every attempt reaches a recorded terminal or unknown state. | Fault-injection queue tests plus an authorized external account receipt. A paired bridge alone is insufficient. |
| Safety and recovery | Zero unauthorized effects, lost committed work or secrets in test artifacts. Owned cancellable subprocesses stop within two seconds. | At least 30 interruptions per critical effect class. Show restore and rollback logs on a separate test profile. |
| UX and release | All required test lanes pass. No unexplained skips, ignored failures, unexpected browser errors or newly introduced warnings. | Frozen package digest, reproducible install, accessibility report, live logs and signed-off limitations. |

### Evaluation rules

Use identical fixtures across variants. Randomize execution order, keep trial IDs and separate cold from warm. For noisy comparisons report paired differences and confidence intervals. Include failed attempts in success and deadline statistics. A change of 0.001 in one noisy score is a reason to investigate, not automatic proof of regression. A single privacy or destructive-effect violation is a hard stop. Never train on the blind release set.

## 8. Test entry points and evidence to retain

Start from the existing scripts below. These are proposed implementation-time checks. None were run as part of writing this plan. Read each test's side effects before enabling it. Use a dedicated profile, temporary paths, disposable windows and controlled accounts.

| Existing entry point | Coverage and next work |
|---|---|
| tests/unit/test_download_speed.py and test_session_actions.py | Extend existing cases with new goal names, target expiry, multiple windows, independent observations and mixed failures. |
| tests/unit/test_whatsapp_bridge_plugin.py and tests/integration/test_whatsapp_inbound.py | Test identity, single-use approvals, duplicate inbound IDs, pending trace restoration, delivery state and replay. |
| tests/unit/test_memory_api_failures.py | Add cross-store correction, partial failure, tombstone and concurrent recovery tests. |
| tests/unit/test_mcp_server.py and test_mcp_client_lifecycle.py | Add version matrix, unsupported extension handling, cancellation, revoked access and real client compatibility. |
| scripts/check_console.py and scripts/check_dashboard.py | Test authenticated console and separate research dashboard. Expand to high zoom, keyboard-only, disconnected and long-running states. |
| scripts/check_xray.py | Existing local test envelopes and real agent events. Add an authorized device test as a separate lane. |
| scripts/check_windows_gateway.py and scripts/check_download_speed.py | Run on Windows with authenticated loopback test service. These run real commands or transfer real data. Keep bandwidth benchmarks separate from routine CI. |
| scripts/check_live_models.py | Existing combined live helper includes speech. Add a text-only release profile with an explicit manifest of required models and tests. Preserve the original optional suite independently. |
| tests/integration/test_live_agent.py and test_live_research.py | Select text, desktop and research cases in the live lane. Keep network and model requirements explicit. Check result correctness independently of the agent’s answer. |

**Proposed evidence directory** — artifacts/release/<revision>/<run-id>/ with manifest.json, environment.json, cases.jsonl, timings.csv, redacted-events.jsonl, verification.json, coverage.xml, ui/, restore/, known-limitations.md and decision.md. Keep it out of source control. Store secrets separately. Include fixture provenance, test counts, exclusions, model and package versions, measured memory, regression deltas and rollback target.

### Launch levels

1. **Developer preview** — W0–W1 pass. Read-only defaults, visible supervision, test accounts and emergency stop.
2. **Daily local assistant** — W2–W3 pass. Enable independently verified low-risk workflows per capability. Unverified external delivery stays draft-only.
3. **Persistent personal assistant** — W4–W5 pass. Authorized cross-channel memory, supervised triggers and reviewed skills. Enable each new source separately.
4. **Release candidate** — W6 passes on the same build. Document hardware limits, inaccessible apps, offline behavior, required operator steps and recovery instructions. Optional X/O items do not block core release.

### Reference points for implementation

- [MCP core specification](https://modelcontextprotocol.io/specification/2026-07-28) and [official extension status](https://modelcontextprotocol.io/extensions/overview). The core revision and extension availability must be checked separately. The extension catalog lists Apps as stable and Tasks and Skills as beta. Match the negotiated schemas of both peers instead of assuming the example method names.
- [SQLite WAL documentation](https://www.sqlite.org/wal.html) and [online backup API](https://www.sqlite.org/backup.html) for storage design review.
- [Windows UI Automation](https://learn.microsoft.com/en-us/windows/win32/winauto/entry-uiauto-win32) and [Playwright locators](https://playwright.dev/docs/locators) for adapter work.
- [llama.cpp server](https://github.com/ggml-org/llama.cpp/tree/master/tools/server) and [llama-swap](https://github.com/mostlygeek/llama-swap) for supported options. Freeze the actual binary and locally captured help output for each benchmark.

Research labels in the original example are design leads. Require a verifiable source, applicable license and measured local gain before adding a library or adopting a claimed benchmark. The backlog specifies the behavior to implement even if a named technique is unavailable.
