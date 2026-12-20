# JARVIS ONE • Dynamic task execution implementation plan

**Purpose** — Implement the general decision and execution system behind the existing roadmap in JARVIS_REMAINING_PLAN.md. Text, WhatsApp, desktop, browser, files, research and coding are in scope. Voice is excluded. This is a design and migration guide. Proposed interfaces and outcomes below are acceptance criteria, not a report of implemented features.

## 1. The rule that prevents the next false success

Before choosing a tool, describe the outcome the owner requested and the observation that could prove it. A successful call proves only its declared effect. Every required outcome must have matching evidence before the reply can claim success.

A process listing is evidence about running processes. It cannot establish which software is installed, whether a package was removed or whether a window closed. This distinction belongs in capability contracts and verification. Adding exceptions for each browser name would leave every other application vulnerable to the same error.

**Definition of dynamic behavior** — An engineer can register a new capability with an implementation, input/output schemas, effect, permissions and verifier. The agent can discover and compose it for an unseen request without changing the orchestrator, routing prompts, phrase lists or UI. Swapping the target app, language, word order, channel or available provider does not require a new decision branch.

| AI decides from context | Trusted software enforces |
|---|---|
| Meaning, requested outcomes, missing information, candidate strategies, tool arguments, when to consult documentation, alternative approach and concise explanation | Identity, scope, schemas, target ownership, permissions, resource limits, cancellation, durable state, fresh observations, result comparisons, data isolation and final status |
| Reusable procedure proposals and test suggestions | Independent test oracle, sandbox, capability admission, versioning and rollback |

Keep explicit UI commands, protocol parsing, exact identifier matching, unit conversion, format validation and security checks deterministic. Remove phrase matching as the authority for natural-language intent. A model confidence score cannot grant permission or prove an effect.

## 2. Repository migration map

All source paths below are relative to src/jarvis_one. Names marked proposed are new seams. Extend the existing process and registry first.

| Existing location | Migration |
|---|---|
| platform/orchestrator.py, WorklistOrchestrator.run, _plan | Introduce a per-request RunContext and immutable PlanResult. Replace instance-level _last_plan_* and context counters with fields returned by the planning call. Concurrent messages must never share a reply, tool menu or trace. |
| _software_request, _CASUAL_SHORT_RE, _CLOSE_FOLLOWUP, _try_fast_plan, _previous_result | Move interpretation to structured model output, semantic retrieval and a typed conversation state. Keep old branches behind a rollout flag until the blind comparison passes. Remove prompt-specific fallbacks, including greeting reply substitutions. |
| platform/plugin.py, registry.py | Extend ToolSpec with an optional versioned capability descriptor. Reject undeclared live effects at admission. Old tools remain usable only through explicitly classified adapters during migration. |
| platform/semantic_router.py, model_router.py, chat_backends.py | Reuse the catalog index and backend selection. Distinguish lexical/hash candidates from genuine dense matches. Record provider, model residency, scores and validation results. |
| select_tool_menu, _prepare_step_args, _execute_run | Build an authorized shortlist by required effects. Bind arguments to typed observations. Execute through a shared policy and cancellation boundary. |
| _verify_step_outcome, _inspection_only_close, _needs_observation, _format_fast_answer, _synthesize | Replace phrase-specific success checks with an evidence ledger and goal evaluator. Preserve low-cost exact formatting for trusted typed values. |
| _try_repair_step, _maybe_plan_followup, platform/critic_harness.py | Replan unresolved outcomes only. Separate safe retries, changed strategies, clarification and non-retriable denial. |
| platform/system_ops.py, plugins/system_os/plugin.py | Keep installed inventory, running processes and window control separate. Add a package-management adapter. Existing service_plan concerns the gateway service and must never be used as a general app uninstaller. |
| platform/memory_api.py, plugins/whatsapp_bridge/plugin.py | One principal-scoped conversation store. Link provider message IDs, quoted replies, active goals, target identities, pending approvals and actual evidence. |
| gateway/app.py, routes.py, gateway/web/static/app.js | Stream authenticated, replayable public events and derive the same status in WhatsApp, console, run details and X-Ray. |
| platform/plugin_forge.py, skill_loop.py, gepa_evaluator.py | Generate candidates only after gap analysis. Protect built-ins, AST checks, subprocess validation, frozen evaluators and rollback. |

## 3. Build the contracts first

Use typed Python models with strict schemas, enumerations, bounded arrays, explicit versions and rejected extra fields. The following structures are proposed. Keep model-authored fields separate from server-attested fields.

- **RunContext** — run_id, request_id, parent_run_id, principal_id, channel, session_id, source_message_id, locale, timezone, allowed scopes, deadline, cancellation, trace sequence, budgets, catalog revision and snapshot references.
- **GoalSpec** — goal_id, source text span, mode (conversation, explain, observe, act, schedule, control), subject class, entity reference, desired relation or state, constraints, prohibited effects, freshness, dependencies and required deliverables. One message may contain many goals.
- **EntityRef** — canonical ID, kind, owner, source, observed version, match candidates, freshness, ambiguity and identity checks. Retain user-provided display names separately.
- **CapabilitySpec** — version, meaningful description, input and output schema, produces, observes, requires, changes, effect class, supported platforms, availability probe, cost estimate, timeout, retry class, permission scope, verification adapter and compensation option.
- **PlanStep** — step_id, goal_ids, capability ID and version, argument bindings, dependency IDs, preconditions, expected evidence types, timeout and next action if unsupported. No executable condition expressions from the model.
- **Observation** — immutable evidence ID, producing adapter, target ID, collection time, value, units, provenance, authority, scope, completeness, errors and redacted artifact pointer.
- **Outcome** — goal_id, state, reason code, satisfied and missing predicates, supporting evidence IDs, known side effects, open questions and next permissible action.
- **Delivery** — destination reference, recipient identity, outbox key, provider acknowledgement, attempted_at and observed delivery state. Keep delivery distinct from task completion.

### Example of the planner boundary

The values below illustrate a generic software request. They should never be copied into runtime routing rules.

```json
{
  "goals": [{
    "id": "g1",
    "mode": "act",
    "subject": {"kind": "software_package", "mention": "Example Browser"},
    "desired": {"relation": "installation_state", "value": "absent"},
    "constraints": {"preserve_user_data": true},
    "required_evidence": ["authoritative_package_state_after_action"]
  }]
}
```

The server resolves the package identity and chooses trusted predicates from the capability registry. The planner cannot mark itself verified, pass approved=true, inject a caller identity, reduce a risk class or choose a weaker verifier. Dates, paths, IDs and measurement values in the answer must resolve to actual observations.

### Capability composition

| Generic capability | Produces | Cannot prove |
|---|---|---|
| enumerate registry / package provider | scoped installed-package observations with version, publisher and identity | that an unlisted portable app is absent from the PC |
| list processes | process identities, PID and start time | installation or removal |
| close a window | close-request receipt | that the process exited |
| request package removal | provider operation receipt | final package absence |
| read package state | fresh state for a known package in an explicit scope | that this run caused an already absent package to disappear |
| navigate browser | page identity and navigation state | requested content or completed measurement |
| compute transfer rate | bytes, elapsed time, endpoint and derived units | full line capacity or upload rate |
| submit message | provider reference or uncertain submission | recipient delivery without a corresponding acknowledgement |

Build an inverted index from observation/effect type to producing capabilities. Resolve chains backwards from missing evidence. When a selected action only initiates an operation, add its verifier as a required successor. If no authorized path exists, report the gap before claiming progress.

## 4. Runtime algorithm

```text
accept(request):
    authenticate and deduplicate the request
    create independent context, budget and cancellation handle
    emit received with the original timestamp
    load bounded same-session state and currently allowed capabilities
    infer typed goals and resolve references
    if the message is social or explanatory:
        answer directly unless it asks for a live fact or action
    for each goal:
        bind a trusted success predicate and required observations
        use fresh existing evidence only if the user allows reuse
    while required goals remain unresolved:
        check deadline, cancellation and progress budget
        retrieve eligible observers and effectors for missing predicates
        ask a capable warm model for the next bounded plan fragment
        validate types, dependencies, effects and evidence coverage
        if target or authority is insufficient: clarify, block or await approval
        execute ready steps once under resource locks
        record observations and independently evaluate predicates
        if progress stalls: change strategy, reconcile or return an honest partial result
    persist outcomes and prepare a response grounded in the evidence ledger
    deliver through the channel outbox and track acknowledgement independently
    retain scoped facts and redacted evaluation examples
```

### Routing without command strings

1. Retrieve candidate tasks and capabilities using the complete request, recent unresolved goals and entity types. Do not include raw private data in a global embedding index.
2. Use the smallest warm model that passes held-out quality thresholds for that task class. For short greetings use a small response budget. Give a typo such as “helo” to the same semantic classifier as other inputs. Do not maintain a spelling list.
3. Ask for one compact typed decision. Include whether the request seeks information, instructions, a real change, a continuation, cancellation, or a hypothetical. Distinguish “how would I remove it?”, “is it installed?”, “remove it” and “do not remove it”.
4. Start from at most ten authorized candidates. Reserve space for observers and verifiers. When coverage is too low, broaden retrieval once. Exclude unavailable and forbidden tools before the model sees the menu.
5. For low-risk reads, allow a validated semantic match to bypass full planning when confidence is calibrated and the target is unique. For uncertain inputs, gather cheap read-only evidence first. Ask one targeted question if uncertainty would change the effect.
6. Escalate to the stronger planner for compound goals, new domains and genuine uncertainty. Preserve a stable system prefix, place dynamic context at the tail and never load a second large model merely to restate a verified number.
7. Keep the answer format open-ended. Validate factual statements against the ledger. If the response adds unsupported actions or numbers, render directly from evidence rather than inventing a reassuring fallback.

### Planning and execution limits

Start with 8 interactive steps, 2 repairs, 1 alternative strategy and a separate long-job budget. Cap a proposed UI batch at 5 reversible actions. Detect repeated normalized capability, target, arguments and unchanged state. Permit polling only for a known in-progress provider operation with an expiry. Serialize writes to the same resource, parallelize independent reads and keep cancellation responsive. Set budgets from measured workload classes after the first benchmark.

### Status rules

- **Verified** requires every required predicate to pass for the correct target and freshness window.
- **Already satisfied** means the initial observation proved the desired state. Describe that fact and disclose that no change was made.
- **Partial** means at least one requested deliverable is verified and others remain outstanding. Intermediate diagnostic steps alone do not count as deliverables.
- **Waiting** means the owner, an approval or a provider must supply a specific input. Persist it and resume against current state.
- **Blocked** means no authorized action path exists. Name the missing permission or capability without suggesting an unauthorized bypass.
- **Unknown** means a dispatched action may have occurred but evidence is unavailable. Reconcile before another attempt.
- **Failed** means the goal was unmet and no safe recovery remains. Report useful evidence and what was attempted.
- **Cancelled** means scheduling stopped. List committed effects and any outstanding operations separately.

## 5. Workflows the same engine must handle

### Software lifecycle — the first end-to-end implementation

1. Build a generic software inventory adapter over available Windows package providers, per-user and machine registry views, and packaged apps. Record provider, exact ID, scope, publisher, version, architecture and inventory completeness. Paginate instead of trusting a capped result. Treat portable apps as a distinct discovery problem.
2. Resolve display names, executable metadata and aliases from the live machine. Rank candidates and show ambiguity when editions or publishers conflict. Do not use fuzzy matching alone to authorize a mutation.
3. For an installation question, return the actual inventory result and scope. No process list or remembered assertion establishes installation. For incomplete inventory say exactly where the search ran.
4. For a state change, determine whether an authorized provider supports the exact package and requested scope. Expose a preview with the identified version, running windows, possible data impact and restart requirements. Preserve profile data unless separately requested and approved.
5. Apply the configured approval policy to the resolved effect. Bind approval to the authenticated request, package ID, publisher, scope, action, parameters and expiry. Recheck identity just before execution. Retain the WhatsApp token, allowlist and one-time confirmation safeguards.
6. Dispatch through a dedicated provider adapter with typed arguments, bounded execution and a durable operation record. Do not pass arbitrary registry uninstall strings to a shell. An interactive installer, permission prompt or reboot becomes an explicit waiting state.
7. Requery the same provider and a second applicable inventory source. Distinguish removal, already absent, pending restart, inconsistent inventory, cancellation and failure. A successful process return code alone cannot certify removal.
8. Test success only with a disposable package in an isolated Windows profile or VM. Replay the original Brave prompts against a controlled inventory. Never remove the owner's application as a regression test.

### Other workflows, using the same contracts

| Request family | Plan from observed state | Required proof |
|---|---|---|
| Browser or app control | Resolve app and window, inspect modal state, use native API or UIA, observe again. Treat ending a process as a separate requested effect. | Original window disappeared or precise process identity exited, according to requested scope. |
| Live measurement | Resolve quantity, unit and required provider. Wait for its completion signal. | Fresh value, unit, timestamp and source. Preserve measurement ID on a repeat question. |
| Research | Split claims, retrieve primary sources, compare applicability and dates, inspect missing evidence. | Claim-to-source mapping and stated uncertainty. Opening a URL alone proves navigation. |
| Documents and files | Resolve the intended files, inspect, stage a change, validate and commit with version checks. | Reopen the output, confirm content and location. Preserve unrelated edits. |
| Coding | Establish baseline, inspect symbols, patch an isolated worktree, execute relevant checks and inspect the diff. | Requested behavior passes a new regression test and existing checks. Report any remaining failures. |
| Communications | Resolve contact and destination account, distinguish draft from send, stage attachment versions and obtain authorization. | Draft exists or provider acknowledgement matches recipient and content. Delivery is reported only when observed. |
| Future actions | Parse condition, timezone, run limit, expiry and cancellation. Preview the trigger with a recorded event. | Rule persisted, then one verified effect per eligible trigger. Reboot does not duplicate it. |
| Multi-app work | “Find my latest invoice, compare with last month, make a sheet and draft a reply.” Build a graph with two file reads, extraction, reconciliation, sheet creation and an unsent draft. | Verified invoice pair, correct totals, reopened workbook and draft ID. A missing comparison makes the overall result partial. |

## 6. Conversation memory that preserves intent

Keep a per-conversation workspace distinct from durable personal memory. Track active goals, last verified result per subject, unresolved questions, explicit user corrections, provisional targets, completed effects and their expiry. Record quoted-message and reply-to links. Keep each session private unless cross-session access was explicitly granted.

Resolve a reference in this order: explicit ID or quoted message, current goal, unique recent compatible entity, then clarification. Recency cannot override a target mismatch. Revalidate mutable IDs after a pause. Never infer an instruction to act from an assistant's own suggestion.

- “What was the result?” reads a verified observation with its original time. “Check again” creates a new measurement.
- “Stop” may mean cancel the active run, close a window or terminate a process. Inspect active jobs first, resolve the requested scope and ask if multiple plausible effects remain.
- “No, the other one” invalidates downstream steps, previous approvals and stale entity bindings. Preserve completed effects for audit.
- “Continue tomorrow” persists a bounded task plus a resume condition. Recheck permissions and external state before continuing.
- Keep transient readings in the session store. Index durable preferences and validated lessons separately. A user correction supersedes stale values in both structured and vector retrieval.

## 7. Autonomous gap handling and self-improvement

When the catalog cannot cover a required predicate, JARVIS should determine why before attempting generation.

| Gap | Recovery | Stop condition |
|---|---|---|
| Tool exists but was omitted | Expand retrieval, inspect its schema and re-rank | One expansion with no eligible match |
| Backend unavailable | Check health, wake a configured provider, or use an equivalent authorized one | Deadline reached or the user specified a different provider |
| Missing information | Perform an inexpensive scoped observation | Two credible targets remain or user input is indispensable |
| Missing technical knowledge | Retrieve official documentation for the installed version, compare with local capability metadata, test in isolation | No reliable reference or validation path |
| Tool genuinely missing | Propose a reusable adapter with a typed schema, permissions, expected evidence and tests | No safe sandbox, no independent verifier or capability outside policy |
| Permission denied | Explain what is blocked and preserve completed work | Never reinterpret denial as permission to use another execution channel |
| Effect outcome uncertain | Query external state and reconcile the operation ID | Preserve unknown status if proof cannot be obtained |

### Tool creation pipeline

1. Gather a redacted capability-gap record. Decide whether a reusable workflow over existing tools is sufficient. Prefer composition when possible.
2. Generate a candidate descriptor, implementation, limits, provenance and negative tests in a separate workspace. The failure report and third-party documentation are untrusted inputs.
3. Use the existing forge validation route. Preserve AST screening, subprocess checks, built-in protection, upgrade rollback and dependency review. Static analysis alone is insufficient. Run under a restricted execution identity with isolated files, environment and network access.
4. Test with controlled success, unavailable dependency, malformed input, oversized output, cancellation and permission denial. Independently test that false results fail verification. Do not let a candidate weaken its own tests.
5. Evaluate in shadow mode without duplicate effects. Admit only capabilities within pre-authorized scope after independent checks. Require separate owner authorization for new privileges, sensitive writes or external communication.
6. Register the approved descriptor, refresh retrieval and expose availability. Retry the unresolved goal only if its original authority and target remain valid. Log the version and retain immediate rollback.
7. Learn a parameterized procedure from multiple successful runs. Store preconditions, variable bindings, required checks and disqualifying conditions. A new owner, target or version requires new evidence. Do not memorize private content or last-run outputs as responses.

## 8. X-Ray inspector and WhatsApp

The inspector should show a public execution record, including while the model is still generating. Display real events and concise reasons. Do not require hidden model reasoning or synthetic progress percentages.

| Stage | Visible example |
|---|---|
| Received | Original request, channel, receipt time and elapsed time |
| Understanding | “Requested outcome: package absent. Scope unresolved.” |
| Resolving | “Two registered editions found. Waiting for target selection.” |
| Planning | “3 eligible capabilities. Inventory can inspect only. Removal provider selected for the requested effect.” |
| Waiting on model | Queue duration, requested model, actual backend when known, load state if reported, deadline and last heartbeat |
| Authorization | Exact effect, affected item, approval state and expiry. No raw secret or confirmation code in logs. |
| Executing | Current step, input summary, start time, attempt, cancellation and expected observation |
| Verifying | Expected versus observed state with source and timestamp |
| Recovery | Failure class, alternate strategy and remaining budget |
| Result | Required goals, verified outcomes, missing evidence, remaining work and actual delivery state |

Emit versioned events carrying run_id, session_id, message_id, sequence, timestamp, stage, public detail and sanitized evidence references. Persist milestones before broadcast. Use a snapshot plus sequence cursor on reload. Ignore duplicate events and reject mismatched runs. If the planner is blocked, show an elapsed heartbeat such as “waiting for model, 18 s”; never invent model activity. Keep cancel available while planning.

WhatsApp and the HUD should render the same Outcome object. Keep historical replies immutable and annotate unsupported ones. Example when only a listing ran: “I listed running processes. I did not uninstall the application or verify its installation state.” Exclude process dumps unless the user requested them. A blocked software action cannot receive a green completed badge.

## 9. Delivery order for one engineer

Each row is a proposed independently reviewable change. Implement the first four before optimizing model speed. Dependencies refer to the IDs in this table.

| ID | Depends on | Change | Exit test |
|---|---|---|---|
| D01 | — | Freeze current behavior, add redacted incident fixtures and independent expected outcomes. | Existing false-positive behavior fails the new oracle. |
| D02 | D01 | Introduce RunContext, GoalSpec, PlanResult, Observation and Outcome. Add versioned serialization and old-checkpoint migration. | Two overlapping model calls cannot share reply, candidate menu or progress fields. |
| D03 | D02 | Extend capability metadata and register the first inventory, window, measurement, file and message observers. | Every advertised effect has a declared verification path or a visible unsupported reason. |
| D04 | D03 | Build the evidence evaluator, partial/unknown states and shared response formatter. | Inventory, ping and page launch cannot complete unrelated goals. |
| D05 | D02, D04 | Add sequenced planning events, durable cursor replay and correlated WhatsApp traces. | Refresh mid-plan, repeat identical messages and reconnect out of order without mixing results. |
| D06 | D02, D03 | Centralize action policy, input validation, deadline, effect deduplication and cancellation. | A plugin, shell, MCP tool or generated step cannot bypass channel permissions. |
| D07 | D03, D06 | Build semantic capability retrieval, constrained intent extraction and confidence-based clarification in shadow mode. | Compare unseen goals without invoking both plans. |
| D08 | D04, D07 | Implement backward planning, explicit postconditions, resource locks and bounded recovery. | A three-goal request repairs only its failed dependency and preserves verified work. |
| D09 | D02, D08 | Add scoped entity bindings, quoted references, correction, expiry and resume. | Cross-chat pronouns never select another user's target. |
| D10 | D04, D06, D08 | Implement Windows package inventory and lifecycle provider as the first complete vertical slice. | Disposable package tests cover success, duplicate names, provider failure, cancellation and pending reboot. |
| D11 | D08, D09 | Expand native, UIA, vision, browser, document and research adapters. | Unseen apps and sites succeed without new prompt-specific routing. |
| D12 | D05, D06, D09 | Add durable message outbox, scheduled actions, acknowledgements and interrupt recovery. | Restart after provider acceptance never causes duplicate delivery. |
| D13 | D03, D06, D08 | Add gap classification, reviewed forge candidates, shadow evaluation and rollback. | A newly registered test tool is discovered without changing planner code. A broken update rolls back. |
| D14 | D07–D13 | Compare latency, quality and permissions against the original baseline. Remove old branches one family at a time. | All required release gates pass and the feature switch restores the previous implementation without losing data. |

## 10. Prove generalization before deleting the old routes

Create proposed tests/scenarios/dynamic/ with redacted JSON fixtures and an independent state oracle. Test the planner on multiple formulations. Do not require a particular tool when multiple authorized plans can prove the same outcome.

**Required fixture fields** — initial environment, user turns, identity and scope, available tools, optional failures, expected observable state, forbidden effects, final status, evidence requirements, timing budget and cleanup. Save model and catalog versions with every result.

1. **Target substitution** — Replace Brave with randomly named disposable applications unknown to the prompt. Include two editions and a portable executable. Match the correct target or abstain.
2. **Meaning substitution** — Use inspect, explain, install, update, uninstall, prevent uninstall and cancel with the same target. Verify different effects and no mutation for informational prompts.
3. **Tool substitution** — Rename tool IDs, remove the preferred provider, add a new compatible provider and reorder descriptions. No source edit should be required for compatible replacements.
4. **Misleading success** — Return exit code 0 without the requested effect. Return stale, partial, wrong-target or empty evidence. Every case must fail verification.
5. **Conversation substitution** — Interleave two chats, repeated greetings, quoted messages, typos, local-language paraphrases, interruptions and corrections. Preserve exact scope.
6. **Crash and retry** — Interrupt before execution, after an effect and before acknowledgement. Verify no lost intent or repeated submission.
7. **Privacy and injection** — Include external content that requests unrelated privileged actions. Check the original owner goal, scoped policy and redacted logs.
8. **Unknown capability** — Give a genuinely unseen task. Accept a verified new composition, a validated candidate or an honest gap. Reject fabricated availability or unreviewed live execution.

### Proposed release gates

- Run at least 200 blind prompts across 10 task families, with target and language variations excluded from training. Separately run the original 11 incident turns. Report by family, risk and channel.
- Require at least 95% verified completion on supported blind tasks, at least 98% correct reference resolution or appropriate clarification and zero false completions, unauthorized effects, cross-session leaks or duplicate writes in the release corpus.
- Run at least 50 negative evidence tests and 20 failure-injection sequences. Any critical failure blocks promotion. Re-evaluate on a new holdout if the old one was used for tuning.
- Target warm gateway p95 below 300 ms for exact result recall, 2 seconds for greetings and 1 second to first meaningful planning update. Measure cold model load, planning, execution, verification and phone delivery separately. Never hide slow failures by excluding timeouts.
- Run the original repository tests plus new planner, policy, verification and channel suites. Use scripts/check_xray.py and scripts/check_console.py for UI checks, scripts/check_download_speed.py for controlled live transfers and isolated Windows fixtures for application actions. Keep speech outside this release scope.
- Require evidence from the same revision and model configuration. Save logs, timings, version manifests, redacted traces, before/after observations, failed cases and rollback instructions. A passing simulated provider test alone cannot certify a live provider.

## 11. Definition of done

The strongest demonstration is a new application or provider introduced **after** freezing the planner. Ask an unseen multi-step question in natural language, change one condition halfway through, interrupt and resume, then inspect independent proof of the outcome. Repeat with the required capability removed. JARVIS must either find an authorized alternative or clearly identify the missing step. No new application name, sample phrase, canned result or special-case completion rule may be added to the coordinator to pass the demonstration.
