"""
JARVIS ONE Gateway — FastAPI application.

Exposes the kernel over REST, WebSocket (real-time chat), and SSE (streaming).
Single session per connection; all calls route through the shared MemoryAPI
and FinalSystemIntegration so web, CLI, and voice share one brain.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
import logging
import os
from pathlib import Path
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from jarvis_one import __version__
from jarvis_one.platform.chat_backends import ChatBackendError
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.model_router import ModelRouter, ModelRouterError
from jarvis_one.platform.orchestrator import WorklistOrchestrator
from jarvis_one.platform.settings import load_settings
from jarvis_one.platform.paths import ensure_runtime_dirs, DATA_DIR, LOG_DIR
from jarvis_one.core.final_integration import FinalSystemIntegration
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.gateway import state as _gateway_state
from jarvis_one.gateway.state import (
    _state,
    bearer_token,
    gateway_token,
    manager,
    token_authorized,
    validate_bind_auth,
)

logger = logging.getLogger("jarvis_one.gateway")


# ─────────────────────────────────────────────────────────────────────────────
# Trusted hosts (DNS-rebinding guard)
# ─────────────────────────────────────────────────────────────────────────────
# Starlette's TrustedHostMiddleware rejects any request whose Host header is
# not in the allowlist with 400 "Invalid host header". That complements the
# loopback CORS regex: CORS stops browsers reading cross-origin responses,
# TrustedHost stops a rebinding attacker DNS name resolving to 127.0.0.1 from
# reaching the app at all. Loopback names (plus "testserver", the Starlette
# TestClient default host) are always allowed; operators may add extra hosts
# (or "*.example.com" wildcards) via settings gateway.allowed_hosts or the
# JARVIS__GATEWAY__ALLOWED_HOSTS / JARVIS_GATEWAY_ALLOWED_HOSTS env vars
# (comma/whitespace separated). A bare "*" entry is ignored: explicitly
# allowing every host would silently disable this guard.

# "::1" and "[::1]" are both listed: Starlette's host parser preserves the
# brackets around IP literals, so a Host header of "[::1]:8000" parses to
# "[::1]" and only the bracketed pattern can match it (a bare "::1" Host
# header is not a valid RFC 7230 host and is rejected as malformed).
_DEFAULT_TRUSTED_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]", "testserver")


def _sanitize_trusted_host(entry: object) -> str | None:
    """Normalize one configured host pattern, or None to drop it.

    Patterns are bare hosts (Starlette strips any port from the Host header
    before matching): "example.com:8000" -> "example.com",
    "[::1]:8000" -> "[::1]" (brackets kept: Starlette's parser preserves
    them around IP literals), "*.example.com:8000" -> "*.example.com".
    Anything that is not a plain host or a "*." wildcard is dropped rather
    than being handed to TrustedHostMiddleware, whose asserts would fail.
    """
    value = str(entry or "").strip().lower()
    if not value or value == "*":
        return None
    if value.startswith("*."):
        value = "*." + value[2:].split(":", 1)[0]
    elif value.startswith("["):
        end = value.find("]")
        if end == -1:
            return None
        value = value[: end + 1]
    elif value.count(":") == 1:
        # host:port (a bare IPv6 literal has several colons and stays whole)
        value = value.split(":", 1)[0]
    if not value or value == "*":
        return None
    if "*" in value and not (value.startswith("*.") and value.count("*") == 1):
        return None
    return value


def _trusted_hosts_from_raw(raw: object) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        entries: list = re.split(r"[,\s]+", raw.strip())
    else:
        try:
            entries = list(raw)  # type: ignore[arg-type]
        except TypeError:
            entries = [raw]
    hosts: list[str] = []
    for entry in entries:
        if isinstance(entry, str) and re.search(r"[,\s]", entry.strip()):
            hosts.extend(_trusted_hosts_from_raw(entry))
            continue
        sanitized = _sanitize_trusted_host(entry)
        if sanitized:
            hosts.append(sanitized)
            if sanitized.count(":") >= 2 and not sanitized.startswith("["):
                # Bare IPv6 literal: also emit the bracketed form, which is
                # the form Starlette's host parser actually produces.
                hosts.append(f"[{sanitized}]")
    return hosts


def _extra_trusted_hosts(settings: object) -> list[str]:
    if not isinstance(settings, dict):
        return []
    gateway = settings.get("gateway") or {}
    if not isinstance(gateway, dict):
        return []
    return _trusted_hosts_from_raw(gateway.get("allowed_hosts"))


try:
    _IMPORT_TIME_TRUSTED_HOSTS = _extra_trusted_hosts(load_settings())
except Exception:  # noqa: BLE001
    # A malformed config file still surfaces properly at lifespan startup;
    # importing the app (tests, tooling) must not fail on the allowlist.
    _IMPORT_TIME_TRUSTED_HOSTS = []


def _configured_trusted_hosts() -> list[str]:
    """Effective TrustedHost allowlist: defaults + every configured extra."""
    seen: set[str] = set()
    hosts: list[str] = []

    def _add(entries) -> None:
        for entry in entries:
            if entry not in seen:
                seen.add(entry)
                hosts.append(entry)

    _add(_DEFAULT_TRUSTED_HOSTS)
    _add(_IMPORT_TIME_TRUSTED_HOSTS)
    # Live settings: lifespan stores them in gateway state; read the state
    # module's current dict (not just the imported alias) so a replaced
    # _state mapping is honoured as well.
    live_settings: list[object] = []
    module_state = getattr(_gateway_state, "_state", None)
    if isinstance(module_state, dict):
        live_settings.append(module_state.get("settings"))
    if isinstance(_state, dict) and _state is not module_state:
        live_settings.append(_state.get("settings"))
    for settings in live_settings:
        _add(_extra_trusted_hosts(settings))
    for var in ("JARVIS__GATEWAY__ALLOWED_HOSTS", "JARVIS_GATEWAY_ALLOWED_HOSTS"):
        raw = os.environ.get(var, "").strip()
        if raw:
            _add(_trusted_hosts_from_raw(raw))
    return hosts


class _DynamicTrustedHostMiddleware(TrustedHostMiddleware):
    """TrustedHostMiddleware that refreshes its allowlist per request.

    Starlette captures ``allowed_hosts`` at construction, but gateway
    settings are only loaded in lifespan (after import), so a purely static
    list would miss ``gateway.allowed_hosts`` in the common startup path.
    Matching, www-redirect and the 400 "Invalid host header" response are
    the parent class's, unchanged; only the (tiny) list is recomputed.
    """

    async def __call__(self, scope, receive, send):  # type: ignore[override]
        hosts = _configured_trusted_hosts()
        if hosts != self.allowed_hosts:
            self.allowed_hosts = hosts
            self.allow_any = "*" in hosts
        return await super().__call__(scope, receive, send)


# ─────────────────────────────────────────────────────────────────────────────
# Lifespan
# ─────────────────────────────────────────────────────────────────────────────

_BACKGROUND_RUNTIME_PLUGINS = (
    "model_backends",
    "system_os",
    "automation_desktop",
    "system_scheduler",
    "system_monitor",
    "system_watcher",
    "plugin_forge",
    "research_deep",
)

_PROACTIVE_EVENT_TOPICS = (
    "system.alert",
    "watcher.event",
    "schedule.ran",
    "schedule.failed",
    "forge.created",
    "whatsapp.received",
    "whatsapp.inbound",
    "whatsapp.sent_file",
    "agent.received",
    "agent.progress",
    "agent.thinking",
    "agent.plan",
    "agent.step_start",
    "agent.step_repair",
    "agent.replan",
    "agent.step_done",
    "agent.awaiting_approval",
    "agent.done",
    "agent.kill_all",
)


def _load_local_dotenv() -> None:
    """Load simple KEY=VALUE lines from repo-root .env without overriding existing env vars."""
    from jarvis_one.platform.paths import REPO_ROOT

    env_path = REPO_ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key.replace("_", "").isalnum():
                os.environ.setdefault(key, value)
    except Exception:  # noqa: BLE001
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        _load_local_dotenv()
    settings = load_settings()
    if not os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("JARVIS_PROFILE"):
        default_profile = str((settings.get("app") or {}).get("default_profile") or "assistant").strip()
        if default_profile:
            os.environ["JARVIS_PROFILE"] = default_profile
            settings = load_settings()
    ensure_runtime_dirs()
    # Suppress benign Windows IocpProactor WinError 64/995 on closed SSE client sockets.
    if os.name == "nt":
        try:
            loop = asyncio.get_running_loop()
            prev_handler = loop.get_exception_handler()

            def _win_sse_exception_handler(lp: asyncio.AbstractEventLoop, ctx: dict[str, Any]) -> None:
                exc = ctx.get("exception")
                if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
                    return
                if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (64, 995, 10053, 10054):
                    return
                if prev_handler is not None:
                    prev_handler(lp, ctx)
                else:
                    lp.default_exception_handler(ctx)

            loop.set_exception_handler(_win_sse_exception_handler)
        except Exception:  # noqa: BLE001
            pass
    # Enforce PER_MONITOR_AWARE_V2 DPI scaling on Windows at gateway startup.
    if os.name == "nt":
        try:
            from jarvis_one.desktop.win32_actuation import ensure_dpi_awareness

            ensure_dpi_awareness()
        except Exception:  # noqa: BLE001
            pass
    # Bound stale screenshot growth on unattended 24/7 deployments (keep newest 200).
    try:
        shot_dir = DATA_DIR / "screenshots"
        if shot_dir.is_dir():
            shots = sorted(
                (p for p in shot_dir.glob("*.png") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old_shot in shots[200:]:
                old_shot.unlink(missing_ok=True)
    except OSError:
        pass

    memory = MemoryAPI(settings)
    events = EventBus()
    models = ModelRouter(settings)
    integration = FinalSystemIntegration(settings)
    status = integration.integrate_all_components()

    # Plugin registry: plugins stay lazy for heavy model weights, while
    # explicitly enabled lightweight runtime/proactive plugins start cleanly below.
    plugin_registry = PluginRegistry(
        PluginContext(settings=settings, events=events, memory=memory, models=models)
    )
    plugin_registry.discover()
    orchestrator = WorklistOrchestrator(
        settings=settings,
        registry=plugin_registry,
        models=models,
        memory=memory,
        events=events,
    )

    # Allow scheduled jobs and plugins to invoke `agent.run` safely through
    # `context.tool_resolver` / `context.tool_runner` while forbidding unattended dangerous tools.
    from jarvis_one.platform.plugin import ToolSpec

    async def _agent_run_tool(
        goal: str = "",
        session_id: str = "scheduler",
        auto_approve_caution: bool = True,
    ) -> dict[str, Any]:
        run = await orchestrator.run(
            str(goal or ""),
            session_id=str(session_id or "scheduler"),
            auto_approve_caution=bool(auto_approve_caution),
            forbid_dangerous=True,
        )
        return run.to_dict()

    agent_run_spec = ToolSpec(
        name="agent.run",
        description="Execute an adaptive multi-step JARVIS goal (unattended dangerous tools forbidden).",
        handler=_agent_run_tool,
        parameters={
            "type": "object",
            "properties": {
                "goal": {"type": "string"},
                "session_id": {"type": "string"},
            },
            "required": ["goal"],
        },
        safety="caution",
        category="agent",
    )
    base_resolver = plugin_registry.context.tool_resolver
    base_runner = plugin_registry.context.tool_runner

    async def _hyperdrive_run_tool(goal: str = "", mode: str = "background") -> dict[str, Any]:
        hd = getattr(orchestrator, "hyperdrive", None)
        if hd is not None and mode:
            hd.set_mode(str(mode))
        return await asyncio.to_thread(orchestrator.run_desktop_smart, str(goal or ""))

    async def _hyperdrive_teach_tool(name: str = "", text: str = "", style: str = "", x: Any = None, y: Any = None) -> dict[str, Any]:
        hd = getattr(orchestrator, "hyperdrive", None)
        if hd is None:
            return {"ok": False, "error": "hyperdrive_not_initialized"}
        act: dict[str, Any] = {"op": "guide_only", "name": str(name or ""), "text": str(text or ""), "style": str(style or "")}
        if x is not None:
            act["x"] = float(x)
        if y is not None:
            act["y"] = float(y)
        res, _route = await asyncio.to_thread(hd.execute_action, act)
        return res

    async def _hyperdrive_undo_tool(run_id: str = "latest") -> dict[str, Any]:
        uj = getattr(orchestrator, "undo_journal", None)
        if uj is None:
            return {"ok": False, "error": "undo_journal_unavailable"}
        rid = uj.latest_run_id() if run_id == "latest" else str(run_id)
        if not rid:
            return {"ok": False, "error": "no_undoable_run_found"}
        return await asyncio.to_thread(uj.undo_run, rid)

    async def _web_safe_extract_tool(instruction: str = "", url: str = "") -> dict[str, Any]:
        return await asyncio.to_thread(orchestrator.run_safe_web, str(instruction or ""), str(url or ""))

    _extra_specs: dict[str, ToolSpec] = {
        "agent.run": agent_run_spec,
        "hyperdrive.run": ToolSpec(
            name="hyperdrive.run",
            description="Execute a desktop goal via Instant Grammar -> PreAct 0-LLM FSM -> live SSE stream (dry_run|background|drive|guide).",
            handler=_hyperdrive_run_tool,
            parameters={"type": "object", "properties": {"goal": {"type": "string"}, "mode": {"type": "string"}}, "required": ["goal"]},
            safety="caution",
            category="automation",
        ),
        "hyperdrive.teach": ToolSpec(
            name="hyperdrive.teach",
            description="Highlight a desktop UI control with a circle + explanation card (zero mouse clicks).",
            handler=_hyperdrive_teach_tool,
            parameters={"type": "object", "properties": {"name": {"type": "string"}, "text": {"type": "string"}, "style": {"type": "string"}}},
            safety="safe",
            category="automation",
        ),
        "hyperdrive.undo": ToolSpec(
            name="hyperdrive.undo",
            description="Restore files, clipboard, and GUI edit hints from the transactional UndoJournal.",
            handler=_hyperdrive_undo_tool,
            parameters={"type": "object", "properties": {"run_id": {"type": "string"}}},
            safety="caution",
            category="system",
        ),
        "web.safe_extract": ToolSpec(
            name="web.safe_extract",
            description="Extract structured web data via Baya Compile-Then-Execute (0% control-flow hijack) + AgentHeal barrier detection.",
            handler=_web_safe_extract_tool,
            parameters={"type": "object", "properties": {"instruction": {"type": "string"}, "url": {"type": "string"}}, "required": ["instruction", "url"]},
            safety="caution",
            category="research",
        ),
    }

    async def _resolver_with_agent(tool_name: str):
        if tool_name in _extra_specs:
            return _extra_specs[tool_name]
        return await base_resolver(tool_name)

    async def _runner_with_agent(tool_name: str, **kwargs: Any):
        if tool_name == "agent.run":
            return await _agent_run_tool(
                goal=str(kwargs.get("goal") or ""),
                session_id=str(kwargs.get("session_id") or "scheduler"),
                auto_approve_caution=bool(kwargs.get("auto_approve_caution", True)),
            )
        if tool_name in _extra_specs:
            return await _extra_specs[tool_name].handler(**kwargs)
        return await base_runner(tool_name, **kwargs)

    plugin_registry.context.tool_resolver = _resolver_with_agent
    plugin_registry.context.tool_runner = _runner_with_agent

    # Start configured lightweight runtime/proactive plugins (never triggers heavy downloads)
    started_plugins: list[str] = []
    for pname in _BACKGROUND_RUNTIME_PLUGINS:
        section = settings.get(pname)
        if isinstance(section, dict) and section.get("enabled") is True:
            if await plugin_registry.ensure_plugin(pname):
                started_plugins.append(pname)

    from collections import deque

    proactive_alerts: deque[dict[str, Any]] = deque(maxlen=30)
    _state["proactive_alerts"] = proactive_alerts

    # Keep public planning milestones available across a console reload.
    planning = _state["live_planning"] = {}
    # Forward proactive EventBus notifications to connected `__events__` WebSocket listeners
    for topic in _PROACTIVE_EVENT_TOPICS:
        async def _forward_event(ev, _t=topic):
            data = ev.payload if isinstance(ev.payload, dict) else {}
            rid = data.get("run_id")
            if rid and _t == "agent.received" and str(data.get("session_id", "")).startswith("whatsapp:"):
                if len(planning) >= 64:
                    planning.pop(next(iter(planning)))
                planning[rid] = {**data, "status": "routing", "trace": [], "steps": []}
            elif rid in planning and _t == "agent.progress":
                planning[rid]["status"] = data["stage"]
                planning[rid]["trace"].append(data)
            elif _t in {"agent.plan", "agent.done"}:
                planning.pop(rid, None)
            if _t in {"system.alert", "watcher.event", "schedule.failed", "agent.awaiting_approval"}:
                proactive_alerts.appendleft(
                    {
                        "type": _t,
                        "source": ev.source,
                        "timestamp": ev.timestamp,
                        "data": ev.payload,
                    }
                )
            try:
                await manager.broadcast(
                    "__events__",
                    {
                        "type": _t,
                        "source": ev.source,
                        "timestamp": ev.timestamp,
                        "data": ev.payload,
                    },
                )
            except Exception:  # noqa: BLE001
                pass

        events.subscribe(topic, _forward_event)

    _state["memory"] = memory
    _state["events"] = events
    _state["models"] = models
    _state["integration"] = integration
    _state["plugin_registry"] = plugin_registry
    _state["orchestrator"] = orchestrator
    _state["settings"] = settings
    _state["integration_status"] = status
    _state["started_at"] = time.time()

    try:
        import asyncio as _asyncio
        from jarvis_one.platform.cron_engine import CronEngine, PeakShiftLock
        from jarvis_one.platform.flows import FlowRunner
        from jarvis_one.platform.hooks import build_default_hook_engine
        from jarvis_one.platform.observer import AmbientObserver
        from jarvis_one.platform.unified_agent import UnifiedAgent
        from jarvis_one.platform.universal_tools import UniversalToolSurface

        if os.name == "nt":
            try:
                import ctypes

                ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except Exception:  # noqa: BLE001
                pass

        observer = AmbientObserver()
        _state["observer"] = observer
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            observer.start()

        peak_shift = PeakShiftLock()
        hooks = build_default_hook_engine(events=events)
        tool_surface = UniversalToolSurface(
            hooks=hooks,
            undo_journal=getattr(orchestrator, "undo_journal", None),
            plugin_registry=plugin_registry,
            memory=memory,
        )
        unified_agent = UnifiedAgent(
            tools=tool_surface,
            hooks=hooks,
            memory=memory,
            events=events,
            peak_shift=peak_shift,
        )
        flow_runner = FlowRunner(
            escalate_fn=lambda msg: unified_agent.run(msg, session_id="heartbeat")
        )

        async def _cron_notify(record: dict[str, Any]) -> None:
            channels = record.get("notify") or ["hud"]
            if "hud" in channels:
                try:
                    await manager.broadcast("hud:owner", {"type": "cron_event", **record})
                except Exception:
                    pass
                try:
                    _state.setdefault("proactive_alerts", []).append({
                        "title": f"Cron: {record.get('job_id')}",
                        "message": record.get("summary", ""),
                        "status": record.get("status"),
                        "run_id": record.get("run_id"),
                    })
                except Exception:
                    pass
            if "whatsapp" in channels:
                try:
                    wa_send = plugin_registry.tools.get("whatsapp.send") if hasattr(plugin_registry, "tools") else None
                    if wa_send is not None and callable(wa_send.handler):
                        await wa_send.handler(message=f"[CRON {record.get('job_id')}] {record.get('summary', '')}")
                except Exception:
                    pass

        from jarvis_one.platform.evolution_loop import EvolutionLoop

        evolution_loop = EvolutionLoop(peak_shift=peak_shift, tool_surface=tool_surface)
        cron_engine = CronEngine(
            flow_runner=flow_runner,
            unified_agent=unified_agent,
            peak_shift=peak_shift,
            evolution_loop=evolution_loop,
            notify_cb=_cron_notify,
        )
        tool_surface.cron_engine = cron_engine
        _state["evolution_loop"] = evolution_loop
        _state["unified_agent"] = unified_agent
        _state["flow_runner"] = flow_runner
        _state["cron_engine"] = cron_engine
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            cron_engine.start()

            async def _prewarm_slot0() -> None:
                try:
                    info = await unified_agent.prewarm_kv_slot0()
                    logger.info("UnifiedAgent KV slot-0 prewarm: %s", info)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("UnifiedAgent KV slot-0 prewarm failed: %s", exc)

            _asyncio.create_task(_prewarm_slot0())
    except Exception as exc:  # noqa: BLE001
        logger.warning("UnifiedAgent init skipped: %s", exc)

    # Wire ONE shared Hyperdrive stack across Gateway REST, Brain MCP, and Orchestrator.
    try:
        from jarvis_one.desktop.six_clocks import SixClockProfiler
        from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor

        hd_cfg = settings.get("desktop_hyperdrive") if isinstance(settings.get("desktop_hyperdrive"), dict) else {}
        clock_prof = SixClockProfiler()
        hyperdrive_exec = HyperdriveStreamExecutor(
            action_speed=str(hd_cfg.get("action_speed", "balanced")),
            model_speed=str(hd_cfg.get("model_speed", "balanced")),
            keep_focus=bool(hd_cfg.get("keep_focus", True)),
            mode=str(hd_cfg.get("mode", "background")),
            clock_profiler=clock_prof,
            undo_journal=getattr(orchestrator, "undo_journal", None),
            critic=getattr(orchestrator, "critic", None),
            barrier_recovery=getattr(orchestrator, "barrier_recovery", None),
        )
        orchestrator.attach_hyperdrive(hyperdrive_exec)
        _state["hyperdrive_executor"] = hyperdrive_exec
        _state["undo_journal"] = getattr(orchestrator, "undo_journal", None)
        _state["six_clocks"] = clock_prof
    except Exception as exc:  # noqa: BLE001
        logger.debug("Hyperdrive shared stack init skipped: %s", exc)
    _state.setdefault("requests_total", 0)
    _state.setdefault("requests_5xx", 0)
    _state.setdefault("latency_total_ms", 0.0)

    gateway_cfg = settings.get("gateway") or {}
    validate_bind_auth(str(gateway_cfg.get("host", "127.0.0.1")))

    # Single-owner Streamable HTTP Shared Brain MCP server (127.0.0.1:8765/mcp)
    mcp_task = None
    mcp_server_inst = None
    mcp_cfg = settings.get("mcp") if isinstance(settings.get("mcp"), dict) else {}
    mcp_enabled = bool(mcp_cfg.get("enabled", True))
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("JARVIS_ENABLE_EMBEDDED_MCP") != "1":
        mcp_enabled = False
    if mcp_enabled:
        try:
            import asyncio
            import uvicorn
            from jarvis_one.platform.brain_mcp import BrainFacade
            from jarvis_one.platform.brain_mcp_server import (
                DEFAULT_MCP_HOST,
                DEFAULT_MCP_PORT,
                create_brain_mcp_app,
            )

            mcp_host = DEFAULT_MCP_HOST  # Strictly loopback-only.
            mcp_port = int(mcp_cfg.get("port", DEFAULT_MCP_PORT))
            brain_facade = BrainFacade(
                memory=memory,
                sleep_compute=getattr(orchestrator, "sleep_compute", None),
                ambient=getattr(orchestrator, "ambient", None),
                tool_runner=plugin_registry.context.tool_runner,
            )
            mcp_app = create_brain_mcp_app(
                memory,
                brain_facade=brain_facade,
                desktop_executor=_state.get("hyperdrive_executor"),
            )
            uv_cfg = uvicorn.Config(mcp_app, host=mcp_host, port=mcp_port, log_level="warning")
            mcp_server_inst = uvicorn.Server(uv_cfg)
            mcp_task = asyncio.create_task(mcp_server_inst.serve())
            _state["brain_mcp_url"] = f"http://{mcp_host}:{mcp_port}/mcp"
            _state["brain_facade"] = brain_facade
            logger.info("Single-owner Brain MCP server starting on http://%s:%d/mcp", mcp_host, mcp_port)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not start embedded Brain MCP server: %s", exc)

    # Digital Twin (system_manifest.sqlite) & opt-in Activity Timeline (activity_timeline.sqlite)
    timeline_inst = None
    timeline_task = None
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            from jarvis_one.platform.system_manifest import SystemManifest

            manifest = SystemManifest()
            _state["system_manifest"] = manifest
            asyncio.create_task(asyncio.to_thread(manifest.refresh, include_apps=True, include_git=True))
        except Exception as exc:  # noqa: BLE001
            logger.debug("SystemManifest init skipped: %s", exc)
        try:
            from jarvis_one.platform.activity_timeline import ActivityTimeline

            orch_cfg = settings.get("orchestrator") if isinstance(settings.get("orchestrator"), dict) else {}
            timeline_inst = ActivityTimeline(
                enabled=bool(orch_cfg.get("activity_timeline_enabled", True)),
                interval_seconds=float(orch_cfg.get("activity_timeline_interval_s", 20.0)),
                retention_days=int(orch_cfg.get("activity_timeline_retention_days", 14)),
            )
            _state["activity_timeline"] = timeline_inst
            timeline_inst.prune_old()
            timeline_task = asyncio.create_task(timeline_inst.run_loop())
        except Exception as exc:  # noqa: BLE001
            logger.debug("ActivityTimeline init skipped: %s", exc)
        # Idle 6-layer Sleep-Time maintenance loop (default every 30 min, zero GPU cost).
        sleep_task = None
        try:
            orch_cfg = settings.get("orchestrator") if isinstance(settings.get("orchestrator"), dict) else {}
            sleep_interval_s = max(60.0, float(orch_cfg.get("sleep_interval_s", 1800.0)))

            async def _idle_sleep_loop():
                while True:
                    await asyncio.sleep(sleep_interval_s)
                    try:
                        sc_ref = getattr(orchestrator, "sleep_compute", None)
                        bio_ref = getattr(orchestrator, "biomimetic", None) or getattr(memory, "biomimetic", None)
                        if sc_ref is not None:
                            await asyncio.to_thread(
                                sc_ref.consolidate_and_maintain,
                                memory,
                                timeline=timeline_inst,
                                biomimetic=bio_ref,
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Idle sleep consolidation skipped: %s", exc)

            sleep_task = asyncio.create_task(_idle_sleep_loop())
        except Exception as exc:  # noqa: BLE001
            logger.debug("Idle sleep loop skipped: %s", exc)
    else:
        sleep_task = None

    # Proactive Heartbeat & Durable Background Goal Queue (Wave 1 & 2)
    heartbeat_inst = None
    goal_queue = None
    goal_worker = None
    try:
        from jarvis_one.platform.goal_queue import DurableGoalQueue, GoalQueueWorker
        from jarvis_one.platform.heartbeat import HeartbeatDaemon

        async def _notify_hud(payload: dict[str, Any]) -> None:
            try:
                await manager.broadcast("hud:owner", {"type": "proactive_event", **payload})
            except Exception:
                pass

        async def _escalate_critical(alert: dict[str, Any]) -> None:
            await _notify_hud(alert)
            try:
                wa_send = plugin_registry.tools.get("whatsapp.send") if hasattr(plugin_registry, "tools") else None
                if wa_send is not None and callable(wa_send.handler):
                    await wa_send.handler(message=f"[JARVIS ALERT] {alert.get('message', '')}")
            except Exception:
                pass

        heartbeat_inst = HeartbeatDaemon(events=events, notify_fn=_notify_hud, escalate_fn=_escalate_critical)
        goal_queue = DurableGoalQueue()
        goal_worker = GoalQueueWorker(
            goal_queue,
            orchestrator=orchestrator,
            unified_agent=_state.get("unified_agent"),
            events=events,
            peak_shift=_state.get("peak_shift"),
            notify_fn=_notify_hud,
        )
        _state["heartbeat"] = heartbeat_inst
        _state["goal_queue"] = goal_queue
        _state["goal_worker"] = goal_worker
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            heartbeat_inst.start()
            goal_worker.start()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Heartbeat / GoalQueue setup skipped: %s", exc)

    logger.info(
        "Gateway started: integrated=%s modules=%d/%d plugins_discovered=%d "
        "proactive_started=%s auth=%s trusted_hosts=%d",
        status.is_integrated,
        status.integrated_modules,
        status.total_modules,
        len(plugin_registry.plugins),
        ",".join(started_plugins) or "none",
        "on" if gateway_token() else "off",
        len(_configured_trusted_hosts()),
    )

    yield

    # Shutdown
    if goal_worker is not None:
        await goal_worker.stop()
    if heartbeat_inst is not None:
        await heartbeat_inst.stop()
    if sleep_task is not None:
        sleep_task.cancel()
    if timeline_inst is not None:
        timeline_inst.stop()
    if timeline_task is not None:
        timeline_task.cancel()
    if mcp_server_inst is not None:
        mcp_server_inst.should_exit = True
    if mcp_task is not None:
        try:
            await mcp_task
        except Exception:  # noqa: BLE001
            pass
    try:
        await manager.broadcast("__system__", {"type": "shutdown"})
    except Exception:  # noqa: BLE001
        pass
    try:
        await plugin_registry.teardown_all()
    except Exception:  # noqa: BLE001
        logger.exception("Plugin teardown failed during shutdown")
    logger.info("Gateway stopped.")


app = FastAPI(
    title="JARVIS ONE Gateway",
    version=__version__,
    lifespan=lifespan,
)


# ── Exception contract ───────────────────────────────────────────────────────
# Every error raised by a route handler is mapped to one JSON shape:
#
#     {"detail": <safe human-readable message>, "error_type": <exc class name>}
#
#   ChatBackendError / ModelRouterError  -> 503 (a backend could not answer)
#   KeyError (unknown plugin tool)       -> 503 (the tool is unavailable)
#   ValueError                           -> 400 (the caller sent a bad value)
#   TypeError from signature mismatch    -> 400 (route/plugin kwarg drift:
#       the handler was called with arguments it does not accept)
#   any other Exception                  -> 500, generic detail, full
#       traceback logged server-side only — no message, internals or stack
#       in the response body.
#
# These are Starlette exception handlers, not middleware: they only run when
# a handler raises before a response is sent. Successful responses pass
# through untouched, so StreamingResponse bodies (e.g. SSE chat) are never
# buffered or wrapped; if a stream fails after its first byte Starlette
# keeps the partial body and re-raises instead of replacing it with JSON.
# FastAPI's own HTTPException (401/503 in routes) and RequestValidationError
# (422) handlers keep precedence — they are more specific registrations.


def _error_response(status_code: int, detail: str, error_type: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "error_type": error_type},
    )


async def _backend_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    """ChatBackendError / ModelRouterError: no backend could answer."""
    logger.warning(
        "Backend unavailable on %s %s: %s: %s",
        request.method,
        request.url.path,
        type(exc).__name__,
        exc,
    )
    fallback = (
        "chat backend unavailable"
        if isinstance(exc, ChatBackendError)
        else "model router unavailable"
    )
    return _error_response(503, str(exc) or fallback, type(exc).__name__)


async def _key_error_handler(request: Request, exc: KeyError) -> JSONResponse:
    """KeyError from the plugin registry: the requested tool does not exist."""
    key = exc.args[0] if exc.args else "unknown"
    logger.warning(
        "Unknown plugin tool on %s %s: %r",
        request.method,
        request.url.path,
        key,
    )
    return _error_response(503, f"unknown tool: {key}", type(exc).__name__)


async def _value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    """ValueError raised by a handler for a bad caller-supplied value."""
    logger.warning(
        "Invalid value on %s %s: %s",
        request.method,
        request.url.path,
        exc,
    )
    return _error_response(400, str(exc) or "invalid request", type(exc).__name__)


# CPython messages for calling a handler with the wrong arguments, e.g.
# "f() got an unexpected keyword argument 'confidence'" when a forwarding
# route and a plugin handler drift apart. Those are caller-visible contract
# mismatches (400); any other TypeError is a bug in our code (500 below).
_SIGNATURE_MISMATCH_RE = re.compile(
    r"unexpected keyword argument"
    r"|multiple values for argument"
    r"|got multiple values"
    r"|missing .*argument"
    r"|takes .* positional arguments? but .* (?:was|were) given",
    re.IGNORECASE,
)


async def _type_error_handler(request: Request, exc: TypeError) -> JSONResponse:
    if _SIGNATURE_MISMATCH_RE.search(str(exc)):
        logger.warning(
            "Handler signature mismatch on %s %s: %s",
            request.method,
            request.url.path,
            exc,
        )
        return _error_response(400, str(exc) or "invalid request", type(exc).__name__)
    logger.error(
        "Unhandled TypeError on %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return _error_response(500, "internal server error", type(exc).__name__)


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Generic fallback: log the traceback, never leak it in the body."""
    logger.error(
        "Unhandled exception on %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return _error_response(500, "internal server error", type(exc).__name__)


app.add_exception_handler(ChatBackendError, _backend_unavailable_handler)
app.add_exception_handler(ModelRouterError, _backend_unavailable_handler)
app.add_exception_handler(KeyError, _key_error_handler)
app.add_exception_handler(ValueError, _value_error_handler)
app.add_exception_handler(TypeError, _type_error_handler)
app.add_exception_handler(Exception, _unhandled_exception_handler)

# The gateway is a loopback tool by default. CORS is restricted to loopback
# origins (the bundled console is same-origin). Optional bearer-token auth
# (JARVIS_GATEWAY_TOKEN) gates /api/* plus every API schema/docs surface
# (/openapi.json, /docs, /redoc, /docs/oauth2-redirect) when
# configured, and a non-loopback bind without a token refuses to start (see
# _token_gate / validate_bind_auth). TrustedHostMiddleware (added last, so
# it runs outermost) rejects non-allowlisted Host headers with 400 before
# any of that — the DNS-rebinding guard.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"http://(127\.0\.0\.1|localhost)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _token_gate(request, call_next):
    """Optional bearer-token gate (off unless a token is configured).

    Configure via JARVIS_GATEWAY_TOKEN env var or gateway.auth_token in
    settings. When a token is configured this gates /api/* (except
    /api/health, which stays open for healthchecks) and the schema/docs
    surfaces /openapi.json, /docs, /redoc and /docs/oauth2-redirect — the
    raw schema enumerates every route, so it must not stay public just
    because the routes are gated.
    When no token is configured, token_authorized() is True and everything
    here stays open, exactly as before. The bundled console (/, /ui/*) is
    same-origin static content and remains open either way; its API calls
    need the token header when auth is enabled.

    Note: browsers cannot attach an Authorization header to the /docs
    page's own fetch of /openapi.json, so with auth on, Swagger UI will
    401 until/unless the caller supplies the bearer token some other way
    (e.g. curl -H). That is the intended fail-closed trade-off; the
    console at / is unaffected.
    """
    path = request.url.path
    is_gated_api = path.startswith("/api/") and path != "/api/health"
    # Every docs/schema surface: /redoc and the Swagger OAuth helper are
    # docs surfaces too and must not stay public when /docs is gated.
    # Trailing-slash variants ("/docs/") redirect to the canonical gated
    # path, so normalize before matching instead of leaking that redirect
    # to unauthenticated callers.
    is_gated_docs = path.rstrip("/") in (
        "/docs",
        "/redoc",
        "/docs/oauth2-redirect",
        "/openapi.json",
    )
    if request.method != "OPTIONS" and (is_gated_api or is_gated_docs):
        if not token_authorized(bearer_token(request.headers)):
            return JSONResponse(
                {"detail": "unauthorized: valid bearer token required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
    req_id = str(request.headers.get("x-request-id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", req_id):
        req_id = uuid.uuid4().hex[:12]
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _state["requests_total"] = int(_state.get("requests_total") or 0) + 1
    _state["latency_total_ms"] = float(_state.get("latency_total_ms") or 0.0) + elapsed_ms
    if response.status_code >= 500:
        _state["requests_5xx"] = int(_state.get("requests_5xx") or 0) + 1
    response.headers.setdefault("X-Request-ID", req_id)
    response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.1f}"
    return response


app.add_middleware(
    _DynamicTrustedHostMiddleware,
    allowed_hosts=_configured_trusted_hosts(),
)


def main() -> int:
    """Run the gateway server (entry point for `jarvis-gateway`)."""
    import uvicorn

    settings = _state.get("settings", {}) or load_settings()
    gateway_cfg = settings.get("gateway", {})
    host = gateway_cfg.get("host", "127.0.0.1")
    port = gateway_cfg.get("port", 8000)
    validate_bind_auth(str(host))
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────────────────

from jarvis_one.gateway import routes  # noqa: E402
from jarvis_one.gateway.web import WEB_DIR  # noqa: E402

app.include_router(routes.router)
app.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")
