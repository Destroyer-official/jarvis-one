"""Compact 10-tool Unified Brain & Action facade (MCP-compatible).

Follows the Hermes Agent principle: the harness owns memory, skills, code graph,
and persistent workers; the LLM is just a swappable brain.

Memory & Knowledge (5 tools):
  1. `memory_recall`  — recall facts, episodes & latest `<working_brief>`
  2. `memory_write`   — store a temporal semantic fact or note
  3. `memory_forget`  — delete a semantic fact or memory entry
  4. `pc_search`      — NTFS/Everything (when present) or walk + AST code graph
  5. `pc_read_chunk`  — exact line range or AST function/class body

Universal Action (5 tools):
  6. `exec_shell`     — persistent warm PowerShell/sh worker (delete-only guard)
  7. `exec_python`    — persistent warm Python worker (AST delete-only guard)
  8. `ui_control`     — delegates to `automation_desktop` plugin tool runner
  9. `browser_control`— delegates to Playwright MCP tools
  10. `vision_control`— delegates to `vision_vlm` / screenshot tools
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Optional

from .ambient_context import AmbientContextBus
from .code_graph import CodeGraph, pc_search as _pc_search
from .sleep_compute import SleepTimeCompute
from .warm_workers import get_warm_python_worker, get_warm_shell_worker


class BrainFacade:
    """In-process 10-tool facade reusable by Orchestrator, Gateway, and FastMCP."""

    def __init__(
        self,
        *,
        memory: Any = None,
        code_graph: Optional[CodeGraph] = None,
        sleep_compute: Optional[SleepTimeCompute] = None,
        ambient: Optional[AmbientContextBus] = None,
        tool_runner: Optional[Callable[..., Awaitable[Any]]] = None,
    ) -> None:
        self.memory = memory
        self.code_graph = code_graph or CodeGraph()
        self.sleep_compute = sleep_compute or SleepTimeCompute()
        self.ambient = ambient or AmbientContextBus()
        self._tool_runner = tool_runner

    def tool_names(self) -> list[str]:
        return [
            "memory_recall",
            "memory_write",
            "memory_forget",
            "pc_search",
            "pc_read_chunk",
            "exec_shell",
            "exec_python",
            "ui_control",
            "browser_control",
            "vision_control",
        ]

    # ── 1..5: Memory & Knowledge ─────────────────────────────────────────────

    def memory_recall(self, query: str, *, session_id: str = "default", top_k: int = 6) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        if self.memory is not None and hasattr(self.memory, "recall"):
            res = self.memory.recall(session_id, query, top_k=top_k, cross_session=True)
            items = [
                {
                    "summary": getattr(m, "summary", str(m)),
                    "tier": getattr(m, "tier", "memory"),
                    "score": getattr(m, "score", 0.0),
                }
                for m in (res or [])
            ]
        brief = self.sleep_compute.get_latest()
        return {"ok": True, "query": query, "working_brief": brief.get("brief", ""), "memories": items}

    def memory_write(self, category: str, key: str, value: str) -> dict[str, Any]:
        sem = getattr(self.memory, "semantic", None) if self.memory is not None else None
        if sem is None or not hasattr(sem, "add_fact"):
            return {"ok": False, "reason": "semantic memory store unavailable"}
        res = sem.add_fact(category=category or "general", key=key, value=value)
        return {"ok": True, "stored": res}

    def memory_forget(self, category: str, key: str) -> dict[str, Any]:
        sem = getattr(self.memory, "semantic", None) if self.memory is not None else None
        if sem is None or not hasattr(sem, "delete_fact"):
            return {"ok": False, "reason": "semantic memory store unavailable"}
        removed = bool(sem.delete_fact(category, key))
        return {"ok": removed, "category": category, "key": key}

    def pc_search(self, query: str, *, folder: str = ".", limit: int = 20) -> dict[str, Any]:
        return _pc_search(query, folder=folder, limit=limit, code_graph=self.code_graph, full_pc_access=True)

    def pc_read_chunk(
        self,
        path: str = "",
        *,
        symbol: Optional[str] = None,
        start_line: Optional[int] = None,
        end_line: Optional[int] = None,
    ) -> dict[str, Any]:
        return self.code_graph.get_code_snippet(
            path,
            symbol=symbol,
            start_line=start_line,
            end_line=end_line,
        )

    # ── 6..10: Universal Action ──────────────────────────────────────────────

    def exec_shell(
        self,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        approved_delete: bool = False,
    ) -> dict[str, Any]:
        return get_warm_shell_worker().execute(
            command, cwd=cwd, timeout=timeout, approved_delete=approved_delete
        )

    def exec_python(
        self,
        code: str,
        *,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        approved_delete: bool = False,
    ) -> dict[str, Any]:
        return get_warm_python_worker().execute(
            code, cwd=cwd, timeout=timeout, approved_delete=approved_delete
        )

    async def ui_control(self, tool: str = "automation.act", **kwargs: Any) -> dict[str, Any]:
        if self._tool_runner is None:
            return {"ok": False, "available": False, "reason": "tool_runner not attached"}
        return await self._tool_runner(tool, **kwargs)

    async def browser_control(self, tool: str = "mcp.playwright.navigate", **kwargs: Any) -> dict[str, Any]:
        if self._tool_runner is None:
            return {"ok": False, "available": False, "reason": "tool_runner not attached"}
        return await self._tool_runner(tool, **kwargs)

    async def vision_control(self, tool: str = "vlm.describe", **kwargs: Any) -> dict[str, Any]:
        if self._tool_runner is None:
            return {"ok": False, "available": False, "reason": "tool_runner not attached"}
        return await self._tool_runner(tool, **kwargs)
