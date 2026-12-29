"""Single-owner Streamable HTTP Shared Brain MCP Server (`127.0.0.1:8765/mcp`).

All AIs (JARVIS orchestrator, sub-workers, HUD, WhatsApp, VS Code, Antigravity IDE,
CLI agents) talk to ONE single-owner in-process ``MemoryAPI`` + ``BrainFacade``
instance behind an ``asyncio.Lock`` write lock.

Security invariants:
  - Strictly bound to ``127.0.0.1:8765``.
  - ``Host`` header allowlist (403 Forbidden on non-localhost against DNS rebinding).
  - ``Origin`` header allowlist (403 Forbidden on non-localhost origins).
  - Mandatory local bearer token (``JARVIS_MCP_TOKEN``, constant-time comparison).
  - Trust Ring enforcement on writes (Ring 0 owner / Ring 1 worker / Ring 3 external).

Exposes 7 compact tools:
  1. ``brain_recall``
  2. ``brain_remember``
  3. ``brain_forget``
  4. ``brain_brief``
  5. ``brain_pc_search``
  6. ``brain_code_search``
  7. ``brain_status``
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .biomimetic_memory import TRUST_RING_EXTERNAL, TRUST_RING_OWNER, TRUST_RING_WORKER
from .brain_mcp import BrainFacade
from .paths import DATA_DIR

logger = logging.getLogger("jarvis_one.platform.brain_mcp_server")

MCP_PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_MCP_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
    "2026-07-28",
)
DEFAULT_MCP_HOST = "127.0.0.1"
DEFAULT_MCP_PORT = 8765
DEFAULT_MCP_URL = f"http://{DEFAULT_MCP_HOST}:{DEFAULT_MCP_PORT}/mcp"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]", "testserver"})
_LOOPBACK_ORIGINS = frozenset(
    {
        "http://127.0.0.1",
        "http://localhost",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:8765",
        "http://localhost:8765",
    }
)

_RING0_AGENTS = frozenset({"jarvis", "hud", "jarvis-hud", "cli", "vscode", "antigravity", "ide", "os", "owner"})
_RING1_AGENTS = frozenset({"coder", "worker", "subworker", "idle_maintenance", "sleep_compute", "orchestrator", "critic"})


def _token_file_path() -> Path:
    return DATA_DIR / ".mcp_token"


def get_or_create_mcp_token(*, create: bool = True) -> str:
    """Resolve `JARVIS_MCP_TOKEN` from env or local `data/.mcp_token` (fail-closed)."""
    env_tok = str(os.environ.get("JARVIS_MCP_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    tpath = _token_file_path()
    try:
        if tpath.is_file():
            existing = tpath.read_text(encoding="utf-8").strip()
            if len(existing) >= 24:
                return existing
    except OSError:
        pass
    if not create:
        return ""
    tok = secrets.token_urlsafe(32)
    try:
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(tok, encoding="utf-8")
        try:
            os.chmod(tpath, 0o600)
        except OSError:
            pass
    except OSError as exc:
        logger.warning("Could not persist MCP token file %s: %s", tpath, exc)
    return tok


def _extract_host(raw_host: str) -> str:
    h = str(raw_host or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end != -1 else h
    if h.count(":") == 1:
        return h.split(":", 1)[0]
    return h


def _resolve_agent_trust_ring(agent_id: str, requested_ring: Optional[int] = None) -> int:
    """Compute effective Trust Ring; untrusted agents can never escalate above their tier."""
    aid = str(agent_id or "external").strip().lower()
    if aid in _RING0_AGENTS:
        floor_ring = TRUST_RING_OWNER
    elif aid in _RING1_AGENTS:
        floor_ring = TRUST_RING_WORKER
    else:
        floor_ring = TRUST_RING_EXTERNAL
    if requested_ring is None or isinstance(requested_ring, bool):
        return floor_ring
    try:
        parsed_ring = int(requested_ring)
    except (TypeError, ValueError):
        return floor_ring
    return max(floor_ring, min(TRUST_RING_EXTERNAL, parsed_ring))


BRAIN_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "brain_recall",
        "description": "Search the unified shared brain (biomimetic 2-hop typed graph, HGP triples, and split-brain-filtered archival vectors).",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "description": "Natural-language recall query."},
                "wings": {"type": "array", "items": {"type": "string"}, "description": "Optional scoping wings (e.g. global_user, project:ai, external_knowledge)."},
                "room": {"type": "string", "description": "Optional topic room filter."},
                "top_k": {"type": "integer", "default": 8, "minimum": 1, "maximum": 30},
                "max_trust_ring": {"type": "integer", "minimum": 0, "maximum": 3},
                "session_id": {"type": "string", "default": "default"},
                "rerank": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "brain_remember",
        "description": "Write or supersede a fact, lesson, or HGP triple in the shared brain (enforces Trust Rings and Foresight valid_until TTL).",
        "inputSchema": {
            "type": "object",
            "required": ["content"],
            "properties": {
                "content": {"type": "string"},
                "entity": {"type": "string", "default": ""},
                "slot": {"type": "string", "default": ""},
                "category": {"type": "string", "default": "general"},
                "network": {"type": "string", "enum": ["world", "experience", "observation", "opinion"], "default": "world"},
                "wing": {"type": "string", "default": "global_user"},
                "room": {"type": "string", "default": ""},
                "agent_id": {"type": "string", "default": "vscode"},
                "trust_ring": {"type": "integer", "minimum": 0, "maximum": 3},
                "valid_until": {"type": "string", "description": "Optional ISO-8601 expiry for temporary Foresight state."},
                "subject": {"type": "string", "default": ""},
                "predicate": {"type": "string", "default": ""},
                "object": {"type": "string", "default": ""},
                "confidence": {"type": "number", "default": 0.9},
                "importance": {"type": "number", "default": 0.75},
            },
        },
    },
    {
        "name": "brain_forget",
        "description": "Soft-delete and tombstone a fact across biomimetic, semantic.sqlite, and archival_chroma (kills split-brain).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "memory_id": {"type": "string", "default": ""},
                "node_id": {"type": "integer", "minimum": 1},
                "entity": {"type": "string", "default": ""},
                "slot": {"type": "string", "default": ""},
                "category": {"type": "string", "default": ""},
                "wing": {"type": "string", "default": "global_user"},
                "agent_id": {"type": "string", "default": "vscode"},
                "trust_ring": {"type": "integer", "minimum": 0, "maximum": 3},
            },
        },
    },
    {
        "name": "brain_brief",
        "description": "Return compact Core Context: top Ring-0 facts, HGP triples, active overrides / Foresight TTLs, and latest working brief.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wing": {"type": "string", "default": "global_user"},
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 30},
            },
        },
    },
    {
        "name": "brain_pc_search",
        "description": "Search local files and folders across the PC (uses Everything es.exe when available, else fast walk).",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "folder": {"type": "string", "default": "."},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "brain_code_search",
        "description": "Search indexed repository symbols, functions, classes, and snippets via local CodeGraph.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 15, "minimum": 1, "maximum": 50},
            },
        },
    },
    {
        "name": "brain_status",
        "description": "Return shared brain health, WAL status, vector counts, biomimetic node/triple/tombstone totals.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "desktop_observe",
        "description": "Observe the active or scoped Windows app UIA snapshot (Ring-3 framed, Privacy Blinder enforced).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "default": ""},
                "only_app": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "desktop_run_task",
        "description": "Run a desktop goal through Hyperdrive in the active mode (dry_run|background|drive|guide).",
        "inputSchema": {
            "type": "object",
            "required": ["goal"],
            "properties": {
                "goal": {"type": "string"},
                "mode": {"type": "string", "enum": ["dry_run", "background", "drive", "guide"]},
            },
        },
    },
    {
        "name": "desktop_act",
        "description": "Dispatch one compact Hyperdrive verb or instant relative command through the safety gate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "object"},
                "command": {"type": "string"},
            },
        },
    },
    {
        "name": "desktop_point",
        "description": "Highlight a UI control with the Teach/Guide overlay (zero clicks, zero cursor move).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": ""},
                "text": {"type": "string", "default": ""},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "style": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "desktop_set_mode",
        "description": "Set Hyperdrive execution mode (dry_run|background|drive|guide) and optional only_app scope lock.",
        "inputSchema": {
            "type": "object",
            "required": ["mode"],
            "properties": {
                "mode": {"type": "string", "enum": ["dry_run", "background", "drive", "guide"]},
                "only_app": {"type": "string"},
            },
        },
    },
    {
        "name": "desktop_stop",
        "description": "Immediately trigger HARD_STOP and release all held keys/buttons.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


class SingleOwnerBrainMCP:
    """Thread-safe / async-locked single-owner dispatcher for the 7 compact brain MCP tools."""

    def __init__(self, memory: Any, brain_facade: Optional[BrainFacade] = None, desktop_executor: Any = None) -> None:
        self.memory = memory
        self.brain = brain_facade or BrainFacade(memory=memory)
        self._write_lock = asyncio.Lock()
        self._desktop = desktop_executor

    def _get_desktop(self) -> Any:
        if self._desktop is None:
            from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor  # noqa: PLC0415

            self._desktop = HyperdriveStreamExecutor(mode="background")
        return self._desktop

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        args = dict(arguments or {})
        if name == "brain_recall":
            return await asyncio.to_thread(
                self.memory.brain_recall,
                str(args.get("query") or ""),
                session_id=str(args.get("session_id") or "default"),
                wings=args.get("wings"),
                room=args.get("room"),
                max_trust_ring=args.get("max_trust_ring"),
                top_k=int(args.get("top_k") or 8),
                rerank=bool(args.get("rerank", True)),
            )

        if name == "brain_remember":
            agent_id = str(args.get("agent_id") or "vscode").strip()
            eff_ring = _resolve_agent_trust_ring(agent_id, args.get("trust_ring"))
            async with self._write_lock:
                return await asyncio.to_thread(
                    self.memory.brain_remember,
                    str(args.get("content") or ""),
                    entity=str(args.get("entity") or ""),
                    slot=str(args.get("slot") or ""),
                    category=str(args.get("category") or "general"),
                    network=str(args.get("network") or "world"),
                    wing=str(args.get("wing") or "global_user"),
                    room=str(args.get("room") or ""),
                    agent_id=agent_id,
                    trust_ring=eff_ring,
                    valid_until=args.get("valid_until"),
                    subject=str(args.get("subject") or ""),
                    predicate=str(args.get("predicate") or ""),
                    obj=str(args.get("object") or ""),
                    confidence=float(args.get("confidence") if args.get("confidence") is not None else 0.9),
                    importance=float(args.get("importance") if args.get("importance") is not None else 0.75),
                )

        if name == "brain_forget":
            agent_id = str(args.get("agent_id") or "vscode").strip()
            eff_ring = _resolve_agent_trust_ring(agent_id, args.get("trust_ring"))
            mem_id = str(args.get("memory_id") or args.get("node_id") or "")
            node_id_raw = args.get("node_id")
            try:
                node_id = int(node_id_raw) if node_id_raw is not None else None
            except (TypeError, ValueError):
                node_id = None
            async with self._write_lock:
                return await asyncio.to_thread(
                    self.memory.brain_forget,
                    str(args.get("query") or ""),
                    memory_id=mem_id,
                    node_id=node_id,
                    entity=str(args.get("entity") or ""),
                    slot=str(args.get("slot") or ""),
                    category=str(args.get("category") or ""),
                    wing=str(args.get("wing") or "global_user"),
                    agent_id=agent_id,
                    trust_ring=eff_ring,
                )

        if name == "brain_brief":
            wing = str(args.get("wing") or "global_user")
            limit = int(args.get("limit") or 8)
            brief_data = await asyncio.to_thread(self.memory.brain_brief, wing=wing, limit=limit)
            if wing == "global_user" and self.brain.sleep_compute is not None:
                try:
                    latest = await asyncio.to_thread(self.brain.sleep_compute.get_latest)
                    brief_data["working_brief"] = str((latest or {}).get("brief") or "")
                except Exception:  # noqa: BLE001
                    brief_data["working_brief"] = ""
            return brief_data

        if name == "brain_pc_search":
            return await asyncio.to_thread(
                self.brain.pc_search,
                str(args.get("query") or ""),
                folder=str(args.get("folder") or "."),
                limit=int(args.get("limit") or 20),
            )

        if name == "brain_code_search":
            q = str(args.get("query") or "")
            lim = int(args.get("limit") or 15)
            cg = self.brain.code_graph
            if hasattr(cg, "search_symbols"):
                hits = await asyncio.to_thread(cg.search_symbols, q, limit=lim)
            elif hasattr(cg, "search"):
                hits = await asyncio.to_thread(cg.search, q, limit=lim)
            else:
                hits = []
            return {"ok": True, "query": q, "results": hits}

        if name == "brain_status":
            status = await asyncio.to_thread(self.memory.brain_status)
            return {
                "ok": True,
                "service": "jarvis-brain-mcp",
                "tools": [t["name"] for t in BRAIN_TOOL_DEFINITIONS],
                "single_owner": True,
                "memory": status,
            }

        if name == "desktop_observe":
            desk = self._get_desktop()
            app = str(args.get("app") or "")
            only_app = str(args.get("only_app") or "")
            if only_app:
                desk.privacy_blinder.only_app = only_app.strip().lower()
            snap = await asyncio.to_thread(desk.uia.snapshot_foreground, app=app, raise_window=False)
            return {
                "ok": True,
                "mode": desk.mode,
                "only_app": desk.privacy_blinder.only_app,
                "title": snap.title,
                "process_name": snap.process_name,
                "blocked": snap.blocked,
                "control_count": len(snap.controls),
                "screen_data": snap.to_prompt_text(wrap_ring3=True),
            }

        if name == "desktop_set_mode":
            desk = self._get_desktop()
            new_mode = desk.set_mode(str(args.get("mode") or "background"))
            if "only_app" in args and args.get("only_app") is not None:
                desk.privacy_blinder.only_app = str(args.get("only_app") or "").strip().lower()
            return {"ok": True, "mode": new_mode, "only_app": desk.privacy_blinder.only_app}

        if name == "desktop_stop":
            desk = self._get_desktop()
            if desk.interrupt_hook is not None:
                desk.interrupt_hook.hard_stop(reason="mcp_stop")
            desk.actuator.release_all()
            if desk.overlay is not None and desk.overlay.is_running:
                desk.overlay.clear()
            return {"ok": True, "control_state": "HARD_STOP"}

        if name == "desktop_point":
            desk = self._get_desktop()
            action = {
                "op": "guide_only",
                "name": str(args.get("name") or ""),
                "text": str(args.get("text") or ""),
                "style": str(args.get("style") or ""),
            }
            if args.get("x") is not None:
                action["x"] = float(args["x"])
            if args.get("y") is not None:
                action["y"] = float(args["y"])
            res, route = await asyncio.to_thread(desk.execute_action, action)
            return {"ok": bool(res.get("ok")), "route": route, "result": res}

        if name == "desktop_act":
            desk = self._get_desktop()
            cmd = str(args.get("command") or "").strip()
            if cmd:
                gm = await asyncio.to_thread(desk.run_instant_command, cmd)
                if gm is not None:
                    return gm
                return {"ok": False, "error": f"unmatched_instant_command:{cmd}"}
            action = args.get("action")
            if not isinstance(action, dict):
                return {"ok": False, "error": "provide 'action' dict or 'command' string"}
            res, route = await asyncio.to_thread(desk.execute_action, action)
            return {"ok": bool(res.get("ok")), "route": route, "mode": desk.mode, "result": res}

        if name == "desktop_run_task":
            desk = self._get_desktop()
            if args.get("mode"):
                desk.set_mode(str(args["mode"]))
            run_res = await asyncio.to_thread(desk.run_stream_goal, str(args.get("goal") or ""), max_turns=3)
            return run_res.to_dict()

        raise KeyError(f"Unknown MCP tool: {name}")


def create_brain_mcp_app(
    memory: Any,
    *,
    brain_facade: Optional[BrainFacade] = None,
    desktop_executor: Any = None,
    bearer_token: Optional[str] = None,
    allowed_origins: Optional[set[str]] = None,
    allowed_hosts: Optional[set[str]] = None,
) -> Any:
    """Create the hardened Streamable HTTP ASGI app serving `/mcp` on `127.0.0.1:8765`."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    dispatcher = SingleOwnerBrainMCP(memory=memory, brain_facade=brain_facade, desktop_executor=desktop_executor)
    token = (bearer_token if bearer_token is not None else get_or_create_mcp_token(create=True)).strip()
    hosts = frozenset(h.lower() for h in allowed_hosts) if allowed_hosts else _LOOPBACK_HOSTS
    origins = frozenset(o.rstrip("/").lower() for o in allowed_origins) if allowed_origins else _LOOPBACK_ORIGINS

    def _security_error(request: Request, *, require_auth: bool) -> Optional[JSONResponse]:
        raw_host = str(request.headers.get("host") or "")
        host = _extract_host(raw_host)
        if host and host not in hosts:
            return JSONResponse(
                {"error": "host_forbidden", "detail": f"Non-localhost Host rejected: {raw_host}"},
                status_code=403,
            )
        origin = str(request.headers.get("origin") or "").strip().rstrip("/").lower()
        if origin and origin not in origins:
            return JSONResponse(
                {"error": "origin_forbidden", "detail": f"Cross-origin MCP request rejected: {origin}"},
                status_code=403,
            )
        if require_auth:
            if not token:
                return JSONResponse({"error": "unauthorized", "detail": "JARVIS_MCP_TOKEN not configured"}, status_code=401)
            auth = str(request.headers.get("authorization") or "")
            expected = f"Bearer {token}"
            if not hmac.compare_digest(auth.encode("utf-8"), expected.encode("utf-8")):
                return JSONResponse({"error": "unauthorized", "detail": "Valid Bearer token required"}, status_code=401)
        return None

    from .mcp_extensions import MCPTaskRegistry, SkillCatalog

    skill_catalog = SkillCatalog(roots=(Path(__file__).resolve().parents[3] / "skills" / "learned",))
    task_registry = MCPTaskRegistry()

    async def health(_request: Request) -> JSONResponse:
        err = _security_error(_request, require_auth=False)
        if err is not None:
            return err
        try:
            skills_count = len(skill_catalog.list_skills()) if (skill_catalog is not None and hasattr(skill_catalog, "list_skills")) else 0
        except Exception:  # noqa: BLE001
            skills_count = 0
        return JSONResponse(
            {
                "ok": True,
                "service": "jarvis-brain-mcp",
                "single_owner": True,
                "tools": len(BRAIN_TOOL_DEFINITIONS),
                "skills_verified": skills_count,
                "task_registry_ready": task_registry is not None,
            }
        )

    async def mcp_endpoint(request: Request) -> JSONResponse:
        err = _security_error(request, require_auth=True)
        if err is not None:
            return err
        proto_hdr = str(request.headers.get("mcp-protocol-version") or "").strip()
        if proto_hdr and proto_hdr not in SUPPORTED_MCP_PROTOCOL_VERSIONS:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32600,
                        "message": f"Unsupported MCP-Protocol-Version: {proto_hdr}",
                    },
                },
                status_code=400,
            )
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}},
                status_code=400,
            )
        if not isinstance(payload, dict):
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected JSON object"}},
                status_code=400,
            )
        req_id = payload.get("id")
        method = str(payload.get("method") or "")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        headers = {"MCP-Protocol-Version": MCP_PROTOCOL_VERSION}
        if request.headers.get("mcp-method"):
            headers["Mcp-Method"] = str(request.headers["mcp-method"])
        if request.headers.get("mcp-name"):
            headers["Mcp-Name"] = str(request.headers["mcp-name"])

        if method == "initialize":
            requested_ver = str(params.get("protocolVersion") or "").strip()
            negotiated_ver = (
                requested_ver
                if requested_ver in SUPPORTED_MCP_PROTOCOL_VERSIONS
                else "2025-11-25"
            )
            init_headers = {**headers, "MCP-Protocol-Version": negotiated_ver}
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": negotiated_ver,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "jarvis-brain-mcp", "version": "1.0.0"},
                    },
                },
                headers=init_headers,
            )
        if method in {"notifications/initialized", "initialized"} or (req_id is None and method.startswith("notifications/")):
            return Response(status_code=202, headers=headers)
        req_meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        resp_meta = {"protocolVersion": MCP_PROTOCOL_VERSION, "stateless": True}
        if req_meta:
            resp_meta["clientMeta"] = req_meta

        if method == "ping":
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {}}, headers=headers)
        if method == "server/discover":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "supportedVersions": list(SUPPORTED_MCP_PROTOCOL_VERSIONS),
                        "serverInfo": {"name": "jarvis-brain-mcp", "version": "1.1.0"},
                        "capabilities": {"tools": {"listChanged": False}},
                        "tools": BRAIN_TOOL_DEFINITIONS,
                        "_meta": resp_meta,
                    },
                },
                headers=headers,
            )
        if method == "tools/list":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": req_id, "result": {"tools": BRAIN_TOOL_DEFINITIONS, "_meta": resp_meta}},
                headers=headers,
            )
        if method == "tools/call":
            tname = str(params.get("name") or "")
            raw_targs = params.get("arguments")
            if raw_targs is not None and not isinstance(raw_targs, dict):
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: arguments must be an object"}},
                    status_code=200,
                    headers=headers,
                )
            targs = raw_targs or {}
            try:
                res = await dispatcher.call_tool(tname, targs)
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)}],
                            "structuredContent": res,
                            "isError": False,
                            "_meta": resp_meta,
                        },
                    },
                    headers=headers,
                )
            except KeyError as exc:
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": str(exc)}},
                    status_code=200,
                    headers=headers,
                )
            except (TypeError, ValueError) as exc:
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Invalid params: {exc}"}},
                    status_code=200,
                    headers=headers,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("MCP tool %s failed", tname)
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}],
                            "isError": True,
                        },
                    },
                    headers=headers,
                )
        return JSONResponse(
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
            headers=headers,
        )

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/mcp", mcp_endpoint, methods=["POST"]),
        ]
    )
    app.state.brain_mcp_dispatcher = dispatcher
    return app


def run_stdio_forwarder(url: str = DEFAULT_MCP_URL, *, bearer_token: Optional[str] = None) -> int:
    """Thin stateless stdio -> HTTP JSON-RPC forwarder to `http://127.0.0.1:8765/mcp`.

    Never opens SQLite or ChromaDB directly, eliminating Windows dual-writer locks.
    """
    token = (bearer_token if bearer_token is not None else get_or_create_mcp_token(create=False)).strip()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        req_id = None
        try:
            parsed = json.loads(raw)
            req_id = parsed.get("id")
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        # Bypass HTTP_PROXY/HTTPS_PROXY on loopback so local bearer token is never leaked to a proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, data=raw.encode("utf-8"), headers=headers, method="POST")
        try:
            with opener.open(req, timeout=30.0) as http_resp:
                body = http_resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            body = json.dumps(
                {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": f"HTTP {exc.code}: {err_body[:240]}"}}
            )
        except Exception as exc:  # noqa: BLE001
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32001,
                        "message": f"JARVIS Brain MCP unreachable at {url} (start gateway first): {exc}",
                    },
                }
            )
        # Skip stdout echo for pure notifications (no id).
        if req_id is not None:
            sys.stdout.write(body.strip() + "\n")
            sys.stdout.flush()
    return 0
