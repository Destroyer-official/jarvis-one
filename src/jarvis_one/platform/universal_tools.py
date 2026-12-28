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

import asyncio
import hashlib
import inspect
import json
import logging
import re
import secrets
import socketserver
import subprocess
import sys
import threading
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

UNIVERSAL_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "codemode",
            "description": "Run Python with jarvis.call(tool_name, **kwargs) bridge for multi-step tasks, metrics, WAN speed, GPU, memory, or plugins in 1 turn.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Python code"}
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Run a single quick Windows pwsh 7.7.1 command.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command"}
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_op",
            "description": "Read, write, or search/replace edit a file with SHA-256 UndoJournal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write", "edit"]},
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
            "description": "Search available plugin, browser, desktop, MCP, and skill tools by keyword.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keyword filter (empty = list all)"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forge_skill",
            "description": "AST-scan, sign, test, and save a reusable Python skill.",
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
            "description": "Recall or save cross-session user facts in local memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["recall", "save"]},
                    "query_or_fact": {"type": "string"},
                },
                "required": ["action", "query_or_fact"],
            },
        },
    },
]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _BridgeTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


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
        skills_dir: Optional[Path] = None,
        event_loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        self.hooks = hooks or build_default_hook_engine()
        self.shell_worker = shell_worker or WarmShellWorker()
        self.python_worker = python_worker or WarmPythonWorker()
        self.undo_journal = undo_journal or UndoJournal()
        self.plugin_registry = plugin_registry
        self.memory = memory
        self.skills_dir = Path(skills_dir) if skills_dir else (REPO_ROOT / "skills" / "learned")
        self._event_loop = event_loop
        self._bridge_server: Optional[_BridgeTCPServer] = None
        self._bridge_port: int = 0
        self._bridge_token: str = secrets.token_hex(16)
        self._bridge_lock = threading.Lock()
        self._tool_catalog_cache: Optional[list[dict[str, str]]] = None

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
        decision, ctx = self.hooks.run_pre_tool_call(ctx)
        if not decision.allow:
            return {"ok": False, "blocked": True, "reason": decision.reason, "code": decision.code}

        try:
            if tool_name.startswith("memory."):
                action = "recall" if tool_name.endswith("recall") else "save"
                q = str(ctx.arguments.get("query") or ctx.arguments.get("fact") or ctx.arguments.get("query_or_fact") or "")
                res = self._exec_memory_op(action=action, query_or_fact=q, session_id=session_id)
            elif self._run_learned_skill_if_exists(tool_name, ctx.arguments) is not None:
                res = self._run_learned_skill_if_exists(tool_name, ctx.arguments)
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
            if tool_name == "shell":
                res = await asyncio.to_thread(
                    self.shell_worker.execute,
                    str(args.get("command") or ""),
                    cwd=str(REPO_ROOT),
                )
            elif tool_name == "codemode":
                res = await asyncio.to_thread(
                    self._exec_codemode,
                    str(args.get("code") or ""),
                    session_id=session_id,
                    run_id=run_id,
                )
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
                res = await self._exec_discover_tools(str(args.get("query") or ""))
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

    def _exec_codemode(self, code: str, *, session_id: str, run_id: str) -> dict[str, Any]:
        port = self._ensure_bridge_server()
        preamble = (
            "import json as _j_json, socket as _j_sock\n"
            "class _JarvisBridge:\n"
            f"    def __init__(self): self._port={port}; self._tok={self._bridge_token!r}; self._sid={session_id!r}; self._rid={run_id!r}\n"
            "    def call(self, tool_name, **kwargs):\n"
            "        with _j_sock.create_connection(('127.0.0.1', self._port), timeout=45.0) as s:\n"
            "            payload = {'token': self._tok, 'tool_name': tool_name, 'kwargs': kwargs, 'session_id': self._sid, 'run_id': self._rid}\n"
            "            s.sendall((_j_json.dumps(payload, default=str) + '\\n').encode('utf-8'))\n"
            "            buf = b''\n"
            "            while not buf.endswith(b'\\n'):\n"
            "                chunk = s.recv(65536)\n"
            "                if not chunk: break\n"
            "                buf += chunk\n"
            "            resp = _j_json.loads(buf.decode('utf-8')) if buf else {'ok': False, 'error': 'empty bridge reply'}\n"
            "            if not resp.get('ok'): raise RuntimeError(resp.get('reason') or resp.get('error') or 'bridge call failed')\n"
            "            return resp.get('result')\n"
            "jarvis = _JarvisBridge()\n"
        )
        return self.python_worker.execute(preamble + "\n" + code, cwd=str(REPO_ROOT))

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
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = (REPO_ROOT / p).resolve()
        else:
            p = p.resolve()

        if act == "read":
            if not p.is_file():
                return {"ok": False, "error": f"file not found: {p}"}
            raw = p.read_bytes()
            return {
                "ok": True,
                "path": str(p),
                "sha256": _sha256_bytes(raw),
                "content": raw.decode("utf-8", errors="replace"),
            }

        if act == "write":
            sha_before = _sha256_bytes(p.read_bytes()) if p.is_file() else None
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

        return {"ok": False, "error": f"unsupported file_op action: {action}"}

    async def _build_tool_catalog(self, *, force: bool = False) -> list[dict[str, str]]:
        if self._tool_catalog_cache is not None and not force:
            return self._tool_catalog_cache

        catalog: list[dict[str, str]] = []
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
                    "name": name,
                    "signature": f"{name}({', '.join(sig_parts[:5])})",
                    "description": desc[:100],
                })

        if self.skills_dir.is_dir():
            for d in sorted(self.skills_dir.iterdir()):
                if not d.is_dir():
                    continue
                manifest_p = d / "manifest.json"
                if not manifest_p.is_file():
                    continue
                try:
                    meta = json.loads(manifest_p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                sname = str(meta.get("name") or d.name)
                sdesc = str(meta.get("description") or "")
                catalog.append({
                    "name": f"skill.{sname}",
                    "signature": f"skill.{sname}(**kwargs)",
                    "description": sdesc[:100],
                })

        self._tool_catalog_cache = catalog
        return catalog

    async def _exec_discover_tools(self, query: str = "") -> dict[str, Any]:
        catalog = await self._build_tool_catalog(force=False)
        q = query.strip().lower()
        if not q:
            matches = catalog
        else:
            matches = [
                item for item in catalog
                if q in f"{item['name']} {item['description']}".lower()
            ]
        return {
            "ok": True,
            "query": query,
            "count": len(matches),
            "tools": matches[:25],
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
        self._tool_catalog_cache = None
        return {"ok": True, "name": clean, "sha256": digest, "path": str(target_dir / "skill.py")}

    def _exec_memory_op(self, *, action: str, query_or_fact: str, session_id: str) -> dict[str, Any]:
        if self.memory is None:
            return {"ok": False, "error": "memory backend unavailable"}
        act = action.strip().lower()
        text = str(query_or_fact or "").strip()
        if act == "recall":
            recall_kwargs: dict[str, Any] = {"cross_session": True, "top_k": 5}
            try:
                if "rerank" in inspect.signature(self.memory.recall).parameters:
                    recall_kwargs["rerank"] = False
            except (TypeError, ValueError):
                pass
            items = self.memory.recall(session_id, text, **recall_kwargs)
            out = [
                getattr(it, "summary", None) or getattr(it, "content", str(it))
                for it in (items or [])
            ]
            return {"ok": True, "action": "recall", "count": len(out), "memories": out}
        if act == "save":
            self.memory.remember(
                session_id=session_id,
                user_input=text,
                assistant_response="Saved fact.",
                metadata={"source": "memory_op"},
            )
            return {"ok": True, "action": "save", "saved": text}
        return {"ok": False, "error": f"unsupported memory_op action: {action}"}
