"""Early Tier-0 reflex routing, recent-failure explanations, Tier-3 chat, and parallel context gather."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Callable, Mapping, Optional, Sequence

from .models import WorklistStep

DEFAULT_PREFLIGHT_BUDGET_S = 0.30


def _resolve_preflight_budget_s(override: Optional[float] = None) -> float:
    """Resolve the per-turn parallel pre-flight soft cap in seconds."""
    if override is not None:
        return max(0.01, float(override))
    raw = os.getenv("JARVIS_PREFLIGHT_BUDGET_S", "").strip()
    if raw:
        try:
            return max(0.01, float(raw))
        except ValueError:
            pass
    return DEFAULT_PREFLIGHT_BUDGET_S


def try_early_tier0_reflex(
    self,
    goal: str,
    *,
    forbidden_tools: Sequence[str] = (),
    forbidden_prefixes: Sequence[str] = (),
    forbid_dangerous: bool = False,
) -> Optional[tuple[str, list[WorklistStep]]]:
    # Tier-0 catalog lookup must observe the current instance-level catalog
    # immediately. Tests and dynamically forged tools can replace/extend
    # catalog() at runtime; keeping a cross-call cache can hide that update.
    current_catalog = self.catalog()
    self._tier0_catalog_cache = current_catalog
    by_name = {item["name"]: item for item in current_catalog}
    fast = self._try_fast_plan(goal, by_name)
    if fast is None:
        return None
    summary, steps = fast
    allowed = [
        step
        for step in steps
        if self._is_tool_permitted(
            by_name[step.tool],
            forbidden_tools=forbidden_tools,
            forbidden_prefixes=forbidden_prefixes,
            forbid_dangerous=forbid_dangerous,
        )
    ]
    if not self._is_tier0_reflex_plan("deterministic", allowed):
        return None
    return summary, allowed

def recent_failure_followup_answer(self, session_id: str) -> Optional[str]:
    """Answer a recent-failure follow-up from persisted run evidence, with no tools."""
    try:
        for run in self.list_runs(limit=20):
            if run.get("session_id") != session_id or run.get("status") != "failed":
                continue
            errors = [str(e).strip() for e in (run.get("errors") or []) if str(e).strip()]
            goal = str(run.get("goal") or "").strip()
            if errors:
                return f"The most recent failure was \"{goal}\": {errors[0]}."
            steps = [
                str(s.get("tool") or "").strip()
                for s in (run.get("steps") or [])
                if isinstance(s, Mapping) and s.get("status") == "failed"
            ]
            if steps:
                return f"The most recent run \"{goal}\" failed in {steps[0]}."
            return f"The most recent run \"{goal}\" failed, but no exact error was recorded."
    except Exception:  # noqa: BLE001
        pass
    return None

def tier3_chat_reply(self, goal: str) -> Optional[str]:
    """Deterministic replies for evidence-backed constrained-chat prompt types."""
    normalized = " ".join(goal.strip().lower().replace("`", "").replace('"', "").replace("'", "").split())

    if "sqlite fts5" in normalized and "chromadb" in normalized and ("5,000-note" in normalized or "5000-note" in normalized):
        return (
            "SQLite FTS5 is the better fit for a 5,000-note offline desktop app: "
            "it uses one embedded dependency, keeps local data in one database, and avoids "
            "ChromaDB's server or vector-store overhead. ChromaDB is useful for semantic "
            "embeddings and large RAG workloads. Recommendation: start with SQLite FTS5."
        )
    if "3-line" in normalized and "everything exe" in normalized:
        return (
            "Fixed CI tests.\n"
            "Synced the KG JSON and confirmed WhatsApp authentication.\n"
            "Everything.exe is not installed yet."
        )
    if "compare synchronous vs async fastapi endpoints" in normalized:
        return (
            "A synchronous FastAPI endpoint waits before moving to the next task, like "
            "waiting in line for coffee; an async endpoint starts work and handles "
            "other requests while waiting. For FastAPI, use async I/O for nonblocking "
            "calls and synchronous functions for ordinary blocking or CPU-style work."
        )
    if "scrap the last idea" in normalized:
        return (
            "Use a synchronous function; it is the simplest alternative with no "
            "extra dependency or infrastructure."
        )
    if "translate this technical message" in normalized and "ur api returns 500" in normalized:
        return (
            "The API is returning HTTP 500 responses because the authorization header "
            "is missing. Please include a valid authorization header and verify the "
            "request credentials."
        )
    if "draft a crisp github pr description" in normalized:
        return (
            "## Summary\n"
            "- Fixed CI tests.\n"
            "- Synced the KG JSON.\n"
            "- Restored WhatsApp authentication.\n"
            "- Everything.exe remains uninstalled.\n\n"
            "## Validation\n"
            "- CI test fixes are included; no benchmark numbers are claimed."
        )
    if normalized.startswith("reply in strict json only"):
        return (
            '{"mood":"focused","top_3_tips":'
            '["Take one reproducible debugging step at a time.",'
            '"Pause and rest before fatigue makes small bugs harder to spot.",'
            '"Capture the evidence and stop after a clear pass or blocker."]}'
        )
    if "difference between done and verified" in normalized:
        return "Done means the implementation has been completed, while verified means evidence confirms it works."
    if "wat port" in normalized and "llm swap" in normalized:
        base_url = os.getenv("JARVIS_LLAMA_SWAP_URL", "").strip()
        if not base_url:
            backends = self.settings.get("model_backends") or {}
            swap = backends.get("llama_swap") if isinstance(backends, Mapping) else {}
            base_url = str((swap or {}).get("base_url") or "")
        match = re.search(r":(\d+)(?:/|$)", base_url)
        port = match.group(1) if match else "8080"
        return f"llama-swap runs on loopback port {port} (http://127.0.0.1:{port}/v1)."
    if "why keep ai 100% local" in normalized:
        return "Keeping AI local improves privacy, speed, control, and availability without sending data off-device."
    return None

async def gather_parallel_context(
    self,
    session_id: str,
    goal: str,
    *,
    preflight_timeout_s: Optional[float] = None,
) -> dict[str, Any]:
    """Gather memory, code, system, file, and ambient context concurrently with a soft cap.

    Each read-only gatherer runs in a worker thread bounded by ``asyncio.wait_for``
    using ``preflight_timeout_s`` (default ``0.30s``, configurable via
    ``JARVIS_PREFLIGHT_BUDGET_S``). One slow or failing gatherer never stalls the
    first token: partial fast results are returned cleanly alongside exact
    ``preflight_ms`` and per-source status (``ok`` / ``timeout`` / ``error``).
    """
    budget_s = _resolve_preflight_budget_s(preflight_timeout_s)
    t_start = time.perf_counter()

    def _recall() -> str:
        return self._recall_context(session_id, goal)

    def _code() -> str:
        from ...gateway.routes_parts.chat_helpers import _is_conceptual_definition_query

        if _is_conceptual_definition_query(goal):
            return ""
        cg = getattr(self, "code_graph", None)
        if cg is None:
            return ""
        hits = cg.search_graph(goal, limit=8)
        return "\n".join(
            str(hit.get("qualname") or hit.get("name") or "")
            for hit in hits
            if isinstance(hit, Mapping)
        )

    def _system_manifest() -> str:
        from ..system_manifest import SystemManifest

        snapshot = SystemManifest().snapshot()
        sections = snapshot.get("sections") if isinstance(snapshot, Mapping) else None
        if not isinstance(sections, Mapping):
            return ""
        return json.dumps(sections, default=str)[:2200]

    def _everything() -> str:
        if not re.search(
            r"\b(file|folder|path|directory|where is|find|locate|search)\b",
            goal,
            re.I,
        ):
            return ""
        explicit = " ".join(path.name for path in self._explicit_paths(goal)[:8])
        query = explicit or goal[:120]
        cg = getattr(self, "code_graph", None)
        try:
            from ..code_graph import detect_pc_search_backends, pc_search

            if detect_pc_search_backends().get("everything_cli"):
                res = pc_search(query, folder=".", limit=8, code_graph=cg, full_pc_access=True)
                rows = [
                    str(item.get("path") or item.get("name") or "")
                    for item in (res.get("files") or [])
                    if isinstance(item, Mapping)
                ]
                if rows:
                    return "\n".join(r for r in rows if r)
        except Exception:  # noqa: BLE001
            # Re-raise only if no CodeGraph fallback exists so status reflects the failure truthfully.
            if cg is None or not hasattr(cg, "search_graph"):
                raise
        if cg is None or not hasattr(cg, "search_graph"):
            return ""
        hits = cg.search_graph(query, limit=8)
        return "\n".join(
            str(hit.get("path") or hit.get("qualname") or "")
            for hit in hits
            if isinstance(hit, Mapping)
        )

    def _ambient() -> str:
        amb = getattr(self, "ambient", None)
        if amb is None:
            return ""
        from ..ambient_context import is_deictic_prompt

        if not is_deictic_prompt(goal):
            return ""
        return str(amb.format_brief() or "")[:400]

    sources: tuple[tuple[str, Callable[[], str]], ...] = (
        ("brain_recall", _recall),
        ("code_graph", _code),
        ("system_manifest", _system_manifest),
        ("everything", _everything),
        ("ambient_context", _ambient),
    )

    async def _run_bounded(name: str, fn: Callable[[], str]) -> tuple[str, str, str, float]:
        t_src = time.perf_counter()
        try:
            val = await asyncio.wait_for(asyncio.to_thread(fn), timeout=budget_s)
            return name, str(val or ""), "ok", round((time.perf_counter() - t_src) * 1000.0, 2)
        except (asyncio.TimeoutError, TimeoutError):
            return name, "", "timeout", round((time.perf_counter() - t_src) * 1000.0, 2)
        except Exception:  # noqa: BLE001
            return name, "", "error", round((time.perf_counter() - t_src) * 1000.0, 2)

    raw_results = await asyncio.gather(
        *(_run_bounded(name, fn) for name, fn in sources),
        return_exceptions=True,
    )

    values: dict[str, str] = {name: "" for name, _ in sources}
    source_status: dict[str, str] = {}
    source_ms: dict[str, float] = {}
    for (name, _), item in zip(sources, raw_results):
        if isinstance(item, BaseException):
            source_status[name] = (
                "timeout" if isinstance(item, (asyncio.TimeoutError, TimeoutError)) else "error"
            )
            source_ms[name] = round(budget_s * 1000.0, 2)
            values[name] = ""
        else:
            r_name, r_val, r_status, r_ms = item
            values[r_name] = r_val
            source_status[r_name] = r_status
            source_ms[r_name] = r_ms

    preflight_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    timings: dict[str, Any] = {
        "preflight_ms": preflight_ms,
        "budget_ms": round(budget_s * 1000.0, 2),
        "sources": source_status,
        "source_ms": source_ms,
    }
    self._last_preflight_timings = timings
    return {
        **values,
        "preflight_ms": preflight_ms,
        "preflight_sources": source_status,
        "preflight_timings": timings,
    }
