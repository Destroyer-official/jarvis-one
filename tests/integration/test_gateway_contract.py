"""Gateway route contract: real registry, structured JSON, no kwarg drift.

Exercise a broad sample of ``gateway/routes.py`` forwarding routes through
``TestClient(app)`` with the REAL plugin registry (lifespan on). Every route
must answer with structured JSON -- a 200 payload (which may honestly carry
``available: false`` / a ``disabled`` decision while a plugin is off) -- and
never a bare 500 HTML page or a leaked traceback.

Kwarg drift (a route calling a plugin handler with a keyword the handler
does not accept) would surface here as a TypeError 400 via the app-level
exception contract for the POST routes probed below, and is also checked
statically for *all* forwarding routes by
``test_every_forwarding_route_kwargs_match_handler_signature``: it parses
routes.py, collects the kwargs each route passes to ``tool.handler(...)``,
and binds them against the real handler signatures discovered from the
plugin registry.

Missing-plugin behaviour has two real shapes, both structured 503 JSON:

* registry absent / tool unresolved -> the routes raise
  ``HTTPException(503, "<X> plugin not available")`` -> ``{"detail": ...}``
  (the pre-existing shape pinned verbatim by
  ``tests/unit/test_gateway_errors.py``);
* registry raising ``KeyError`` for an unknown tool (the
  ``PluginRegistry.run_tool`` path) -> the app exception contract ->
  ``{"detail": ..., "error_type": "KeyError"}``.

Deliberately not probed live here (probed manually instead, handlers are
heavy or side-effecting): ``research.papers_index`` (extracts every PDF in
the corpus), ``vision.capture`` (opens a camera), ``tts.speak`` (audio
playback), ``wake_word.start`` (starts a listening loop).
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jarvis_one.gateway import routes as gateway_routes
from jarvis_one.gateway import state as gw_state
from jarvis_one.gateway.app import app

pytestmark = [pytest.mark.integration, pytest.mark.slow]


@pytest.fixture(autouse=True)
def _no_auth_token(monkeypatch):
    """Keep the token gate open (mirrors test_gateway_errors)."""
    monkeypatch.delenv("JARVIS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS__GATEWAY__AUTH_TOKEN", raising=False)
    monkeypatch.setitem(gw_state._state, "settings", {})
    yield


@pytest.fixture(scope="module")
def client():
    # raise_server_exceptions=False: an unhandled route error must come back
    # as a (failing) response we can assert on, not as a raised exception.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _assert_structured_json(response, *, statuses=(200,)):
    assert response.status_code in statuses, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert "Traceback" not in response.text
    assert "<html" not in response.text.lower()
    payload = response.json()
    assert isinstance(payload, (dict, list))
    return payload


def test_missing_undo_run_returns_404(client, monkeypatch, tmp_path):
    """Suite 8-03: an unknown undo run must never return success-shaped HTTP 200."""
    from jarvis_one.platform.undo_journal import UndoJournal

    journal = UndoJournal(
        db_path=tmp_path / "suite8-undo.sqlite",
        snapshot_dir=tmp_path / "suite8-snapshots",
    )
    monkeypatch.setitem(gw_state._state, "undo_journal", journal)

    response = client.post("/api/agent/undo/nonexistent_run_999")
    payload = _assert_structured_json(response, statuses=(404,))
    assert "no undo entries found" in str(payload["detail"])


def test_chat_gateway_degrades_and_recovers_after_backend_drop(client, monkeypatch):
    """An isolated backend disconnect must not take down chat or the gateway."""
    from jarvis_one.platform.model_router import ModelRouterError

    class Memory:
        def __init__(self):
            self.turns = []

        def recall(self, *_args, **_kwargs):
            return []

        def remember(self, **turn):
            self.turns.append(turn)

        def health(self):
            return {"ok": True}

    class FlakyRouter:
        def __init__(self):
            self.calls = 0

        async def chat(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                raise ModelRouterError("isolated llama-swap disconnect")
            return {"content": "Backend recovered", "backend": "gguf-fast", "model": "test"}

        async def status(self):
            return {"ready": True, "available": ["gguf-fast"]}

    memory = Memory()
    router = FlakyRouter()
    monkeypatch.setattr(gateway_routes, "get_memory", lambda: memory)
    monkeypatch.setattr(gateway_routes, "get_models", lambda: router)
    monkeypatch.setattr(gateway_routes, "get_orchestrator", lambda: None)

    dropped = _assert_structured_json(
        client.post("/api/chat", json={"session_id": "suite9-isolated", "message": "first request"}),
    )
    assert dropped["available"] is False
    assert "isolated llama-swap disconnect" in dropped["degraded_reason"]
    _assert_structured_json(client.get("/api/health"))

    recovered = _assert_structured_json(
        client.post("/api/chat", json={"session_id": "suite9-isolated", "message": "retry request"}),
    )
    assert recovered["available"] is True
    assert recovered["response"] == "Backend recovered"
    assert len(memory.turns) == 2


def test_whatsapp_gateway_survives_isolated_bridge_drop_and_recovery(client, monkeypatch):
    """A bridge outage must remain an honest status, not a gateway failure."""
    import asyncio
    import time

    import httpx

    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.whatsapp_bridge.plugin import WhatsAppBridgePlugin

    bridge_online = False

    def bridge_handler(request):
        if request.url.path != "/status":
            return httpx.Response(404, json={})
        if not bridge_online:
            raise httpx.ConnectError("isolated bridge disconnect", request=request)
        return httpx.Response(200, json={"status": "connected"})

    events = EventBus()
    plugin = WhatsAppBridgePlugin()
    asyncio.run(
        plugin.setup(
            PluginContext(
                settings={"whatsapp": {"enabled": True, "bridge_url": "http://127.0.0.1:18082"}},
                events=events,
            )
        )
    )
    plugin.transport = httpx.MockTransport(bridge_handler)
    plugin._unhealthy_since = time.monotonic() - 61
    status_tool = next(tool for tool in plugin.tools() if tool.name == "whatsapp.status")

    class Registry:
        plugins = {"whatsapp_bridge": plugin}

        async def ensure_tool(self, name):
            return status_tool if name == "whatsapp.status" else None

        def status(self):
            return []

    monkeypatch.setattr(gateway_routes, "get_plugin_registry", lambda: Registry())

    offline = _assert_structured_json(client.get("/api/whatsapp/status"))
    assert offline["reachable"] is False
    assert "isolated bridge disconnect" in offline["last_error"]
    _assert_structured_json(client.get("/api/health"))

    bridge_online = True
    recovered = _assert_structured_json(client.get("/api/whatsapp/status"))
    assert recovered["available"] is True
    assert [event.type for event in events.history] == [
        "whatsapp.bridge_degraded",
        "whatsapp.bridge_recovered",
    ]


# ── broad GET sample (system/*, models/*, security/*, forge, schedules, …) ──

BROAD_GETS = [
    "/api/health",
    "/api/status",
    "/api/plugins",
    "/api/memory/profile",
    "/api/wake_word/status",
    "/api/vision/status",
    "/api/vision/classes",
    "/api/research/papers/stats",
    "/api/research/deep/status",
    "/api/security/tools",
    "/api/security/audit?limit=3",
    "/api/models/backends",
    "/api/models/status",
    "/api/automation/status",
    "/api/automation/windows",
    "/api/system/status",
    "/api/system/info",
    "/api/system/processes?limit=3",
    "/api/system/disks",
    "/api/system/network",
    "/api/system/user",
    "/api/system/apps/installed?limit=3",
    "/api/system/apps/running?limit=3",
    "/api/system/files?folder=home&limit=3",
    "/api/system/autostart",
    "/api/system/files/search?folder=documents&query=jarvis&limit=3",
    "/api/system/startup-items",
    "/api/system/services?limit=3",
    "/api/system/wifi",
    "/api/system/power-scheme",
    "/api/system/users?limit=3",
    "/api/system/logs",
    "/api/system/appearance",
    "/api/system/volume",
    "/api/system/archive?path=",
    "/api/system/displays",
    "/api/system/sessions",
    "/api/system/time",
    "/api/system/default-apps",
    "/api/system/connections?limit=3",
    "/api/system/fonts?limit=3",
    "/api/schedules",
    "/api/system/monitor/status",
    "/api/system/monitor/history?limit=3",
    "/api/system/watcher/status",
    "/api/system/watcher/events?limit=3",
    "/api/forge/audit",
]


@pytest.mark.parametrize("url", BROAD_GETS)
def test_broad_get_routes_return_structured_json(client, url):
    payload = _assert_structured_json(client.get(url))
    if isinstance(payload, dict) and "available" in payload:
        # Honest degradation is fine. Most routes use a bool flag; the
        # models/* routes use the list of available backend names instead.
        assert isinstance(payload["available"], (bool, list))


def test_get_routes_carry_their_documented_keys(client):
    info = _assert_structured_json(client.get("/api/system/info"))
    assert info["available"] is True
    assert info["os"]

    backends = _assert_structured_json(client.get("/api/models/backends"))
    assert backends["routing"]["mode"] == "kernel-router"
    assert isinstance(backends["backends"], list)

    audit = _assert_structured_json(client.get("/api/forge/audit"))
    assert "system_os" in {p["name"] for p in audit["plugins"]}

    schedules = _assert_structured_json(client.get("/api/schedules"))
    assert isinstance(schedules["jobs"], list)

    security_audit = _assert_structured_json(client.get("/api/security/audit?limit=3"))
    assert isinstance(security_audit["records"], list)

    # Unknown ids are honest 200s (available:false), never 500s.
    process = _assert_structured_json(client.get("/api/system/process/999999999"))
    assert process["available"] is False

    job = _assert_structured_json(client.get("/api/schedules/does-not-exist"))
    assert job["available"] is False


# ── POST sample: proves handler kwargs bind (no TypeError-400 drift) ────────


def test_security_posts_are_structured_and_gated(client):
    status = _assert_structured_json(
        client.post("/api/security/status", json={"probe": False})
    )
    assert status["require_approval"] is True

    scope = _assert_structured_json(
        client.post(
            "/api/security/scope_check",
            json={"target": "example.com", "scheme": "https"},
        )
    )
    assert scope["in_scope"] is False

    call = _assert_structured_json(
        client.post(
            "/api/security/call",
            json={"tool": "x", "approved": False, "dry_run": True},
        )
    )
    assert call["allowed"] is False


def test_research_posts_bind_and_compute(client):
    verified = _assert_structured_json(
        client.post(
            "/api/research/verify_claim",
            json={
                "claim": "sky is blue",
                "evidence": ["the sky appears blue"],
                "threshold": 0.5,
            },
        )
    )
    assert verified["supported"] is True

    drift = _assert_structured_json(
        client.post(
            "/api/research/drift_check",
            json={
                "reference": [[0.1, 0.2], [0.2, 0.3], [0.15, 0.25], [0.12, 0.22]],
                "test": [[0.1, 0.2], [0.2, 0.3]],
                "significance": 0.05,
            },
        )
    )
    assert drift["shift_detected"] is False

    halt = _assert_structured_json(
        client.post(
            "/api/research/halt_decision",
            json={"e_value": 10.0, "prediction_set": ["a"], "shift_detected": False},
        )
    )
    assert halt["decision"] == "ANSWER"

    # avis_run with the optional kwargs omitted and with them supplied.
    run = _assert_structured_json(
        client.post("/api/research/avis_run", json={"query": "q", "candidates": ["a"]})
    )
    assert run["answer"] == "a"

    run_kw = _assert_structured_json(
        client.post(
            "/api/research/avis_run",
            json={
                "query": "q",
                "candidates": ["a"],
                "calibration_scores": [0.5, 0.6],
                "alpha": 0.1,
                "shift_detected": True,
            },
        )
    )
    assert run_kw["answer"] == "a"

    search = _assert_structured_json(
        client.post("/api/research/papers/search", json={"query": "quantum", "top_k": 2})
    )
    assert isinstance(search["results"], list)


def test_gated_posts_return_disabled_decisions_not_type_errors(client):
    cases = [
        ("/api/models/generate", {"prompt": "hi", "temperature": 0.7, "max_tokens": 4}),
        ("/api/automation/arm", {"approved": False}),
        ("/api/automation/screenshot", {"approved": False}),
        ("/api/automation/act", {"action": "click", "parameters": {}, "approved": False}),
        (
            "/api/automation/run_plan",
            {"steps": [{"action": "click", "parameters": {}}], "approved": False},
        ),
        ("/api/research/deep", {"topic": "quantum computing", "approved": False}),
        ("/api/system/clipboard/read", {"approved": False}),
        ("/api/system/clipboard/write", {"text": "x", "approved": False}),
        ("/api/system/shell", {"argv": ["echo", "hi"], "approved": False}),
        ("/api/system/files/write", {"path": "x.txt", "content": "hi", "approved": False}),
        ("/api/system/files/trash", {"path": "x", "approved": False}),
        ("/api/system/media", {"action": "next", "approved": False}),
        ("/api/system/volume/set", {"action": "mute", "approved": False}),
        (
            "/api/schedules",
            {
                "name": "probe",
                "tool": "system.info",
                "schedule": {"kind": "interval", "seconds": 3600},
                "approved": False,
            },
        ),
        ("/api/schedules/nope/run", {"approved": False}),
        ("/api/forge/create", {"name": "probe_plugin_x", "approved": False}),
        ("/api/forge/validate", {"name": "system_os", "approved": False}),
        ("/api/forge/sync-config", {"approved": False}),
    ]
    for url, payload in cases:
        body = _assert_structured_json(client.post(url, json=payload))
        assert isinstance(body, dict), url
        # Every gated route must say what it decided, not crash: a
        # kwarg-drift TypeError would surface as a 400 {"error_type": …}.
        assert "error_type" not in body, (url, body)


def test_forge_create_forwards_functional_assertions(client, monkeypatch):
    observed = {}

    async def fake_forge_tool(name):
        assert name == "forge.create"

        class FakeTool:
            async def handler(self, **kwargs):
                observed.update(kwargs)
                return {"ok": True}

        return FakeTool()

    monkeypatch.setattr(gateway_routes, "_forge_tool", fake_forge_tool)
    functional_test = {
        "tool": "slide_deck.render",
        "arguments": {"markdown": "# Demo"},
        "assertions": {"contains": ["<section>"], "not_contains": ["# Demo"]},
    }

    response = _assert_structured_json(
        client.post(
            "/api/forge/create",
            json={
                "name": "slide_deck",
                "description": "Render Markdown into HTML slides",
                "mode": "llm",
                "functional_test": functional_test,
                "isolated": True,
                "approved": True,
            },
        )
    )

    assert response["ok"] is True
    assert observed["functional_test"] == functional_test
    assert observed["isolated"] is True


def test_power_dry_run_and_voice_vision_honest_paths(client):
    power = _assert_structured_json(
        client.post(
            "/api/system/power",
            json={"action": "sleep", "approved": False, "dry_run": True},
        )
    )
    assert power["decision"] == "dry_run"
    assert power["argv"]

    # Invalid image bytes: handler answers available:false (200), no crash.
    detect = _assert_structured_json(
        client.post("/api/vision/detect", json={"image_b64": "aGVsbG8="})
    )
    assert detect["available"] is False

    stopped = _assert_structured_json(client.post("/api/tts/stop"))
    assert stopped["status"] == "stopped"

    # Bad (non-float32-multiple) audio is a caller error: ValueError -> 400
    # with the contract shape. This is NOT kwarg drift (no TypeError).
    import base64

    bad_audio = base64.b64encode(b"hello").decode()
    resp = client.post("/api/vad/is_speech", json={"audio_b64": bad_audio})
    assert resp.status_code == 400
    assert resp.json()["error_type"] == "ValueError"
    assert "Traceback" not in resp.text


# ── static kwarg-drift audit over ALL forwarding routes ─────────────────────

_TOOL_GETTERS = {
    "_get_plugin_tool",
    "_system_tool",
    "_scheduler_tool",
    "_monitor_tool",
    "_watcher_tool",
    "_forge_tool",
}


def _real_handler_signatures():
    """tool name -> (parameter names, required names, has **kwargs)."""
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.platform.registry import PluginRegistry

    registry = PluginRegistry(
        PluginContext(settings={}, events=None, memory=None, models=None)
    )
    registry.discover()
    signatures = {}
    for plugin in registry.plugins.values():
        for spec in plugin.tools():
            sig = inspect.signature(spec.handler)
            params = {
                name: p
                for name, p in sig.parameters.items()
                if p.kind
                not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
            }
            required = {
                name
                for name, p in params.items()
                if p.default is inspect.Parameter.empty
            }
            has_var_kw = any(
                p.kind is inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
            signatures[spec.name] = (set(params), required, has_var_kw)
    return signatures


def test_every_forwarding_route_kwargs_match_handler_signature():
    """No route may pass a kwarg its plugin handler does not accept."""
    signatures = _real_handler_signatures()
    routes_path = Path(gateway_routes.__file__)
    tree = ast.parse(routes_path.read_text(encoding="utf-8"))

    problems: list[str] = []
    checked = 0
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        tool_names = [
            sub.args[0].value
            for sub in ast.walk(node)
            if isinstance(sub, ast.Call)
            and (
                (isinstance(sub.func, ast.Name) and sub.func.id in _TOOL_GETTERS)
                or (
                    isinstance(sub.func, ast.Attribute)
                    and sub.func.attr in _TOOL_GETTERS
                )
            )
            and sub.args
            and isinstance(sub.args[0], ast.Constant)
        ]
        if not tool_names:
            continue
        tool_name = tool_names[0]

        # Keys built into a `kwargs` dict (conditional forwarding routes).
        dict_keys: set[str] = set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assign):
                for target in sub.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == "kwargs"
                        and isinstance(target.slice, ast.Constant)
                    ):
                        dict_keys.add(str(target.slice.value))
                    elif (
                        isinstance(target, ast.Name)
                        and target.id == "kwargs"
                        and isinstance(sub.value, ast.Dict)
                    ):
                        dict_keys.update(
                            k.value
                            for k in sub.value.keys
                            if isinstance(k, ast.Constant)
                        )

        for sub in ast.walk(node):
            if not (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == "handler"
            ):
                continue
            checked += 1
            passed = {kw.arg for kw in sub.keywords if kw.arg}
            if any(kw.arg is None for kw in sub.keywords):
                passed |= dict_keys
            if tool_name not in signatures:
                problems.append(f"{node.name}: unknown tool {tool_name!r}")
                continue
            params, required, has_var_kw = signatures[tool_name]
            if not has_var_kw:
                extra = passed - params
                if extra:
                    problems.append(
                        f"{node.name} -> {tool_name}: unexpected kwargs "
                        f"{sorted(extra)} (handler accepts {sorted(params)})"
                    )
                missing = required - passed
                if missing:
                    problems.append(
                        f"{node.name} -> {tool_name}: missing required kwargs "
                        f"{sorted(missing)}"
                    )

    assert checked >= 90, f"audit only saw {checked} forwarding calls"
    assert problems == []


# ── missing-plugin routes: structured 503 JSON, never 500/HTML ──────────────

MISSING_PLUGIN_CALLS = [
    ("GET", "/api/system/info", None),
    ("GET", "/api/models/backends", None),
    ("GET", "/api/security/tools", None),
    ("GET", "/api/forge/audit", None),
    ("GET", "/api/schedules", None),
    ("POST", "/api/security/status", {"probe": False}),
    ("POST", "/api/vision/detect", {"image_b64": "aGVsbG8="}),
]


@pytest.mark.parametrize("method,url,payload", MISSING_PLUGIN_CALLS)
def test_missing_plugin_routes_return_503_json(client, monkeypatch, method, url, payload):
    monkeypatch.setitem(gw_state._state, "plugin_registry", None)
    response = (
        client.get(url)
        if method == "GET"
        else client.post(url, json=payload)
    )
    assert response.status_code == 503, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert "Traceback" not in response.text
    body = response.json()
    # Pinned HTTPException shape (see test_gateway_errors): {"detail": …}.
    assert set(body) == {"detail"}
    assert isinstance(body["detail"], str) and body["detail"]


def test_unknown_tool_key_error_returns_contract_shape(client, monkeypatch):
    """Registry KeyError (unknown tool) -> 503 {detail, error_type}."""

    class _MissingToolRegistry:
        async def ensure_tool(self, tool_name):
            raise KeyError(tool_name)

    monkeypatch.setitem(gw_state._state, "plugin_registry", _MissingToolRegistry())
    response = client.get("/api/system/info")
    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {
        "detail": "unknown tool: system.info",
        "error_type": "KeyError",
    }
    assert "Traceback" not in response.text


def test_chat_clear_and_forge_upgrade_contract(client):
    up_gate = _assert_structured_json(
        client.post("/api/forge/upgrade", json={"name": "probe_plugin_x", "approved": False})
    )
    assert up_gate["allowed"] is False

    bad_scope = client.post("/api/chat/clear", json={"scope": "invalid"})
    assert bad_scope.status_code == 400

    cleared = _assert_structured_json(
        client.post("/api/chat/clear", json={"scope": "session", "session_id": "contract-test-session"})
    )
    assert cleared["ok"] is True
    assert cleared["scope"] == "session"

    cleared_wa = _assert_structured_json(
        client.post("/api/chat/clear", json={"scope": "whatsapp"})
    )
    assert cleared_wa["ok"] is True
    assert cleared_wa["scope"] == "whatsapp"
