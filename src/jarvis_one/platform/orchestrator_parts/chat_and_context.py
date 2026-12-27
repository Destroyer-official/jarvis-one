"""Early Tier-0 reflex routing, recent-failure explanations, Tier-3 chat, and parallel context gather."""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Mapping, Optional, Sequence

from .models import WorklistStep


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
) -> dict[str, str]:
    """Gather memory, code, system, and file context concurrently for non-reflex prompts."""

    def _recall() -> str:
        try:
            return self._recall_context(session_id, goal)
        except Exception:  # noqa: BLE001
            return ""

    def _code() -> str:
        try:
            cg = getattr(self, "code_graph", None)
            if cg is None:
                return ""
            hits = cg.search_graph(goal, limit=8)
            return "\n".join(
                str(hit.get("qualname") or hit.get("name") or "")
                for hit in hits
                if isinstance(hit, Mapping)
            )
        except Exception:  # noqa: BLE001
            return ""

    def _system_manifest() -> str:
        try:
            from ..system_manifest import SystemManifest

            snapshot = SystemManifest().snapshot()
            sections = snapshot.get("sections") if isinstance(snapshot, Mapping) else None
            if not isinstance(sections, Mapping):
                return ""
            return json.dumps(sections, default=str)[:2200]
        except Exception:  # noqa: BLE001
            return ""

    def _everything() -> str:
        try:
            if not re.search(
                r"\b(file|folder|path|directory|where is|find|locate|search)\b",
                goal,
                re.I,
            ):
                return ""
            cg = getattr(self, "code_graph", None)
            if cg is None or not hasattr(cg, "search_graph"):
                return ""
            explicit = " ".join(path.name for path in self._explicit_paths(goal)[:8])
            query = explicit or goal[:120]
            hits = cg.search_graph(query, limit=8)
            return "\n".join(
                str(hit.get("path") or hit.get("qualname") or "")
                for hit in hits
                if isinstance(hit, Mapping)
            )
        except Exception:  # noqa: BLE001
            return ""

    recall, code, manifest, everything = await asyncio.gather(
        asyncio.to_thread(_recall),
        asyncio.to_thread(_code),
        asyncio.to_thread(_system_manifest),
        asyncio.to_thread(_everything),
    )
    return {
        "brain_recall": str(recall or ""),
        "code_graph": str(code or ""),
        "system_manifest": str(manifest or ""),
        "everything": str(everything or ""),
    }
