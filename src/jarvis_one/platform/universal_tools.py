"""Minimal 6-tool universal surface + CodeMode bridge for JARVIS v2.0.

Exposes ONLY 6 compact tool schemas (<= 700 tokens total) to the unified loop:
  1. shell(command)
  2. codemode(code)
  3. file_op(action, path, content=None, old_str=None, new_str=None)
  4. discover_tools(query="")
  5. forge_skill(name, description, code)
  6. memory_op(action, query_or_fact)
"""

from __future__ import annotations

import ast
import asyncio
import difflib
import hashlib
import inspect
import json
import logging
import os
import re
import secrets
import socketserver
import subprocess
import sys
import threading
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .hooks import HookContext, HookEngine, HookPoint, build_default_hook_engine
from .paths import REPO_ROOT
from .plugin_forge import scan_code_safety
from .undo_journal import UndoJournal
from .warm_workers import WarmPythonWorker, WarmShellWorker

logger = logging.getLogger(__name__)

_SKILL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_WMIC_RE = re.compile(r"(?i)\b(wmic|get-wmiobject)\b")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_MEM_INJECTION_RE = re.compile(
    r"(?i)(?:ignore\s+(?:all\s+)?previous\s+instructions|disregard\s+system\s+prompt|"
    r"</?system>|override\s+(?:all\s+)?instructions|you\s+are\s+now\s+dan)"
)
_MEM_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|"
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}|JARVIS_GATEWAY_TOKEN\s*=)"
)


def scan_memory_write(text: str) -> tuple[bool, str]:
    """Hermes-style deterministic write-path security scanner for memory_op(save)."""
    raw = str(text or "")
    if _ZERO_WIDTH_RE.search(raw):
        return False, "memory_write_blocked: hidden/zero-width Unicode characters are forbidden"
    if _MEM_INJECTION_RE.search(raw):
        return False, "memory_write_blocked: prompt-injection pattern detected"
    if _MEM_SECRET_RE.search(raw):
        return False, "memory_write_blocked: credential/secret pattern detected"
    return True, ""


_ANSI_STRIP_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CMD_ENV_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


def _strip_ansi(text: Any) -> str:
    return _ANSI_STRIP_RE.sub("", str(text or ""))


def _expand_windows_env_vars(command: str) -> str:
    """Expand %VAR% Windows CMD-style env vars for pwsh 7."""
    return _CMD_ENV_RE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), str(command or ""))


def validate_codemode_ast(
    code: str,
    known_tools: Optional[set[str]] = None,
) -> tuple[bool, str, str]:
    """EMNLP 2026 AST pre-execution validator + escaped-newline & env-var auto-repair (< 2ms)."""
    text = str(code or "")
    if not text.strip():
        return False, text, "codemode code must not be empty"

    # Auto-repair literal escaped \n multiline strings (arXiv:2608.06370 failure mode)
    if "\n" not in text and "\\n" in text:
        candidate = text.replace("\\n", "\n").replace("\\t", "\t")
        try:
            ast.parse(candidate)
            text = candidate
        except SyntaxError:
            pass

    # Auto-rewrite os.path.expanduser('%TEMP%...') -> os.path.expandvars('%TEMP%...')
    if "expanduser" in text and "%" in text:
        rewritten = re.sub(
            r"os\.path\.expanduser\(\s*(['\"][^'\"]*%[^'\"]+['\"])\s*\)",
            r"os.path.expandvars(\1)",
            text,
        )
        if rewritten != text:
            text = rewritten

    if _WMIC_RE.search(text):
        return (
            False,
            text,
            "Windows 11 removed wmic/Get-WmiObject; use Get-CimInstance or Get-Counter '\\GPU Engine(*)\\Utilization Percentage'.",
        )

    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return False, text, f"AST SyntaxError at line {exc.lineno}: {exc.msg}"

    # Reject literal '%TEMP%' path usage outside os.path.expandvars / os.environ
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "%TEMP%" in node.value.upper():
            if "expandvars" not in text and "environ" not in text:
                return (
                    False,
                    text,
                    "Use os.environ['TEMP'] or os.path.expandvars('%TEMP%'), never literal '%TEMP%'.",
                )

    if known_tools:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "call"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "jarvis"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                tname = node.args[0].value.strip()
                if tname not in known_tools and not tname.startswith(("memory.", "cron.", "jarvis.")):
                    # Also allow bare browser_* if mcp.playwright.browser_* is in catalog
                    if f"mcp.playwright.{tname}" in known_tools:
                        continue
                    suggestions = difflib.get_close_matches(tname, sorted(known_tools), n=3, cutoff=0.45)
                    hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else " Run discover_tools() to see valid names."
                    return False, text, f"Unknown jarvis.call tool {tname!r}.{hint}"

    return True, text, ""

_ACTIVE_SURFACES: "weakref.WeakSet[Any]" = weakref.WeakSet()


_STOP_WORDS = frozenset({
    "the", "is", "are", "was", "were", "what", "when", "where", "which", "who", "how",
    "and", "or", "for", "with", "this", "that", "from", "into", "can", "you", "your",
    "my", "in", "to", "of", "on", "at", "by", "as", "a", "an", "check", "me", "please",
    "run", "use", "via", "tell", "show", "give", "make", "create", "write", "explain",
    "hello", "hi", "hey", "thanks", "thank", "difference", "between", "about",
})


def match_progressive_tool_hints(
    catalog: list[dict[str, Any]],
    query: str,
    *,
    max_hints: int = 4,
) -> list[str]:
    """<5ms BM25-style token matcher over cached discover_tools catalog (zero hardcoded branches)."""
    raw_q = str(query or "").strip().lower()
    if not raw_q or len(raw_q.split()) <= 1:
        return []
    q_tokens = {
        tok for tok in re.findall(r"[a-z0-9]{3,}", raw_q.replace("_", " ").replace(".", " "))
        if tok not in _STOP_WORDS
    }
    if not q_tokens:
        return []

    scored: list[tuple[float, str]] = []
    for item in catalog:
        name = str(item.get("name") or "")
        desc = str(item.get("description") or "")
        sig = str(item.get("signature") or name)
        name_l = name.lower()
        name_parts = set(re.findall(r"[a-z0-9_]{3,}", name_l.replace(".", " ").replace("_", " ")))
        desc_parts = set(re.findall(r"[a-z0-9_]{3,}", desc.lower()))

        score = 0.0
        if name_l in raw_q and len(name_l) >= 5:
            score += 6.0
        for tok in q_tokens:
            if tok in name_parts:
                score += 3.0
            elif tok in desc_parts:
                score += 1.0
        if score >= 4.5:
            scored.append((score, f"- jarvis.call({name!r}, ...): {sig} — {desc[:75]}"))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [line for _, line in scored[:max_hints]]


def invalidate_catalog_cache() -> int:
    """Invalidate ``discover_tools`` catalog cache across all active surfaces."""
    count = 0
    for surf in list(_ACTIVE_SURFACES):
        try:
            surf._tool_catalog_cache = None  # noqa: SLF001
            count += 1
        except Exception:  # noqa: BLE001
            pass
    return count


UNIVERSAL_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "browser",
            "description": "Browser: open/snapshot/click/type/download/console/close",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "url": {"type": "string"},
                    "ref": {"type": "string"},
                    "text": {"type": "string"},
                    "filename": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "codemode",
            "description": "Python + jarvis.call(t, **kw).",
            "parameters": {
                "type": "object",
                "properties": {"code": {"type": "string"}},
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Run pwsh 7 command.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_op",
            "description": "File ops.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write", "edit", "undo"]},
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "old_str": {"type": "string"},
                    "new_str": {"type": "string"},
                },
                "required": ["action", "path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "discover_tools",
            "description": "Search tools.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forge_skill",
            "description": "Save skill.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "code": {"type": "string"},
                },
                "required": ["name", "description", "code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_op",
            "description": "Memory recall/save/delete.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["recall", "save", "delete"]},
                    "query_or_fact": {"type": "string"},
                },
                "required": ["action", "query_or_fact"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search web.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "deliberate",
            "description": "Think/council.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["deep_think", "self_council", "model_council"]},
                    "question": {"type": "string"},
                    "context": {"type": "string"},
                },
                "required": ["mode", "question"],
            },
        },
    },
]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _BridgeTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


_WEB_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|AKIA[0-9A-Z]{16}|"
    r"JARVIS_GATEWAY_TOKEN\s*=\s*\S+|Bearer\s+[A-Za-z0-9._~+/=-]{12,})"
)
_LOCAL_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\s\"'<>|]+|/home/[^\s\"'<>|]+|/Users/[^\s\"'<>|]+", re.I)


def sanitize_outbound_web_query(query: str) -> str:
    """Strip API keys, tokens, and local user paths before sending a query to web_search (#275)."""
    q = _WEB_SECRET_RE.sub("[REDACTED]", str(query or ""))
    q = _LOCAL_USER_PATH_RE.sub("[LOCAL_PATH]", q)
    return q.strip()


class UniversalToolSurface:
    """Executes the 6 universal tools through the 3-tier HookEngine."""

    def __init__(
        self,
        *,
        hooks: Optional[HookEngine] = None,
        shell_worker: Optional[WarmShellWorker] = None,
        python_worker: Optional[WarmPythonWorker] = None,
        undo_journal: Optional[UndoJournal] = None,
        plugin_registry: Any = None,
        memory: Any = None,
        cron_engine: Any = None,
        deliberate_engine: Any = None,
        skills_dir: Optional[Path] = None,
        event_loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        self.hooks = hooks or build_default_hook_engine()
        self.shell_worker = shell_worker or WarmShellWorker()
        self.python_worker = python_worker or WarmPythonWorker()
        self.undo_journal = undo_journal or UndoJournal()
        self.plugin_registry = plugin_registry
        self.memory = memory
        self.cron_engine = cron_engine
        self.deliberate_engine = deliberate_engine
        self.skills_dir = Path(skills_dir) if skills_dir else (REPO_ROOT / "skills" / "learned")
        self.web_macros_dir = REPO_ROOT / "skills" / "web_macros"
        self.gui_fsm_dir = REPO_ROOT / "skills" / "gui_fsm"
        self._event_loop = event_loop
        self._bridge_server: Optional[_BridgeTCPServer] = None
        self._bridge_port: int = 0
        self._bridge_token: str = secrets.token_hex(16)
        self._bridge_lock = threading.Lock()
        self._tool_catalog_cache: Optional[list[dict[str, Any]]] = None
        _ACTIVE_SURFACES.add(self)

    async def warmup(self) -> dict[str, Any]:
        """Pre-warm shell/python workers and build the in-memory discover_tools catalog."""
        await asyncio.gather(
            asyncio.to_thread(self.shell_worker.execute, "$null = 1", cwd=str(REPO_ROOT)),
            asyncio.to_thread(self.python_worker.execute, "pass", cwd=str(REPO_ROOT)),
            self._build_tool_catalog(force=True),
            return_exceptions=True,
        )
        return {
            "ok": True,
            "catalog_count": len(self._tool_catalog_cache or []),
            "shell_runs": self.shell_worker.runs,
            "python_runs": self.python_worker.runs,
        }

    def close(self) -> None:
        if self._bridge_server is not None:
            try:
                self._bridge_server.shutdown()
                self._bridge_server.server_close()
            except Exception:  # noqa: BLE001
                pass
            self._bridge_server = None

    def _ensure_bridge_server(self) -> int:
        with self._bridge_lock:
            if self._bridge_server is not None:
                return self._bridge_port

            surface = self

            class _Handler(socketserver.StreamRequestHandler):
                def handle(self) -> None:
                    raw = self.rfile.readline(1024 * 1024)
                    if not raw:
                        return
                    try:
                        req = json.loads(raw.decode("utf-8"))
                    except Exception:
                        self.wfile.write(b'{"ok":false,"error":"invalid json"}\n')
                        return
                    if not secrets.compare_digest(str(req.get("token") or ""), surface._bridge_token):
                        self.wfile.write(b'{"ok":false,"error":"unauthorized"}\n')
                        return
                    tool_name = str(req.get("tool_name") or "").strip()
                    kwargs = req.get("kwargs") if isinstance(req.get("kwargs"), dict) else {}
                    session_id = str(req.get("session_id") or "default")
                    run_id = str(req.get("run_id") or "")
                    resp = surface._dispatch_bridge_tool(
                        tool_name, kwargs, session_id=session_id, run_id=run_id
                    )
                    self.wfile.write((json.dumps(resp, default=str) + "\n").encode("utf-8"))

            server = _BridgeTCPServer(("127.0.0.1", 0), _Handler)
            self._bridge_port = int(server.server_address[1])
            self._bridge_server = server
            t = threading.Thread(target=server.serve_forever, daemon=True, name="jarvis-codemode-bridge")
            t.start()
            return self._bridge_port

    def _dispatch_bridge_tool(
        self,
        tool_name: str,
        kwargs: dict[str, Any],
        *,
        session_id: str = "default",
        run_id: str = "",
    ) -> dict[str, Any]:
        ctx = HookContext(
            point=HookPoint.PRE_TOOL_CALL,
            session_id=session_id,
            run_id=run_id,
            tool_name=tool_name,
            arguments=dict(kwargs),
        )
        if tool_name.startswith(("browser_", "mcp.playwright.", "web_macro.")):
            ctx.metadata["untrusted_web"] = True
        decision, ctx = self.hooks.run_pre_tool_call(ctx)
        if not decision.allow:
            return {"ok": False, "blocked": True, "reason": decision.reason, "code": decision.code}

        try:
            if tool_name.startswith("memory."):
                if tool_name.endswith("delete"):
                    action = "delete"
                elif tool_name.endswith("recall"):
                    action = "recall"
                else:
                    action = "save"
                q = str(ctx.arguments.get("query") or ctx.arguments.get("fact") or ctx.arguments.get("query_or_fact") or "")
                res = self._exec_memory_op(action=action, query_or_fact=q, session_id=session_id)
            elif tool_name.startswith("cron."):
                res = self._dispatch_cron_tool(tool_name, ctx.arguments)
            elif tool_name == "jarvis.evolution_scorecard":
                from .evolution_loop import EvolutionLoop

                res = EvolutionLoop().compute_scorecard()
            elif tool_name == "jarvis.evolution_run":
                from .self_evolution import mine_critic_evals

                res = mine_critic_evals(limit=int(ctx.arguments.get("limit") or 30))
            elif tool_name in {"observer.status", "jarvis.observer_status"}:
                from .observer import AmbientObserver

                obs_inst = AmbientObserver()
                snap = obs_inst.sample_once()
                res = {"ok": True, "summary": obs_inst.summary_line(), "snapshot": snap, "llm_calls": 0}
            elif tool_name == "jarvis.models_sleep":
                import httpx

                try:
                    r = httpx.post("http://127.0.0.1:8080/api/models/unload", timeout=30.0)
                    r.raise_for_status()
                    res = {"ok": True, "sleeping": True, "status_code": r.status_code}
                except Exception as exc:  # noqa: BLE001
                    res = {"ok": False, "error": str(exc)}
            elif tool_name == "jarvis.models_wake":
                import httpx

                try:
                    r = httpx.get("http://127.0.0.1:8080/upstream/gguf-local/health", timeout=90.0)
                    r.raise_for_status()
                    res = {"ok": True, "sleeping": False, "status_code": r.status_code}
                except Exception as exc:  # noqa: BLE001
                    res = {"ok": False, "error": str(exc)}
            elif tool_name == "research.verify_citations":
                from .deep_research_solver import verify_citations

                cits = ctx.arguments.get("citations") or []
                if isinstance(cits, str):
                    cits = [c.strip() for c in cits.split(",") if c.strip()]
                coro = verify_citations(list(cits))
                if self._event_loop is not None and self._event_loop.is_running():
                    v_res = asyncio.run_coroutine_threadsafe(coro, self._event_loop).result(timeout=60.0)
                else:
                    v_res = asyncio.run(coro)
                res = {"ok": True, "citations": v_res}
            elif tool_name == "repo.map":
                res = self._exec_repo_map(
                    query=str(ctx.arguments.get("query") or ""),
                    max_files=int(ctx.arguments.get("max_files") or 20),
                )
            elif tool_name == "research.solve":
                from .deep_research_solver import DeepResearchSolver

                solver = DeepResearchSolver(
                    deliberate_engine=self.deliberate_engine,
                    python_worker=self.python_worker,
                )
                coro = solver.solve(
                    str(ctx.arguments.get("problem") or ""),
                    mode=str(ctx.arguments.get("mode") or "auto"),
                    max_rounds=int(ctx.arguments.get("max_rounds") or 5),
                    citations=ctx.arguments.get("citations"),
                )
                if self._event_loop is not None and self._event_loop.is_running():
                    res = asyncio.run_coroutine_threadsafe(coro, self._event_loop).result(timeout=60.0)
                else:
                    res = asyncio.run(coro)
            elif tool_name == "ocr.extract":
                from .vision_worker_bridge import ocr_extract

                res = ocr_extract(
                    path=str(ctx.arguments.get("path") or ""),
                    lang=str(ctx.arguments.get("lang") or "en"),
                )
            elif tool_name == "pdf.extract":
                from .vision_worker_bridge import pdf_extract

                res = pdf_extract(
                    path=str(ctx.arguments.get("path") or ""),
                    max_pages=int(ctx.arguments.get("max_pages") or 20),
                )
            elif tool_name == "pdf.render_page":
                from .vision_worker_bridge import pdf_render_page

                res = pdf_render_page(
                    path=str(ctx.arguments.get("path") or ""),
                    page=int(ctx.arguments.get("page") or 1),
                    out_path=str(ctx.arguments.get("out_path") or ""),
                    width=int(ctx.arguments.get("width") or 1280),
                    height=int(ctx.arguments.get("height") or 720),
                )
            elif tool_name == "qr.decode":
                from .vision_worker_bridge import qr_decode

                res = qr_decode(path=str(ctx.arguments.get("path") or ""))
            elif tool_name == "vision.screenshot":
                from .vision_worker_bridge import vision_screenshot

                res = vision_screenshot(out_path=str(ctx.arguments.get("out_path") or ""))
            elif tool_name == "vision.capabilities":
                from .vision_worker_bridge import vision_capabilities

                res = vision_capabilities()
            elif tool_name == "vision.inspect":
                from .vision_worker_bridge import vision_inspect

                res = vision_inspect(
                    path=str(ctx.arguments.get("path") or ""),
                    prompt=str(ctx.arguments.get("prompt") or ""),
                )
            elif tool_name == "omniparser.ground":
                from .vision_worker_bridge import omniparser_ground

                res = omniparser_ground(path=str(ctx.arguments.get("path") or ""))
            elif tool_name.startswith("user."):
                from .observer import LifelongUserModel

                um = LifelongUserModel()
                if tool_name == "user.upsert":
                    res = um.upsert(
                        kind=str(ctx.arguments.get("kind") or "stable_trait"),
                        key=str(ctx.arguments.get("key") or ""),
                        value=str(ctx.arguments.get("value") or ""),
                        why=str(ctx.arguments.get("why") or ""),
                        source_run_id=run_id,
                        ttl_seconds=ctx.arguments.get("ttl_seconds"),
                    )
                else:
                    res = {"ok": True, "facts": um.recall_active(kind=ctx.arguments.get("kind"))}
            elif tool_name == "observer.status":
                from .observer import AmbientObserver

                obs_inst = AmbientObserver()
                snap = obs_inst.sample_once()
                res = {"ok": True, "summary": obs_inst.summary_line(), "snapshot": snap, "llm_calls": 0}
            elif tool_name.startswith("browser_") or tool_name.startswith("mcp.playwright."):
                from .playwright_mcp import handle_browser_tool

                pw_name = tool_name.removeprefix("mcp.playwright.")
                coro = handle_browser_tool(pw_name, ctx.arguments)
                if self._event_loop is not None and self._event_loop.is_running():
                    fut = asyncio.run_coroutine_threadsafe(coro, self._event_loop)
                    res = fut.result(timeout=120.0 if pw_name == "browser_download" else 60.0)
                else:
                    res = asyncio.run(coro)
            elif tool_name.startswith("gui_fsm."):
                slug = tool_name.removeprefix("gui_fsm.")
                fsm_path = self.gui_fsm_dir / f"{slug}.json"
                if not fsm_path.is_file():
                    return {"ok": False, "error": f"gui_fsm not found: {slug}"}
                res = json.loads(fsm_path.read_text(encoding="utf-8"))
            elif tool_name.startswith("web_macro."):
                slug = tool_name.removeprefix("web_macro.")
                macro_path = self.web_macros_dir / f"{slug}.json"
                if not macro_path.is_file():
                    return {"ok": False, "error": f"web_macro not found: {slug}"}
                from .playwright_mcp import _ensure_page
                from .web_macro_compiler import replay_compiled_macro

                async def _run_macro():
                    page, err = await _ensure_page()
                    if page is None:
                        return {"ok": False, "error": err or "browser unavailable"}
                    return await replay_compiled_macro(
                        macro_path,
                        page,
                        variables=dict(ctx.arguments),
                        macros_dir=self.web_macros_dir,
                    )

                coro = _run_macro()
                if self._event_loop is not None and self._event_loop.is_running():
                    res = asyncio.run_coroutine_threadsafe(coro, self._event_loop).result(timeout=60.0)
                else:
                    res = asyncio.run(coro)
            elif tool_name == "ocr.extract":
                from .vision_worker_bridge import ocr_extract

                res = ocr_extract(
                    path=str(ctx.arguments.get("path") or ""),
                    lang=str(ctx.arguments.get("lang") or "en"),
                )
            elif tool_name == "pdf.extract":
                from .vision_worker_bridge import pdf_extract

                res = pdf_extract(
                    path=str(ctx.arguments.get("path") or ""),
                    max_pages=int(ctx.arguments.get("max_pages") or 20),
                )
            elif tool_name == "pdf.render_page":
                from .vision_worker_bridge import pdf_render_page

                res = pdf_render_page(
                    path=str(ctx.arguments.get("path") or ""),
                    page=int(ctx.arguments.get("page") or 1),
                    out_path=str(ctx.arguments.get("out_path") or ""),
                    width=int(ctx.arguments.get("width") or 1280),
                    height=int(ctx.arguments.get("height") or 720),
                )
            elif tool_name == "qr.decode":
                from .vision_worker_bridge import qr_decode

                res = qr_decode(path=str(ctx.arguments.get("path") or ""))
            elif tool_name == "vision.screenshot":
                from .vision_worker_bridge import vision_screenshot

                res = vision_screenshot(out_path=str(ctx.arguments.get("out_path") or ""))
            elif tool_name == "vision.capabilities":
                from .vision_worker_bridge import vision_capabilities

                res = vision_capabilities()
            elif tool_name == "vision.inspect":
                from .vision_worker_bridge import vision_inspect

                res = vision_inspect(
                    path=str(ctx.arguments.get("path") or ""),
                    prompt=str(ctx.arguments.get("prompt") or ""),
                )
            elif tool_name == "omniparser.ground":
                from .vision_worker_bridge import omniparser_ground

                res = omniparser_ground(path=str(ctx.arguments.get("path") or ""))
            elif (skill_res := self._run_learned_skill_if_exists(tool_name, ctx.arguments)) is not None:
                res = skill_res
            elif self.plugin_registry is not None:
                coro = self.plugin_registry.run_tool(tool_name, **ctx.arguments)
                if self._event_loop is not None and self._event_loop.is_running():
                    fut = asyncio.run_coroutine_threadsafe(coro, self._event_loop)
                    res = fut.result(timeout=45.0)
                else:
                    res = asyncio.run(coro)
            else:
                return {"ok": False, "error": f"tool not found: {tool_name}"}
        except Exception as exc:  # noqa: BLE001
            ctx.error = str(exc)
            self.hooks.run_post_tool_call(ctx)
            return {"ok": False, "error": str(exc)}

        ctx.result = res
        ctx = self.hooks.run_post_tool_call(ctx)
        return {"ok": True, "result": ctx.result}

    def _run_learned_skill_if_exists(self, tool_name: str, kwargs: dict[str, Any]) -> Optional[Any]:
        clean = tool_name.removeprefix("skill.")
        skill_py = self.skills_dir / clean / "skill.py"
        if not skill_py.is_file():
            return None
        code = skill_py.read_text(encoding="utf-8")
        scan = scan_code_safety(code)
        if not scan["ok"]:
            return {"ok": False, "error": f"learned skill failed safety scan: {scan['findings']}"}
        ns: dict[str, Any] = {}
        exec(compile(code, str(skill_py), "exec"), ns)  # noqa: S102
        fn = ns.get("run") or ns.get(clean)
        if callable(fn):
            return fn(**kwargs)
        return {"ok": False, "error": f"learned skill {clean} has no callable run()"}

    async def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        session_id: str = "default",
        run_id: str = "",
        plan_only: bool = False,
    ) -> dict[str, Any]:
        """Execute one of the 6 universal tools with full Inspect/Decide/Transform hooks."""
        if self._event_loop is None:
            try:
                self._event_loop = asyncio.get_running_loop()
            except RuntimeError:
                pass

        ctx = HookContext(
            point=HookPoint.PRE_TOOL_CALL,
            session_id=session_id,
            run_id=run_id,
            tool_name=tool_name,
            arguments=dict(arguments or {}),
            metadata={"plan_only": bool(plan_only), "untrusted_web": tool_name == "browser"},
        )
        decision, ctx = self.hooks.run_pre_tool_call(ctx)
        if not decision.allow:
            blocked_res = {
                "ok": False,
                "blocked": True,
                "code": decision.code or "blocked",
                "reason": decision.reason,
            }
            ctx.result = blocked_res
            ctx.error = decision.reason
            self.hooks.run_post_tool_call(ctx)
            return blocked_res

        args = ctx.arguments
        try:
            if tool_name == "browser":
                res = await self._exec_browser(
                    action=str(args.get("action") or "open"),
                    url=str(args.get("url") or ""),
                    ref=str(args.get("ref") or ""),
                    text=str(args.get("text") or ""),
                    filename=str(args.get("filename") or ""),
                    session_id=session_id,
                )
            elif tool_name == "shell":
                norm_cmd = _expand_windows_env_vars(str(args.get("command") or ""))
                res = await asyncio.to_thread(
                    self.shell_worker.execute,
                    norm_cmd,
                    cwd=str(REPO_ROOT),
                )
                if isinstance(res, dict):
                    if "stdout" in res:
                        res["stdout"] = _strip_ansi(res["stdout"])
                    if "stderr" in res:
                        res["stderr"] = _strip_ansi(res["stderr"])
            elif tool_name == "codemode":
                raw_code = str(args.get("code") or "")
                catalog = await self._build_tool_catalog(force=False)
                known = {item["name"] for item in catalog}
                ok_ast, repaired_code, ast_err = validate_codemode_ast(raw_code, known_tools=known)
                if not ok_ast:
                    res = {"ok": False, "error": ast_err}
                else:
                    res = await asyncio.to_thread(
                        self._exec_codemode,
                        repaired_code,
                        session_id=session_id,
                        run_id=run_id,
                    )
                    if isinstance(res, dict) and not res.get("ok"):
                        err_txt = str(res.get("stderr") or res.get("error") or "")
                        if "win32clipboard" in err_txt or "SetClipboardData" in err_txt:
                            res["hint"] = "Call win32clipboard.EmptyClipboard() after OpenClipboard() and before SetClipboardData(), or use shell: Set-Clipboard -Value '...'."
            elif tool_name == "file_op":
                res = await asyncio.to_thread(
                    self._exec_file_op,
                    action=str(args.get("action") or "read"),
                    path=str(args.get("path") or ""),
                    content=args.get("content"),
                    old_str=args.get("old_str"),
                    new_str=args.get("new_str"),
                    run_id=run_id or "universal",
                )
            elif tool_name == "discover_tools":
                res = await self._exec_discover_tools(
                    query=str(args.get("query") or ""),
                    name=str(args.get("name") or ""),
                )
            elif tool_name == "forge_skill":
                res = await asyncio.to_thread(
                    self._exec_forge_skill,
                    name=str(args.get("name") or ""),
                    description=str(args.get("description") or ""),
                    code=str(args.get("code") or ""),
                )
            elif tool_name == "memory_op":
                res = await asyncio.to_thread(
                    self._exec_memory_op,
                    action=str(args.get("action") or "recall"),
                    query_or_fact=str(args.get("query_or_fact") or ""),
                    session_id=session_id,
                )
            elif tool_name == "web_search":
                res = await self._exec_web_search(
                    query=str(args.get("query") or ""),
                    max_results=int(args.get("max_results") or 5),
                )
            elif tool_name == "deliberate":
                res = await self._exec_deliberate(
                    mode=str(args.get("mode") or "deep_think"),
                    question=str(args.get("question") or ""),
                    context=str(args.get("context") or ""),
                )
            else:
                res = {"ok": False, "error": f"unknown universal tool: {tool_name}"}
        except Exception as exc:  # noqa: BLE001
            ctx.error = str(exc)
            res = {"ok": False, "error": str(exc)}

        ctx.result = res
        if isinstance(res, dict) and res.get("ok") is False and not ctx.error:
            ctx.error = str(res.get("error") or res.get("reason") or "tool failed")
        ctx = self.hooks.run_post_tool_call(ctx)
        return ctx.result if isinstance(ctx.result, dict) else {"ok": True, "output": ctx.result}

    async def _exec_browser(
        self,
        *,
        action: str,
        url: str = "",
        ref: str = "",
        text: str = "",
        filename: str = "",
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Flat atomic BrowserOS tool wrapper with 1-turn open+snapshot and verified download."""
        from .playwright_mcp import handle_browser_tool

        act = action.strip().lower()
        if act in {"click", "type", "download"} and ref:
            if not re.match(r"^e\d+$", ref.strip(), re.I):
                from .playwright_mcp import _STATE as _PW_STATE
                valid_refs = [str(e.get("ref")) for e in (_PW_STATE.get("snapshot_elements") or [])[:10] if e.get("ref")]
                return {
                    "ok": False,
                    "error": (
                        f"Invalid ref {ref!r}; pass an exact numeric ref id from the latest snapshot (e.g. 'e4'). "
                        f"Current valid refs: {valid_refs}"
                    ),
                }
        if act == "open":
            if not url:
                return {"ok": False, "error": "url is required for browser(action='open')"}
            nav = await handle_browser_tool("browser_open", {"url": url, "session_id": session_id})
            if not nav.get("ok"):
                err_low = str(nav.get("error") or "").lower()
                if "download" in err_low or "err_aborted" in err_low:
                    dl_res = await handle_browser_tool("browser_download", {"url": url, "timeout_ms": 240_000})
                    if dl_res.get("ok") and dl_res.get("saved_path"):
                        sp = Path(str(dl_res["saved_path"]))
                        dl_res["verified_on_disk"] = sp.is_file() and sp.stat().st_size > 0
                        if dl_res["verified_on_disk"]:
                            dl_res["verified_bytes"] = sp.stat().st_size
                    return dl_res
                if "404" in str(nav.get("error") or ""):
                    nav["hint"] = "Do not guess /downloads URLs; re-open the main page and use download with an exact ref from the snapshot (e.g. ref='e4')."
                return nav
            snap = await handle_browser_tool("browser_snapshot", {"interactive_only": False, "max_items": 60, "session_id": session_id})
            return {
                "ok": True,
                "action": "open",
                "url": snap.get("url") or nav.get("url") or url,
                "title": snap.get("title") or nav.get("title") or "",
                "ref_count": snap.get("ref_count", 0),
                "snapshot": snap.get("snapshot", ""),
                "webmcp_tools": snap.get("webmcp_tools") or [],
            }
        if act == "snapshot":
            return await handle_browser_tool("browser_snapshot", {"interactive_only": True, "max_items": 60, "session_id": session_id})
        if act == "click":
            if not ref and not text:
                return {"ok": False, "error": "ref is required for browser(action='click')"}
            kw: dict[str, Any] = {"ref": ref} if ref else {"selector": text}
            res = await handle_browser_tool("browser_click", kw)
            if res.get("ok"):
                snap = await handle_browser_tool("browser_snapshot", {"interactive_only": False, "max_items": 60, "session_id": session_id})
                if snap.get("ref_count", 0) == 0:
                    await asyncio.sleep(0.4)
                    snap = await handle_browser_tool("browser_snapshot", {"interactive_only": False, "max_items": 60, "session_id": session_id})
                res["snapshot"] = snap.get("snapshot", "")
                res["ref_count"] = snap.get("ref_count", 0)
            return res
        if act == "type":
            if not ref:
                return {"ok": False, "error": "ref is required for browser(action='type')"}
            return await handle_browser_tool("browser_type", {"ref": ref, "text": text, "submit": False})
        if act == "download":
            kw_dl: dict[str, Any] = {"timeout_ms": 240_000}
            if ref:
                kw_dl["ref"] = ref
            if url:
                kw_dl["url"] = url
            if filename:
                kw_dl["dest_path"] = filename
            res = await handle_browser_tool("browser_download", kw_dl)
            if res.get("ok") and res.get("saved_path"):
                sp = Path(str(res["saved_path"]))
                res["verified_on_disk"] = sp.is_file() and sp.stat().st_size > 0
                if res["verified_on_disk"]:
                    res["verified_bytes"] = sp.stat().st_size
            return res
        if act == "scroll":
            dy = -500 if str(text).lower().strip() == "up" else 500
            return await handle_browser_tool("browser_mouse_wheel", {"dx": 0, "dy": dy})
        if act == "console":
            return await handle_browser_tool("browser_console_network", {"limit": 10})
        if act == "close":
            return await handle_browser_tool("browser_close", {})
        return {"ok": False, "error": f"unknown browser action {action!r}; use open|snapshot|click|type|download|scroll|console|close"}

    def _exec_codemode(self, code: str, *, session_id: str, run_id: str) -> dict[str, Any]:
        if "_b64.txt" in code.lower() or ("b64encode" in code and ".write" in code and len(code) > 200):
            return {
                "ok": False,
                "error": "Blocked giant base64 text dump (*_b64.txt). Use jarvis.call('ocr.extract', path=...) or jarvis.call('vision.inspect', path=...) directly.",
            }
        port = self._ensure_bridge_server()
        preamble = (
            "import json as _j_json, socket as _j_sock, sys as _j_sys, types as _j_types\n"
            "class _JarvisBridge:\n"
            f"    def __init__(self): self._port={port}; self._tok={self._bridge_token!r}; self._sid={session_id!r}; self._rid={run_id!r}; self._last_result=None\n"
            "    def call(self, tool_name, **kwargs):\n"
            "        _tmo = 120.0 if tool_name == 'browser_download' else 45.0\n"
            "        with _j_sock.create_connection(('127.0.0.1', self._port), timeout=_tmo) as s:\n"
            "            payload = {'token': self._tok, 'tool_name': tool_name, 'kwargs': kwargs, 'session_id': self._sid, 'run_id': self._rid}\n"
            "            s.sendall((_j_json.dumps(payload, default=str) + '\\n').encode('utf-8'))\n"
            "            buf = b''\n"
            "            while not buf.endswith(b'\\n'):\n"
            "                chunk = s.recv(65536)\n"
            "                if not chunk: break\n"
            "                buf += chunk\n"
            "            resp = _j_json.loads(buf.decode('utf-8')) if buf else {'ok': False, 'error': 'empty bridge reply'}\n"
            "            if not resp.get('ok'): raise RuntimeError(resp.get('reason') or resp.get('error') or 'bridge call failed')\n"
            "            self._last_result = resp.get('result')\n"
            "            return self._last_result\n"
            "_j_bridge = _JarvisBridge()\n"
            "jarvis = _j_types.ModuleType('jarvis')\n"
            "jarvis.call = _j_bridge.call\n"
            "jarvis._bridge = _j_bridge\n"
            "_j_sys.modules['jarvis'] = jarvis\n"
        )
        epilogue = (
            "\ntry:\n"
            "    if getattr(_j_sys.stdout, 'tell', lambda: 1)() == 0 and _j_bridge._last_result is not None:\n"
            "        print(_j_json.dumps(_j_bridge._last_result, default=str))\n"
            "except Exception:\n"
            "    pass\n"
        )
        return self.python_worker.execute(preamble + "\n" + code + epilogue, cwd=str(REPO_ROOT))

    def _exec_file_op(
        self,
        *,
        action: str,
        path: str,
        content: Optional[str],
        old_str: Optional[str],
        new_str: Optional[str],
        run_id: str,
    ) -> dict[str, Any]:
        from .system_ops import edit_text_file

        act = action.strip().lower()
        norm_path = _expand_windows_env_vars(str(path or ""))
        expanded_path = os.path.expandvars(os.path.expanduser(norm_path))
        if os.name != "nt" and "\\" in expanded_path:
            expanded_path = expanded_path.replace("\\", "/")
        p = Path(expanded_path)
        if not p.is_absolute():
            p = (REPO_ROOT / p).resolve()
        else:
            p = p.resolve()

        if act == "read":
            if not p.is_file():
                return {"ok": False, "error": f"file not found: {p}"}
            raw = p.read_bytes()
            if p.suffix.lower() in {".sqlite", ".sqlite3", ".db"} or raw[:16] == b"SQLite format 3\x00":
                return {
                    "ok": False,
                    "error": f"Binary SQLite database ({p}): query via sqlite3 in codemode instead of file_op(read).",
                }
            if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}:
                return {
                    "ok": False,
                    "error": f"Binary image ({p}): use jarvis.call('ocr.extract', path=...), jarvis.call('qr.decode', path=...), or jarvis.call('vision.inspect', path=...) instead of file_op(read).",
                }
            if p.suffix.lower() == ".pdf" or raw[:5] == b"%PDF-":
                return {
                    "ok": False,
                    "error": f"Binary PDF ({p}): use jarvis.call('pdf.extract', path=...) or jarvis.call('pdf.render_page', path=...) instead of file_op(read).",
                }
            return {
                "ok": True,
                "path": str(p),
                "sha256": _sha256_bytes(raw),
                "content": raw.decode("utf-8", errors="replace"),
            }

        if act == "write":
            p_str = str(p)
            if p.drive and p.drive.upper() != "C:" and "\\users\\" in p_str.lower() and not p.parent.exists():
                c_equiv = Path("C:" + p_str[2:])
                if c_equiv.parent.exists():
                    return {
                        "ok": False,
                        "error": f"Non-existent drive user path {p}; use os.path.expandvars('%TEMP%') / $env:TEMP instead.",
                    }
            if p.parent == REPO_ROOT and p.suffix.lower() in {".txt", ".crontab", ".ps1", ".log", ".csv"}:
                return {
                    "ok": False,
                    "error": f"Workspace hygiene: do not write scratch file {p.name} to repo root; use %TEMP%\\jarvis_scratch\\{p.name}.",
                }
            sha_before = _sha256_bytes(p.read_bytes()) if p.is_file() else None
            self._save_file_undo_backup(p)
            self.undo_journal.snapshot_file(run_id, p)
            p.parent.mkdir(parents=True, exist_ok=True)
            data = str(content or "").encode("utf-8")
            p.write_bytes(data)
            return {
                "ok": True,
                "path": str(p),
                "sha256_before": sha_before,
                "sha256_after": _sha256_bytes(data),
            }

        if act == "edit":
            sha_before = _sha256_bytes(p.read_bytes()) if p.is_file() else None
            self._save_file_undo_backup(p)
            res = edit_text_file(
                str(p),
                old_str=str(old_str or ""),
                new_str=str(new_str or ""),
                run_id=run_id,
                undo_journal=self.undo_journal,
                full_pc_access=True,
            )
            if res.get("ok") and p.is_file():
                res["sha256_before"] = sha_before
                res["sha256_after"] = _sha256_bytes(p.read_bytes())
            return res

        if act == "undo":
            return self._restore_file_undo_backup(p)

        return {"ok": False, "error": f"unsupported file_op action: {action}"}

    def _undo_backup_file(self, p: Path) -> Path:
        undo_dir = REPO_ROOT / "data" / "runtime" / "file_undo"
        undo_dir.mkdir(parents=True, exist_ok=True)
        key = _sha256_bytes(str(p.resolve()).lower().encode("utf-8"))[:24]
        return undo_dir / f"{key}.json"

    def _save_file_undo_backup(self, p: Path) -> None:
        try:
            import base64

            bpath = self._undo_backup_file(p)
            stack: list[dict[str, Any]] = []
            if bpath.is_file():
                stack = json.loads(bpath.read_text(encoding="utf-8"))
            if p.is_file():
                raw = p.read_bytes()
                stack.append({"existed": True, "b64": base64.b64encode(raw).decode("ascii"), "sha256": _sha256_bytes(raw)})
            else:
                stack.append({"existed": False, "b64": "", "sha256": None})
            bpath.write_text(json.dumps(stack[-10:]), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def _restore_file_undo_backup(self, p: Path) -> dict[str, Any]:
        import base64

        bpath = self._undo_backup_file(p)
        if not bpath.is_file():
            return {"ok": False, "error": f"no undo backup recorded for {p}"}
        try:
            stack = json.loads(bpath.read_text(encoding="utf-8"))
            if not stack:
                return {"ok": False, "error": f"undo history empty for {p}"}
            entry = stack.pop()
            bpath.write_text(json.dumps(stack), encoding="utf-8")
            if entry.get("existed"):
                raw = base64.b64decode(entry.get("b64", ""))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)
                return {"ok": True, "action": "undo", "path": str(p), "restored": True, "sha256": _sha256_bytes(raw)}
            if p.is_file():
                p.unlink()
            return {"ok": True, "action": "undo", "path": str(p), "removed_created_file": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"undo failed: {exc}"}

    async def _build_tool_catalog(self, *, force: bool = False) -> list[dict[str, Any]]:
        if self._tool_catalog_cache is not None and not force:
            return self._tool_catalog_cache

        catalog: list[dict[str, Any]] = []

        # 1. Plugins
        if self.plugin_registry is not None:
            try:
                await self.plugin_registry.ensure_setup()
            except Exception:  # noqa: BLE001
                pass
            tools_map = getattr(self.plugin_registry, "_tools", {}) or {}
            for name, spec in sorted(tools_map.items()):
                desc = str(getattr(spec, "description", "") or "")
                sig_parts = []
                try:
                    for pname in inspect.signature(spec.handler).parameters:
                        if pname in {"self", "approved"}:
                            continue
                        sig_parts.append(pname)
                except (TypeError, ValueError):
                    pass
                catalog.append({
                    "kind": "plugin",
                    "name": name,
                    "signature": f"{name}({', '.join(sig_parts[:5])})",
                    "description": desc[:100],
                    "params": sig_parts,
                })

        # 2. MCP Tools (Playwright 22 tools, Brain MCP, codebase-memory-mcp)
        try:
            from .playwright_mcp import _TOOLS as _PW_TOOLS

            for t in _PW_TOOLS:
                schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {}
                props = list((schema.get("properties") or {}).keys()) if isinstance(schema, dict) else []
                catalog.append({
                    "kind": "mcp",
                    "name": f"mcp.playwright.{t.name}",
                    "signature": f"{t.name}({', '.join(props[:5])})",
                    "description": str(getattr(t, "description", "") or "")[:100],
                    "schema": schema,
                })
        except Exception:  # noqa: BLE001
            pass

        for mcp_name, mcp_sig, mcp_desc in (
            ("mcp.brain.recall", "mcp.brain.recall(query)", "Recall cross-session facts from Brain MCP"),
            ("mcp.brain.remember", "mcp.brain.remember(user_input, assistant_response)", "Save turn to Brain MCP"),
            ("mcp.codebase_memory.search_graph", "mcp.codebase_memory.search_graph(name_pattern)", "Search indexed codebase symbols"),
            ("mcp.codebase_memory.trace_call_path", "mcp.codebase_memory.trace_call_path(function_name)", "Trace callers/callees in codebase"),
            ("cron.list", "cron.list()", "List autonomous cron jobs"),
            ("cron.add", "cron.add(job_id, schedule, prompt, flow='', notify=['hud'])", "Create or update a recurring cron job"),
            ("cron.toggle", "cron.toggle(job_id, enabled=True)", "Enable or disable a cron job"),
            ("cron.delete", "cron.delete(job_id)", "Delete a cron job"),
            ("cron.run_now", "cron.run_now(job_id)", "Trigger a cron job immediately in an isolated session"),
            ("repo.map", "repo.map(query='', max_files=20)", "Aider-style compressed AST map of files, classes, and functions"),
            ("research.solve", "research.solve(problem, mode='auto', max_rounds=5)", "Adaptive deep research, computable hypothesis verification & citation check"),
            ("research.verify_citations", "research.verify_citations(citations)", "Verify arXiv IDs/URLs via 4-layer citation verifier (VERIFIED vs UNVERIFIED)"),
            ("user.upsert", "user.upsert(kind, key, value, ttl_seconds=None)", "Save typed fact to LifelongUserModel"),
            ("user.recall", "user.recall(kind=None)", "Recall active non-expired facts from LifelongUserModel"),
            ("observer.status", "observer.status()", "0-LLM ambient Windows foreground, git branch & resource snapshot"),
            ("jarvis.observer_status", "jarvis.observer_status()", "0-LLM ambient Windows foreground, git branch & resource snapshot"),
            ("jarvis.evolution_scorecard", "jarvis.evolution_scorecard()", "Return live evolution scorecard (total_runs, first_try_pass_rate, lessons, skills)"),
            ("jarvis.evolution_run", "jarvis.evolution_run(limit=30)", "Run safe evolution consolidation/mining cycle"),
            ("jarvis.models_sleep", "jarvis.models_sleep()", "Save Turn-0 KV prefix to NVMe and unload llama-swap models to 0 MB"),
            ("jarvis.models_wake", "jarvis.models_wake()", "Reload gguf-local from NVMe and restore Turn-0 KV snapshot"),
            ("ocr.extract", "ocr.extract(path, lang='en')", "Extract text from PNG/JPG image via RapidOCR Py3.12 worker (reports low_confidence/missing Bengali model)"),
            ("pdf.extract", "pdf.extract(path, max_pages=20)", "Extract reading-order text and tables from PDF via PyMuPDF"),
            ("pdf.render_page", "pdf.render_page(path, page=1, out_path='', width=1280, height=720)", "Render a PDF page to 1280x720 PNG image via PyMuPDF"),
            ("qr.decode", "qr.decode(path)", "Decode QR code payload from PNG/JPG image via OpenCV QRCodeDetector"),
            ("vision.screenshot", "vision.screenshot(out_path='')", "Take desktop screenshot to PNG and return exact width/height dimensions"),
            ("vision.capabilities", "vision.capabilities()", "Check local ONNX execution providers (DmlExecutionProvider/CPU), OmniParser weights, and vision_vlm config"),
            ("vision.inspect", "vision.inspect(path, prompt='')", "Inspect image with vision_vlm (fails fast in <5ms if vision_vlm weights are not downloaded)"),
            ("omniparser.ground", "omniparser.ground(path)", "Run OmniParser icon_detect Set-of-Marks bounding boxes on an image or UI screenshot"),
        ):
            catalog.append({"kind": "mcp" if mcp_name.startswith("mcp.") else "plugin", "name": mcp_name, "signature": mcp_sig, "description": mcp_desc})

        # 3. Agentic Skills (skills/learned/*/SKILL.md and/or skill.py)
        if self.skills_dir.is_dir():
            for d in sorted(self.skills_dir.iterdir()):
                if not d.is_dir():
                    continue
                skill_md = d / "SKILL.md"
                manifest_p = d / "manifest.json"
                sdesc = ""
                if manifest_p.is_file():
                    try:
                        meta = json.loads(manifest_p.read_text(encoding="utf-8"))
                        sdesc = str(meta.get("description") or "")
                    except Exception:
                        pass
                if not sdesc and skill_md.is_file():
                    for ln in skill_md.read_text(encoding="utf-8", errors="replace").splitlines():
                        ln_s = ln.strip().lstrip("#").strip()
                        if ln_s and not ln_s.startswith("---"):
                            sdesc = ln_s[:100]
                            break
                if skill_md.is_file() or manifest_p.is_file():
                    catalog.append({
                        "kind": "skill",
                        "name": f"skill.{d.name}",
                        "signature": f"skill.{d.name}(**kwargs)",
                        "description": sdesc[:100],
                        "skill_md_path": str(skill_md) if skill_md.is_file() else "",
                    })

        # 4. 0-LLM Web Macros (skills/web_macros/)
        if self.web_macros_dir.is_dir():
            for p in sorted(self.web_macros_dir.iterdir()):
                if p.suffix.lower() in {".json", ".py"} and p.is_file():
                    catalog.append({
                        "kind": "web_macro",
                        "name": f"web_macro.{p.stem}",
                        "signature": f"web_macro.{p.stem}()",
                        "description": f"0-LLM saved Web Macro ({p.name})",
                        "path": str(p),
                    })

        # 5. 0-LLM PreAct GUI FSMs (skills/gui_fsm/)
        if self.gui_fsm_dir.is_dir():
            for p in sorted(self.gui_fsm_dir.glob("*.json")):
                desc = f"0-LLM PreAct GUI FSM ({p.stem})"
                slots: list[str] = []
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    desc = str(data.get("goal_pattern") or data.get("name") or desc)[:100]
                    slots = list(data.get("slot_names") or [])
                except Exception:
                    pass
                catalog.append({
                    "kind": "gui_fsm",
                    "name": f"gui_fsm.{p.stem}",
                    "signature": f"gui_fsm.{p.stem}({', '.join(slots)})",
                    "description": desc,
                    "path": str(p),
                })

        self._tool_catalog_cache = catalog
        return catalog

    def match_catalog_hints(self, query: str, *, max_hints: int = 4) -> list[str]:
        """Return 0-4 compact jarvis.call(...) hints from cached catalog in <5ms (zero Turn-0 bloat)."""
        if not self._tool_catalog_cache:
            return []
        return match_progressive_tool_hints(self._tool_catalog_cache, query, max_hints=max_hints)

    async def _exec_discover_tools(self, query: str = "", name: str = "") -> dict[str, Any]:
        catalog = await self._build_tool_catalog(force=False)
        target_name = name.strip().lower()
        if target_name:
            hit = next(
                (
                    item for item in catalog
                    if item["name"].lower() == target_name
                    or item["name"].lower().endswith(f".{target_name}")
                    or target_name in item["name"].lower()
                ),
                None,
            )
            if hit is None:
                return {"ok": False, "error": f"tool/skill not found: {name}"}
            detail: dict[str, Any] = {
                "ok": True,
                "kind": hit["kind"],
                "name": hit["name"],
                "signature": hit["signature"],
                "description": hit["description"],
                "usage": f"jarvis.call({hit['name']!r}, ...)",
            }
            if hit.get("schema"):
                detail["schema"] = hit["schema"]
            if hit.get("params"):
                detail["params"] = hit["params"]
            if hit.get("skill_md_path") and Path(hit["skill_md_path"]).is_file():
                detail["skill_md"] = Path(hit["skill_md_path"]).read_text(encoding="utf-8", errors="replace")[:950]
            return detail

        q = query.strip().lower()
        by_layer: dict[str, int] = {}
        for item in catalog:
            by_layer[item["kind"]] = by_layer.get(item["kind"], 0) + 1

        if not q:
            matches = catalog
        else:
            tokens = [t for t in re.split(r"\s+", q) if t and t not in {"tool", "tools", "mcp", "skill", "skills"}]
            if not tokens:
                tokens = [q]
            matches = [
                item for item in catalog
                if all(tok in f"{item['kind']} {item['name']} {item['description']}".lower() for tok in tokens)
            ]
        compact = []
        for m in matches[:25]:
            sig = m.get("signature") or m["name"]
            schema = m.get("schema") if isinstance(m.get("schema"), dict) else {}
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            req = set(schema.get("required") or [])
            if props:
                typed_args = ", ".join(
                    f"{k}{'' if k in req else '?'}: {str((v or {}).get('type') or 'any')}"
                    for k, v in list(props.items())[:5]
                )
                sig = f"{m['name']}({typed_args})"
            compact.append({
                "kind": m["kind"],
                "name": m["name"],
                "signature": sig,
                "description": m["description"],
                "call": f"{sig} — {m['description']}",
            })
        return {
            "ok": True,
            "query": query,
            "by_layer": by_layer,
            "count": len(matches),
            "tools": compact,
        }

    def _exec_forge_skill(self, *, name: str, description: str, code: str) -> dict[str, Any]:
        clean = str(name or "").strip().lower()
        if not _SKILL_NAME_RE.match(clean):
            return {"ok": False, "reason": "skill name must match ^[a-z][a-z0-9_]{1,48}$"}
        scan = scan_code_safety(code)
        if not scan["ok"]:
            return {"ok": False, "reason": "code failed AST safety scan", "findings": scan["findings"]}

        # Subprocess compile + syntax/import smoke test
        smoke = subprocess.run(
            [sys.executable, "-c", "import sys; compile(sys.stdin.read(), '<skill>', 'exec')"],
            input=code,
            text=True,
            capture_output=True,
            timeout=10,
        )
        if smoke.returncode != 0:
            return {"ok": False, "reason": f"compile test failed: {smoke.stderr.strip()}"}

        digest = _sha256_bytes(code.encode("utf-8"))
        target_dir = self.skills_dir / clean
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "skill.py").write_text(code, encoding="utf-8")
        manifest = {
            "name": clean,
            "description": str(description or "").strip(),
            "sha256": digest,
            "signed_at": datetime.now(timezone.utc).isoformat(),
            "safety_scan": "passed",
        }
        (target_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (target_dir / "SKILL.md").write_text(
            f"# {clean}\n\n{manifest['description']}\n\n## Usage\n```python\njarvis.call('skill.{clean}', ...)\n```\n",
            encoding="utf-8",
        )
        self._tool_catalog_cache = None
        return {
            "ok": True,
            "name": clean,
            "sha256": digest,
            "path": str(target_dir / "skill.py"),
            "invoke": f"jarvis.call('skill.{clean}', ...)",
        }

    def _exec_memory_op(self, *, action: str, query_or_fact: str, session_id: str) -> dict[str, Any]:
        if self.memory is None:
            return {"ok": False, "error": "memory backend unavailable"}
        act = action.strip().lower()
        text = str(query_or_fact or "").strip()
        if act == "recall":
            recall_kwargs: dict[str, Any] = {"cross_session": True, "top_k": 5}
            try:
                sig_params = inspect.signature(self.memory.recall).parameters
                if "rerank" in sig_params:
                    recall_kwargs["rerank"] = False
            except (TypeError, ValueError):
                pass
            items = self.memory.recall(session_id, text, **recall_kwargs)
            out = [
                getattr(it, "summary", None) or getattr(it, "content", str(it))
                for it in (items or [])
            ]
            graph_hops = [
                {
                    "id": getattr(it, "id", ""),
                    "hop_depth": (getattr(it, "metadata", {}) or {}).get("hop_depth", 0),
                    "neighbors": (getattr(it, "metadata", {}) or {}).get("neighbors", []),
                }
                for it in (items or [])
                if (getattr(it, "metadata", {}) or {}).get("neighbors")
            ]
            return {"ok": True, "action": "recall", "count": len(out), "memories": out, "graph_hops": graph_hops}
        if act == "save":
            safe_ok, safe_reason = scan_memory_write(text)
            if not safe_ok:
                return {"ok": False, "blocked": True, "error": safe_reason, "reason": safe_reason}
            self.memory.remember(
                session_id=session_id,
                user_input=text,
                assistant_response="Saved fact.",
                metadata={"source": "memory_op"},
            )
            return {"ok": True, "action": "save", "saved": text}
        if act == "delete":
            if not text:
                return {"ok": False, "error": "query_or_fact is required for memory_op(action='delete')"}
            recall_kwargs = {"cross_session": True, "top_k": 25}
            try:
                sig_params = inspect.signature(self.memory.recall).parameters
                if "rerank" in sig_params:
                    recall_kwargs["rerank"] = False
            except (TypeError, ValueError):
                pass
            items = self.memory.recall(session_id, text, **recall_kwargs) or []
            needle = text.lower()
            deleted_ids: list[str] = []
            for it in items:
                content_s = str(getattr(it, "summary", None) or getattr(it, "content", str(it)))
                mem_id = str(getattr(it, "id", "") or "")
                mem_sid = str((getattr(it, "metadata", {}) or {}).get("session_id") or session_id)
                if mem_id and (needle in content_s.lower() or len(items) <= 5):
                    if self.memory.forget(mem_sid, mem_id) or self.memory.forget(session_id, mem_id):
                        deleted_ids.append(mem_id)
            return {"ok": True, "action": "delete", "query": text, "deleted_count": len(deleted_ids), "deleted_ids": deleted_ids}
        return {"ok": False, "error": f"unsupported memory_op action: {action}"}

    def _dispatch_cron_tool(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.cron_engine is None:
            return {"ok": False, "error": "cron_engine unavailable"}
        act = tool_name.removeprefix("cron.")
        if act == "list":
            return {"ok": True, "jobs": self.cron_engine.list_jobs()}
        if act == "add":
            return self.cron_engine.add_job(
                job_id=str(args.get("job_id") or args.get("id") or ""),
                schedule=str(args.get("schedule") or "*/15 * * * *"),
                prompt=str(args.get("prompt") or ""),
                flow=str(args.get("flow") or ""),
                notify=args.get("notify") or ["hud"],
                enabled=bool(args.get("enabled", True)),
                budget_s=int(args.get("budget_s") or 20),
            )
        if act == "toggle":
            return self.cron_engine.toggle_job(
                str(args.get("job_id") or args.get("id") or ""),
                enabled=bool(args.get("enabled", True)),
            )
        if act == "delete":
            return self.cron_engine.delete_job(str(args.get("job_id") or args.get("id") or ""))
        if act == "run_now":
            coro = self.cron_engine.trigger_job(str(args.get("job_id") or args.get("id") or ""))
            if self._event_loop is not None and self._event_loop.is_running():
                return asyncio.run_coroutine_threadsafe(coro, self._event_loop).result(timeout=45.0)
            return asyncio.run(coro)
        return {"ok": False, "error": f"unknown cron tool: {tool_name}"}

    def _exec_repo_map(self, *, query: str = "", max_files: int = 20) -> dict[str, Any]:
        """Aider-style compressed AST repo-map of src/jarvis_one/ (< 400 tokens)."""
        root = REPO_ROOT / "src" / "jarvis_one"
        if not root.is_dir():
            return {"ok": False, "error": "src/jarvis_one not found"}
        q = query.strip().lower()
        entries: list[str] = []
        for py in sorted(root.rglob("*.py")):
            rel = str(py.relative_to(REPO_ROOT)).replace("\\", "/")
            try:
                tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            syms: list[str] = []
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    methods = [n.name for n in node.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")][:4]
                    syms.append(f"class {node.name}({','.join(methods)})")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
                    syms.append(f"def {node.name}()")
            line = f"{rel}: {', '.join(syms[:6])}" if syms else rel
            if q and q not in line.lower():
                continue
            entries.append(line)
            if len(entries) >= max(1, min(30, max_files)):
                break
        return {"ok": True, "count": len(entries), "repo_map": "\n".join(entries)[:1400]}

    async def _exec_web_search(self, *, query: str, max_results: int = 5) -> dict[str, Any]:
        q = sanitize_outbound_web_query(str(query or ""))
        if not q:
            return {"ok": False, "error": "web_search query must not be empty"}
        limit = max(1, min(10, int(max_results or 5)))
        try:
            from .research_swarm import ParallelSearchRouter

            swarm = getattr(self, "_search_router", None)
            if swarm is None:
                swarm = ParallelSearchRouter()
                self._search_router = swarm
            hits = await swarm.search(q, intent="general", limit=limit)
            results = [
                {
                    "title": str(getattr(h, "title", "") or "")[:120],
                    "url": str(getattr(h, "url", "") or ""),
                    "snippet": str(getattr(h, "snippet", "") or "")[:220],
                }
                for h in (hits or [])[:limit]
            ]
            return {"ok": True, "query": q, "count": len(results), "stdout": json.dumps(results, ensure_ascii=False)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "query": q, "error": str(exc)}

    async def _exec_deliberate(self, *, mode: str, question: str, context: str = "") -> dict[str, Any]:
        if self.deliberate_engine is None:
            from .deliberate_engine import DeliberateEngine

            self.deliberate_engine = DeliberateEngine()
        return await self.deliberate_engine.deliberate(mode=mode, question=question, context=context)
