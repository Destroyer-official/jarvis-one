# Plugin Authoring

A plugin is a Python package under `src/jarvis_one/plugins/` that implements
`JarvisPlugin` and exposes `ToolSpec` entries. Discovery is automatic: the
registry imports every non-underscore package in `jarvis_one.plugins` and
registers concrete subclasses.

## Minimal plugin

```text
src/jarvis_one/plugins/echo/
├── __init__.py
├── plugin.py
└── README.md
```

```python
# plugin.py
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec


class EchoPlugin(JarvisPlugin):
    name = "echo"
    version = "1.0.0"
    capabilities = ("demo",)

    async def setup(self, context: PluginContext) -> None:
        self.context = context

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="echo.say",
                description="Return the text unchanged.",
                handler=self._say,
                parameters={
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
                safety="safe",
                category="demo",
            )
        ]

    async def _say(self, text: str) -> dict:
        return {"text": text}
```

```python
# __init__.py
from .plugin import EchoPlugin

Plugin = EchoPlugin
```

That is enough for:

- `registry.discover()` to find it;
- `ensure_tool("echo.say")` to set up only this plugin;
- the gateway, CLI and MCP bridge to call it.

## Rules

1. **Lazy setup.** `setup()` should parse config and create clients, not load
   multi-gigabyte models. Load weights on first tool use. One capability must
   never trigger an unrelated download.
2. **Honest failure.** Return `{"available": False, "reason": "..."}` when a
   dependency, model or service is missing. Never return fake success.
3. **Safety level.** `safe` runs freely; `caution` and `dangerous` require
   explicit approval in the gateway/policy layer. Mark write actions
   `dangerous`.
4. **Bounded input.** Validate and cap numeric inputs (steps, counts, sizes).
   Reject actions outside an allowlist rather than passing through.
5. **Secrets.** Read from environment or `.env`; never log tokens, cookies or
   typed text. Use `platform/redaction.py` before writing audits.
6. **Events.** Publish meaningful events (`vision.detected`, `automation.step`)
   through `context.events`; swallow publish failures.
7. **Teardown.** Close clients and stop background tasks in `teardown()`.

## Configuration

Add a section to [`configs/jarvis.yaml`](../configs/jarvis.yaml) and an entry
to [`configs/plugins.yaml`](../configs/plugins.yaml):

```yaml
# jarvis.yaml
echo:
  greeting: hi          # every key can be overridden: JARVIS__ECHO__GREETING

# plugins.yaml
plugins:
  echo:
    enabled: true
    category: demo
    safety: safe
```

Enablement is enforced per plugin: the registry discovers every plugin
package, and each plugin's setup/tool handlers honour its `enabled` flag
and approval gates (a few read-only tools answer while disabled — check
the plugin's own status). Treat `enabled: false` as advisory, not a hard
security boundary.
Prefer reading your section without creating it on import.

## Tests

Add `tests/unit/test_echo_plugin.py` with a fake context:

```python
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext

context = PluginContext(settings={"echo": {}}, events=EventBus())
```

Cover: discovery, declared tools, the disabled gate, missing-dependency
behaviour, approval denial, input limits, and audit content when applicable.

## Gateway routes

A tool is reachable over REST only when a route calls it. Use the lazy resolver
so the owning plugin is set up on first request, and return the tool payload
unchanged so `available: false` and `decision` fields survive to the client:

```python
@router.post("/api/echo/say")
async def echo_say(req: EchoRequest):
    tool = await _get_plugin_tool("echo.say")
    if tool is None:
        raise HTTPException(status_code=503, detail="Echo plugin not available")
    return await tool.handler(text=req.text)
```

Keep approval fields (`approved: bool = False`) in the request model and pass
them through; never hard-code `approved=True` in a route. If you add a UI
surface, read the same route rather than duplicating policy in JavaScript.
`src/jarvis_one/gateway/web/static/` is the static console: plain files served by the
gateway with no build step.

## Reference plugins

| Plugin | Pattern |
|---|---|
| [`security_burp`](../src/jarvis_one/plugins/security_burp/plugin.py) | MCP client, scope policy, approval + redacted JSONL audit |
| [`automation_desktop`](../src/jarvis_one/plugins/automation_desktop/plugin.py) | Arm/disarm, hard step budget, kill switch, screenshots |
| [`model_backends`](../src/jarvis_one/plugins/model_backends/plugin.py) | Lazy optional backends with per-backend status |
| [`research_deep`](../src/jarvis_one/plugins/research_deep/plugin.py) | Approval-gated network research, worker-thread model calls, timeout |
| [`vision_yolo`](../src/jarvis_one/plugins/vision_yolo/plugin.py) | Weight discovery, honest `available`, image handling |
| [`system_os`](../src/jarvis_one/plugins/system_os/plugin.py) | OS-level tools: read-only views plus approval-gated shell/launch/terminate/power/clipboard/autostart with redacted audit |
| [`system_scheduler`](../src/jarvis_one/plugins/system_scheduler/plugin.py) | Persisted interval/daily/one-shot jobs; refuses dangerous targets; runs tools through the registry runner |
| [`system_monitor`](../src/jarvis_one/plugins/system_monitor/plugin.py) | Metrics polling loop, bounded history, threshold breaches with cooldown-limited notifications |
| [`system_watcher`](../src/jarvis_one/plugins/system_watcher/plugin.py) | watchdog folder events into a bounded buffer + event bus, optional debounced notifications |
| [`plugin_forge`](../src/jarvis_one/plugins/plugin_forge/plugin.py) | Self-creation: template/custom/LLM-drafted plugins, AST scan + subprocess validation, disabled-by-default registration, enable/remove, self-audit + config sync |
| [`memory_rerank`](../src/jarvis_one/plugins/memory_rerank/plugin.py) | Lazy CrossEncoder (local-only by default); BM25+RRF hybrid fusion returned honestly unreranked (`reranked: false`) when the model is missing |
| [`vision_vlm`](../src/jarvis_one/plugins/vision_vlm/plugin.py) | Multimodal GGUF + mmproj projector; chat-handler fallback order (mtmd → qwen25vl → llava15), image decode/resize before inference |
| [`stt_sherpa`](../src/jarvis_one/plugins/stt_sherpa/plugin.py) | sherpa-onnx recognizer with priority model-dir auto-detection (`parakeet-v3-patched` → `parakeet-v3-float` → Moonshine base → Moonshine tiny; `DISABLED-*` quarantine dirs skipped). Parakeet-TDT v3 aborts on the *generic* transducer path (`vocab_size` missing from decoder metadata) but works via sherpa-onnx's NeMo path — the plugin detects Parakeet models and loads them with `model_type="nemo_transducer"`, reading vocab/feat dims from the encoder metadata |
| [`vision_rfdetr`](../src/jarvis_one/plugins/vision_rfdetr/plugin.py) | ONNX Runtime direct (no torch/rfdetr import at inference); outputs matched by tensor name, DETR-style decode with no NMS |
| [`tts_qwen3`](../src/jarvis_one/plugins/tts_qwen3/plugin.py) | Plugin-spawned `llama-server` subprocess: lazy spawn on first synthesis, `/health` wait, reuse, stop on teardown; never fabricates audio |
| [`vision_omniparser`](../src/jarvis_one/plugins/vision_omniparser/plugin.py) | OmniParser v2 GUI grounding (`omniparser.ground`/`status`): Ultralytics icon-detector boxes + optional Florence-2 captions, query ranking by transparent caption-token overlap. **Detector-only in this environment:** the Florence captioner checkpoint is remote-code and incompatible with transformers 5.x (native paths fail or would silently mismatch weights), so the plugin refuses it loudly and returns real boxes with empty, explicitly-labelled captions (`best_match: null`, nothing fabricated) |
| [`document_paddleocr`](../src/jarvis_one/plugins/document_paddleocr/plugin.py) | PaddleOCR-VL document parsing (`document_paddleocr.parse`/`status`) via an *isolated* subprocess (`python -S`, pip `--target` env at `artifacts/paddle-env`, own cache at `artifacts/paddle-cache`) — `paddleocr` is never imported into the main process or installed into the main venv. CPU inference is slow (~190 s warm per page; ~775 s cold incl. ~2.4 GB weight download), so the default timeout is 1800 s; missing env/weights report `available: false` with the exact install command |

## Creating plugins with the forge

Instead of writing a package by hand, the (disabled-by-default)
`plugin_forge` plugin can scaffold one:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/forge/create `
  -H "Content-Type: application/json" `
  -d '{"name":"echo_probe","description":"Echo probe","category":"probe","mode":"template","approved":true}'
```

`mode` is `template` (deterministic ping/info), `custom` (you supply the
full `plugin.py` in `code`), or `llm` (the local model router drafts it).
All modes pass an AST import/call scan and subprocess validation
(compile → import → setup → ping) and roll back on failure. The plugin is
registered `enabled: false`; review it, then `POST /api/forge/enable`.
`GET /api/forge/audit` reports drift between plugin dirs, config and tests;
`POST /api/forge/sync-config` registers missing entries (disabled).
Built-in plugins can never be forged over or removed.
`POST /api/forge/create-tests` goes one step further: it generates a
conservative smoke test for an *existing* plugin, runs it with pytest,
and rolls it back if it fails — the self-improving test loop. New
plugins are also picked up live: the registry re-scans packages on a
tool-name miss, so a forged plugin is callable without restarting the
gateway (or the MCP server, which refreshes before listing tools).
