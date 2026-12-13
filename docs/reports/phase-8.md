# Phase 8 Report — Legacy Backends + Desktop Automation

- **Date:** 2026-12-13
- **Status:** Complete (real Notepad launch intentionally left behind the safe-mode gate)
- **Plugins:** `plugins/model_backends/`, `plugins/automation_desktop/`
- **Platform:** `platform/chat_backends.py`
- **Tests:** `tests/unit/test_model_backends.py` (14), `tests/unit/test_automation_plugin.py` (14), full suite **109 passed**, gateway e2e **24/24**

---

## 1. Selectable chat backends

`platform/chat_backends.py` defines a small `ChatBackend` contract and a
registry used by the `models.*` tools. No model is imported at module load.

| Backend | Kind | Availability |
|---|---|---|
| `ollama` | local HTTP | Probed at `/api/tags` with a short timeout; offline is reported |
| `kernel` | adapter | Uses the model router attached to `PluginContext.models`; reports "not attached" until Phase 9 wiring |
| `dialogpt`, `phi-1_5`, … | offline Transformers | Requires an explicit local model directory; `local_files_only=True`; missing path is reported, never downloaded |

Legacy scripts remain in `legacy/apps/` and are not imported. They are mapped to
backend config entries instead, so there are no side effects or duplicate model
loads.

### Tools and routes

| Tool | Safety | Description |
|---|---|---|
| `models.backends` | safe | List backends with availability and reasons |
| `models.generate` | caution | Generate with the selected backend (gated by `enabled`) |
| `models.status` | safe | Plugin state and registry summary |

REST: `GET /api/models/backends`, `GET /api/models/status`,
`POST /api/models/generate`. Event: `models.generated`.

## 2. Desktop automation

`plugins/automation_desktop` wraps `skills/desktop_control.DesktopControlModule`
with the operational safety layer:

1. **Disabled by default**, and `safe_mode: true` by default (actions are
   simulated and logged, not executed).
2. **Explicit arming.** `automation.arm` requires `approved=true`, resets the
   step counter and may set a session budget.
3. **Hard step limit.** `automation.act` refuses once `steps >= max_steps`.
   `automation.run_plan` is additionally capped by `max_plan_steps`.
4. **Kill switch.** `automation.disarm` blocks every subsequent action and is
   re-checked between plan steps.
5. **Bounded screen→act loop.** `automation.run_plan` executes an explicit list
   of actions, takes a screenshot after each step (configurable), stops on the
   first failure or disarm, and emits `automation.step` /
   `automation.plan_complete`.
6. **Audit without secrets.** Every action is written to
   `data/logs/automation_audit.jsonl`; typed text is stored as `[N chars]`, never
   the content.

| Tool | Safety | Description |
|---|---|---|
| `automation.status` | safe | Arm state, step budget, controller availability |
| `automation.arm` | dangerous | Start a bounded, approved session |
| `automation.disarm` | safe | Kill switch |
| `automation.screenshot` | caution | Capture screen/region to `data/screenshots` |
| `automation.act` | dangerous | One click/type/key/window action |
| `automation.run_plan` | dangerous | Bounded multi-step plan with screenshots |
| `automation.list_windows` | caution | Read-only window inventory |

REST: `/api/automation/{status,arm,disarm,screenshot,act,run_plan,windows}`.

## 3. Verification

| Check | Result |
|---|---|
| Unit suite | **109 passed** (28 new) |
| Gateway e2e | **24/24 passed** |
| Real controller probe | screen 1920×1080, pywin32 available, 4 windows listed |
| Safe-mode dispatch | `click` and `type_text` return success without touching the desktop |
| Step limit | 2 actions executed, third blocked |
| Kill switch | disarm blocks the next action |
| Plan cap | 3 steps capped to 2, `stopped_reason=step_limit` |
| Failure stop | failing click stops the plan after one step |
| Audit | typed text absent; `[21 chars]` recorded |
| Offline backends | Ollama/legacy models report `available: false` with reasons |

## 4. Configuration

```yaml
model_backends:
  enabled: false
  default: ollama
  ollama: {host: http://localhost:11434, model: qwen2.5:3b, timeout: 120}
  legacy:
    - {name: dialogpt, model: microsoft/DialoGPT-small, path: models/legacy/dialogpt}

automation_desktop:
  enabled: false
  safe_mode: true
  require_approval: true
  max_steps: 20
  max_plan_steps: 20
  screenshot_dir: data/screenshots
  audit_log: data/logs/automation_audit.jsonl
```

## 5. Honest limitations

- **Real Notepad launch was not executed.** `safe_mode` stays `true` by
  default; the real `launch_application` path is unit-tested with a fake
  controller and exercised read-only against the real desktop controller.
  Setting `safe_mode: false` enables real input after `automation.arm`.
- **Legacy model weights are not present**, so those backends correctly report
  unavailable. Point `path` at a local model directory to enable one.
- **The kernel router is not attached to the plugin context yet**; the adapter
  exists and reports that fact. Phase 9 wires the model router.
- **UI backend selector not built.** The API supports selection; the React app
  still needs a picker and a generate call.
- **No duplicate config/DB removal.** Nothing was deleted in Phase 8; retirement
  needs its own audit to avoid destroying live state.

## 6. Next: Phase 9 — Hardening and release

1. Wire the model router into `PluginContext.models` and expose the deferred
   deep-research loop.
2. Docker Compose profiles and `jarvis doctor` expansion.
3. Smoke tests, docs, changelog, backup/restore, `v1.0.0`.
