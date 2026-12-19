"""
Autonomous work-list orchestrator for JARVIS ONE.

Turns any natural-language user prompt into either:
  * a direct conversational answer (`intent="chat"`), or
  * an ordered work list of concrete steps (`intent="action"`) executed one by
    one across discovered plugin tools, external MCP servers (`configs/mcp_servers.yaml`),
    and self-creation (`plugin_forge`) when enabled.

Designed for small local LLMs (1.5B–4B GGUF / Ollama):
  * Pre-filters the 130+ tool catalog down to the top-K relevant tools so small
    models see a compact, focused menu instead of drowning in schemas.
  * Uses JSON-Schema constrained output (`json_schema`) for reliable planning
    and argument repair.
  * Respects every safety/approval boundary: `safe` tools run automatically,
    while `caution` and `dangerous` tools pause cleanly for explicit approval
    (or follow caller-supplied policy) and never bypass plugin guards.
"""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import logging
import re
import sqlite3
import sys
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

import yaml

from .events import EventBus
from .model_router import ModelRouterError
from .paths import CONFIG_DIR, DATA_DIR, REPO_ROOT
from .system_ops import is_delete_command, snapshot_for_undo, undo_run_edits

logger = logging.getLogger("jarvis_one.platform.orchestrator")

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_MAX_RUNS = 100
_DEFAULT_MAX_STEPS = 40
_MAX_ALLOWED_STEPS = 250
_DEFAULT_TOOL_MENU_LIMIT = 8

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["intent", "goal_summary", "steps"],
    "properties": {
        "intent": {"type": "string", "enum": ["action", "chat"]},
        "goal_summary": {"type": "string"},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["title", "tool", "arguments"],
                "properties": {
                    "title": {"type": "string"},
                    "tool": {"type": "string"},
                    "arguments": {"type": "object"},
                },
            },
        },
    },
}

ACTION_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["intent", "goal_summary", "steps"],
    "properties": {
        "intent": {"type": "string", "enum": ["action"]},
        "goal_summary": {"type": "string"},
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "items": PLAN_SCHEMA["properties"]["steps"]["items"],
        },
    },
}

_ACTION_HINT_RE = re.compile(
    r"\b(check|show|list|get|find|search|open|launch|start|run|execute|kill|close|"
    r"create|make|build|copy|move|delete|trash|zip|archive|schedule|remind|monitor|watch|"
    r"send|read|upload|download|whatsapp|forward|deliver|collaborate|verify|analyze|reason|"
    r"screenshot|capture|click|type|press|volume|mute|brightness|wallpaper|clipboard|speak|say|transcribe|"
    r"install|enable|disable|inspect|notify|notification|reminder|alarm|timer|google|internet|online|"
    r"browse|visit|fetch|write|edit|rename|clean|set|change|adjust|increase|decrease|turn|switch|"
    r"os|cpu|ram|memory|disk|disks|process|processes|pc|computer|laptop|status|info|stats|usage|space|free|"
    r"running|installed|ip|uptime|app|apps|application|applications|file|files|folder|folders|desktop|downloads|documents|"
    r"txt|pdf|doc|email|powershell|cmd|"
    r"window|windows|service|services|plugin|plugins|skill|skills|mcp|tool|tools|logs|"
    r"describe|ocr|ui|icon|icons|see|"
    r"network|wifi|gpu|battery|displays|bluetooth|printers|hardware|specs)\b",
    re.IGNORECASE,
)

_PERSONAL_MEMORY_RE = re.compile(
    r"(?:^\s*(?:remember\b|note\s+that\b|do\s+you\s+remember\b)|"
    r"\b(?:what\s+(?:is|was)\s+my|what'?s\s+my|who\s+am\s+i|ask(?:ing)?\s+(?:about\s+)?my\s+name|my\s+name\s+is|tell\s+me\s+my\s+name)\b|"
    r"^\s*my\s+(?:name|favorite|favourite|secret|birthday|age|city|job|hobby|pet|code|pin|food|drink|color|colour)\b)",
    re.IGNORECASE,
)

_CASUAL_SHORT_RE = re.compile(
    r"^\s*(?:"
    r"(?:hi+|hey+|hello+|yo|sup|good\s+(?:morning|afternoon|evening|night))"
    r"(?:[\s,!.]+(?:jarvis|there|bro|man|mate|bot|buddy|how\s+are\s+you(?:\s+doing)?|what'?s\s+up))*|"
    r"how\s+are\s+you(?:\s+doing)?(?:\s+jarvis)?|"
    r"ok(?:ay)?|k|thanks?(?:\s+jarvis)?|thank\s+you(?:\s+jarvis)?|ty|"
    r"what\??|why\??|huh\??|nice|cool|yes|no|sure"
    r")\s*[!?.]*\s*$",
    re.IGNORECASE,
)

_PURE_CHAT_START_RE = re.compile(
    r"^\s*(?:what\s+(?:is|are|was|were)\b|who\s+(?:is|are|was)\b|"
    r"why\s+(?:is|are|do|does|did|would)\b|how\s+(?:do|does|did|can|to)\b|"
    r"explain\b|define\b|tell\s+me\b|chat\b|describe\b|compare\b|give\s+me\s+(?:an?\s+)?idea\b)",
    re.IGNORECASE,
)

_URL_OR_FILE_EXT_RE = re.compile(
    r"(?:https?://|\b[\w.-]+\.(?:txt|py|js|ts|json|md|csv|pdf|doc|docx|png|jpg|jpeg|log|yaml|yml|exe|zip)\b)",
    re.IGNORECASE,
)

REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["retry", "tool", "arguments"],
    "properties": {
        "retry": {"type": "boolean"},
        "tool": {"type": "string"},
        "arguments": {"type": "object"},
    },
}

FOLLOWUP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["done", "next_steps"],
    "properties": {
        "done": {"type": "boolean"},
        "milestone": {"type": "string"},
        "next_steps": {
            "type": "array",
            "maxItems": 6,
            "items": PLAN_SCHEMA["properties"]["steps"]["items"],
        },
    },
}

_ADAPTIVE_GOAL_RE = re.compile(
    r"\b(then|after\s+that|based\s+on|using\s+that|describe|extract|ocr|read\s+(?:it|text|file)|"
    r"send|whatsapp|forward|deliver|from\s+desktop|from\s+downloads|from\s+documents|"
    r"step|steps|workflow|create\s+tool|forge|verify|"
    r"and\s+run|and\s+summarize|and\s+notify|and\s+open|and\s+click|and\s+send)\b",
    re.IGNORECASE,
)

_FOLLOWUP_ACTION_RE = re.compile(
    r"\b(then|after\s+that|based\s+on|using\s+that|send|whatsapp|forward|deliver|write|create|save|"
    r"move|copy|delete|trash|remove|zip|archive|extract|read|open|ocr|describe|verify|run|execute)\b",
    re.IGNORECASE,
)

_READONLY_INSPECT_TOOLS = frozenset(
    {
        "system.files",
        "system.files_search",
        "system.info",
        "system.processes",
        "system.disks",
        "system.network",
        "system.uptime",
        "system.services",
    }
)


def _is_valid_image_b64(value: Any) -> bool:
    """Return True only when `value` looks like genuine base64-encoded image bytes."""
    if not isinstance(value, str):
        return False
    raw = re.sub(r"\s+", "", value.strip())
    if raw.startswith("data:") and ";base64," in raw:
        raw = raw.split(";base64,", 1)[1]
    if len(raw) < 32:
        return False
    try:
        decoded = base64.b64decode(raw, validate=True)
    except Exception:  # noqa: BLE001
        return False
    if decoded.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"RIFF", b"BM")):
        return len(decoded) >= 24
    return len(raw) >= 512 and len(decoded) >= 384

_IMAGE_TOOL_NAMES = frozenset(
    {
        "vlm.describe",
        "vlm.ocr",
        "vision.detect",
        "vision.describe",
        "omniparser.ground",
        "rfdetr.detect",
        "document_paddleocr.parse",
    }
)

_AGENT_SPECIALIST_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "name": "agent.think",
        "description": "Consult the reasoning specialist agent (MiniCPM5-Thinker) for analysis, debugging, or complex planning.",
        "safety": "safe",
        "category": "agent",
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Question or problem to analyze"},
                "context": {"type": "string", "description": "Optional context or prior findings"},
            },
            "required": ["prompt"],
        },
        "source": "orchestrator",
        "plugin": "orchestrator",
    },
    {
        "name": "agent.code",
        "description": "Generate code snippet text in memory ONLY (cannot run commands or write files to disk; use system.shell to write/execute scripts).",
        "safety": "safe",
        "category": "agent",
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Coding task or snippet requirement"},
                "language": {"type": "string", "description": "Target language (default python)"},
                "context": {"type": "string", "description": "Optional codebase or error context"},
            },
            "required": ["task"],
        },
        "source": "orchestrator",
        "plugin": "orchestrator",
    },
    {
        "name": "agent.verify",
        "description": "Have the critic/verifier agent check collected step outputs against the user goal.",
        "safety": "safe",
        "category": "agent",
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string"},
                "evidence": {"type": "string"},
            },
            "required": ["goal"],
        },
        "source": "orchestrator",
        "plugin": "orchestrator",
    },
    {
        "name": "agent.collaborate",
        "description": "Coordinate Thinker + Coder + Verifier specialist AI agents together via shared blackboard.",
        "safety": "safe",
        "category": "agent",
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Complex task requiring multiple AI specialists"},
            },
            "required": ["task"],
        },
        "source": "orchestrator",
        "plugin": "orchestrator",
    },
)

_MEMORY_TOOL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "name": "memory.remember",
        "description": "Persist a verified fact, note, or preference into JARVIS long-term memory.",
        "safety": "safe",
        "category": "memory",
        "parameters": {
            "type": "object",
            "properties": {
                "fact": {"type": "string"},
                "category": {"type": "string"},
                "key": {"type": "string"},
                "importance": {"type": "number"},
            },
            "required": ["fact"],
        },
        "source": "orchestrator",
        "plugin": "orchestrator",
    },
    {
        "name": "memory.recall",
        "description": "Search JARVIS episodic/vector memory and structured semantic facts.",
        "safety": "safe",
        "category": "memory",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer"},
            },
            "required": ["query"],
        },
        "source": "orchestrator",
        "plugin": "orchestrator",
    },
    {
        "name": "memory.graph_query",
        "description": "Query or link entities and relationships in the JARVIS Knowledge Graph.",
        "safety": "safe",
        "category": "memory",
        "parameters": {
            "type": "object",
            "properties": {
                "entity": {"type": "string"},
                "add_source": {"type": "string"},
                "relation": {"type": "string"},
                "add_target": {"type": "string"},
            },
        },
        "source": "orchestrator",
        "plugin": "orchestrator",
    },
)


@dataclass
class WorklistStep:
    id: int
    title: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    safety: str = "safe"
    status: str = "pending"  # pending | running | done | awaiting_approval | failed | skipped
    result: Any = None
    error: Optional[str] = None
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "tool": self.tool,
            "arguments": self.arguments,
            "safety": self.safety,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 1),
        }


@dataclass
class WorklistRun:
    run_id: str
    session_id: str
    goal: str
    intent: str = "action"
    goal_summary: str = ""
    status: str = "planned"  # planned | running | awaiting_approval | completed | failed | cancelled
    steps: list[WorklistStep] = field(default_factory=list)
    final_answer: str = ""
    pending_step_id: Optional[int] = None
    backend_used: Optional[str] = None
    model_used: Optional[str] = None
    thinking: str = ""
    trace: list[dict[str, Any]] = field(default_factory=list)
    available: bool = True
    degraded_reason: Optional[str] = None
    errors: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    sent_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    replied_at: str = ""
    auto_approve_caution: bool = False
    approved_dangerous: bool = False
    delete_only_approval: bool = False
    forbidden_tools: tuple[str, ...] = ()
    forbidden_prefixes: tuple[str, ...] = ()
    forbid_dangerous: bool = False
    max_steps_limit: int = _DEFAULT_MAX_STEPS
    max_replans: int = 1
    _replans_used: int = 0
    _stalled_replans: int = 0
    history: list[dict[str, str]] = field(default_factory=list, repr=False)
    blackboard: dict[str, Any] = field(
        default_factory=lambda: {"artifacts": [], "notes": [], "agents_used": []},
        repr=False,
    )
    _approved_step_ids: set[int] = field(default_factory=set, repr=False)

    def to_dict(self) -> dict[str, Any]:
        pending_step = None
        if self.pending_step_id is not None:
            for step in self.steps:
                if step.id == self.pending_step_id:
                    pending_step = step.to_dict()
                    break
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "goal": self.goal,
            "intent": self.intent,
            "goal_summary": self.goal_summary,
            "status": self.status,
            "steps": [step.to_dict() for step in self.steps],
            "pending_step_id": self.pending_step_id,
            "pending_step": pending_step,
            "final_answer": self.final_answer,
            "backend": self.backend_used,
            "model": self.model_used,
            "thinking": self.thinking,
            "trace": list(self.trace[-120:]),
            "available": self.available,
            "degraded_reason": self.degraded_reason,
            "errors": list(self.errors),
            "agents_used": list(self.blackboard.get("agents_used") or []),
            "sent_at": self.sent_at,
            "replied_at": self.replied_at or self.sent_at,
        }


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(str(text or "").lower()))


def _compact_schema(params: Any) -> str:
    if not isinstance(params, Mapping):
        return "{}"
    props = params.get("properties")
    if not isinstance(props, Mapping) or not props:
        return "{}"
    required = set(params.get("required") or [])
    parts: list[str] = []
    for name, info in list(props.items())[:8]:
        if name == "approved":
            continue
        if isinstance(info, Mapping) and isinstance(info.get("enum"), list) and info["enum"]:
            ptype = "enum(" + "|".join(str(v) for v in info["enum"][:5]) + ")"
        else:
            ptype = info.get("type", "any") if isinstance(info, Mapping) else "any"
        req = " [required]" if name in required else ""
        parts.append(f"{name}{req}: {ptype}")
    return "(" + ", ".join(parts) + ")"


def _truncate_json(value: Any, limit: int = 800) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(value)
    if len(text) > limit:
        return text[:limit] + "...(truncated)"
    return text


_BYTE_SIZE_KEYS = frozenset({"total", "used", "free", "available", "swap_total", "swap_used", "size"})


def _humanize_byte_fields(value: Any) -> Any:
    """Convert raw >1 MiB integer byte counts into exact GB strings for accurate SLM synthesis."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if (
                str(k) in _BYTE_SIZE_KEYS
                and isinstance(v, int)
                and not isinstance(v, bool)
                and v >= 1_048_576
            ):
                out[f"{k}_gb"] = f"{round(v / (1024 ** 3), 2)} GB"
            else:
                out[str(k)] = _humanize_byte_fields(v)
        return out
    if isinstance(value, list):
        return [_humanize_byte_fields(item) for item in value]
    return value


def _result_has_failure(result: Any) -> Optional[str]:
    if not isinstance(result, Mapping):
        return None
    if result.get("allowed") is False and result.get("decision") not in {"approval_required"}:
        return str(result.get("reason") or result.get("decision") or "blocked")
    if result.get("available") is False and (result.get("reason") or result.get("error")):
        return str(result.get("reason") or result.get("error"))
    if result.get("ok") is False:
        rc = result.get("returncode")
        return str(
            result.get("error")
            or result.get("reason")
            or result.get("stderr")
            or (f"returncode={rc}" if rc not in (None, 0) else "tool returned ok=False")
        )
    if result.get("error") and not result.get("ok", True):
        return str(result.get("error"))
    if result.get("is_error") is True:
        return str(result.get("text") or "MCP tool returned an error")
    # MCP wrappers (e.g. Playwright) may return is_error=False with JSON {"ok": false, "error": "..."} inside text.
    raw_text = result.get("text")
    if isinstance(raw_text, str) and raw_text.lstrip().startswith("{"):
        try:
            inner = json.loads(raw_text)
            if isinstance(inner, Mapping) and inner.get("ok") is False:
                return str(inner.get("error") or inner.get("reason") or "MCP tool returned ok=false")
        except Exception:  # noqa: BLE001
            pass
    return None


class WorklistOrchestrator:
    """Plans and executes step-by-step work lists using small local LLMs + tools + MCP."""

    def __init__(
        self,
        *,
        settings: Optional[Mapping[str, Any]] = None,
        registry: Any = None,
        models: Any = None,
        memory: Any = None,
        events: Optional[EventBus] = None,
        mcp_config_path: Optional[Path] = None,
        checkpoint_dir: Optional[Path] = None,
    ) -> None:
        self.settings = dict(settings or {})
        self.registry = registry
        self.models = models
        self.memory = memory
        self.events = events
        self.mcp_config_path = mcp_config_path or (CONFIG_DIR / "mcp_servers.yaml")
        self.checkpoint_dir = checkpoint_dir or (DATA_DIR / "worklists")
        orch_cfg = dict(self.settings.get("orchestrator") or {}) if isinstance(self.settings.get("orchestrator"), Mapping) else {}
        sys_cfg = dict(self.settings.get("system_os") or {}) if isinstance(self.settings.get("system_os"), Mapping) else {}
        self.step_timeout_seconds = max(5.0, float(orch_cfg.get("step_timeout_seconds", 120.0) or 120.0))
        self.delete_only_approval = bool(orch_cfg.get("delete_only_approval", False))
        self.full_pc_access = bool(sys_cfg.get("full_pc_access", False))
        self._runs: "OrderedDict[str, WorklistRun]" = OrderedDict()
        self._cancelled_runs: set[str] = set()
        self._mcp_tools_cache: dict[str, dict[str, Any]] = {}
        self._sqlite_path: Optional[Path] = (
            (self.checkpoint_dir / "worklists.sqlite")
            if (self.memory is not None or self.checkpoint_dir != (DATA_DIR / "worklists"))
            else None
        )
        if self._sqlite_path is not None:
            self._init_sqlite_db()
        # Late-2026 5-layer upgrades (isolated under checkpoint_dir during tests)
        self._init_layer_extensions()

    def _init_layer_extensions(self) -> None:
        from .ambient_context import AmbientContextBus
        from .biomimetic_memory import BiomimeticMemory
        from .code_graph import CodeGraph
        from .critic_harness import GroundedCritic, HarnessEvolver
        from .semantic_router import build_default_router
        from .skill_loop import SkillLoop
        from .sleep_compute import SleepTimeCompute

        isolated = self.checkpoint_dir != (DATA_DIR / "worklists")
        self.semantic_router = build_default_router()
        self.ambient = AmbientContextBus(ttl_seconds=3.0)
        self.code_graph = CodeGraph(
            db_path=(self.checkpoint_dir / "code_graph.sqlite") if isolated else None
        )
        self.sleep_compute = SleepTimeCompute(
            db_path=(self.checkpoint_dir / "working_brief.sqlite") if isolated else None
        )
        self.skill_loop = SkillLoop(
            skills_dir=(self.checkpoint_dir / "learned_skills") if isolated else None,
            db_path=(self.checkpoint_dir / "skills_curator.sqlite") if isolated else None,
        )
        self.biomimetic = BiomimeticMemory(
            db_path=(self.checkpoint_dir / "biomimetic.sqlite") if isolated else None
        )
        critic_db = (self.checkpoint_dir / "critic_harness.sqlite") if isolated else None
        self.critic = GroundedCritic(db_path=critic_db)
        self.harness = HarnessEvolver(db_path=critic_db)
        try:
            self.skill_loop.sync_into_router(self.semantic_router, min_uses=1)
        except Exception:  # noqa: BLE001
            pass

    # ── run store & disk/SQLite checkpoints + audit ──────────────────────────

    def _init_sqlite_db(self) -> None:
        if self._sqlite_path is None:
            return
        try:
            self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._sqlite_path))
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS worklist_runs (
                    run_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS execution_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    step_id INTEGER NOT NULL,
                    tool TEXT NOT NULL,
                    status TEXT NOT NULL,
                    duration_ms REAL DEFAULT 0.0,
                    error TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()
            conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("worklist sqlite init failed: %s", exc)

    def _record_execution_audit(self, run: WorklistRun, step: WorklistStep) -> None:
        if self._sqlite_path is None:
            return
        try:
            conn = sqlite3.connect(str(self._sqlite_path))
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                INSERT INTO execution_audit (run_id, step_id, tool, status, duration_ms, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    int(step.id),
                    step.tool,
                    step.status,
                    float(step.duration_ms or 0.0),
                    str(step.error or "")[:400],
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()
            conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("execution audit insert failed: %s", exc)

    def list_execution_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        if self._sqlite_path is None or not self._sqlite_path.is_file():
            return []
        try:
            conn = sqlite3.connect(str(self._sqlite_path))
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT run_id, step_id, tool, status, duration_ms, error, created_at FROM execution_audit ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit or 50), 500)),),
            ).fetchall()
            conn.close()
            return [dict(r) for r in rows]
        except Exception:  # noqa: BLE001
            return []

    def _checkpoint_path(self, run_id: str) -> Optional[Path]:
        if self.memory is None and self.checkpoint_dir == (DATA_DIR / "worklists"):
            return None
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(run_id or ""))
        if not safe_id:
            return None
        return self.checkpoint_dir / f"{safe_id}.json"

    def _write_checkpoint(self, run: WorklistRun) -> None:
        path = self._checkpoint_path(run.run_id)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = run.to_dict()
            # Keep checkpoints compact by capping huge step results (e.g. raw image b64)
            compact_steps = []
            for st in data.get("steps") or []:
                st_copy = dict(st)
                if st_copy.get("result") is not None:
                    raw_res = st_copy["result"]
                    if isinstance(raw_res, dict) and "image_b64" in raw_res:
                        raw_res = {k: (f"<b64:{len(str(v))}>" if k == "image_b64" else v) for k, v in raw_res.items()}
                    st_copy["result"] = raw_res
                compact_steps.append(st_copy)
            data["steps"] = compact_steps
            data["max_steps_limit"] = run.max_steps_limit
            data["max_replans"] = run.max_replans
            data["_replans_used"] = run._replans_used
            data["auto_approve_caution"] = run.auto_approve_caution
            data["approved_dangerous"] = run.approved_dangerous
            data["forbid_dangerous"] = run.forbid_dangerous
            data["blackboard"] = run.blackboard
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
            tmp.replace(path)
            self._prune_checkpoints(path.parent)
            if self._sqlite_path is not None:
                try:
                    conn = sqlite3.connect(str(self._sqlite_path))
                    conn.execute(
                        """
                        INSERT INTO worklist_runs (run_id, session_id, goal, status, payload, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(run_id) DO UPDATE SET
                            status=excluded.status,
                            payload=excluded.payload,
                            updated_at=excluded.updated_at
                        """,
                        (
                            run.run_id,
                            run.session_id,
                            run.goal,
                            run.status,
                            json.dumps(data, ensure_ascii=False, default=str),
                            datetime.now(timezone.utc).isoformat(),
                        ),
                    )
                    conn.commit()
                    conn.close()
                except Exception as sql_exc:  # noqa: BLE001
                    logger.debug("sqlite checkpoint write failed: %s", sql_exc)
        except Exception as exc:  # noqa: BLE001
            logger.debug("worklist checkpoint write failed: %s", exc)

    @staticmethod
    def _prune_checkpoints(directory: Path) -> None:
        try:
            files = sorted(
                directory.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for stale in files[_MAX_RUNS:]:
                try:
                    stale.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _load_checkpoint(self, run_id: str) -> Optional[WorklistRun]:
        data: Any = None
        path = self._checkpoint_path(run_id)
        if path is not None and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                data = None
        if data is None and self._sqlite_path is not None and self._sqlite_path.is_file():
            try:
                conn = sqlite3.connect(str(self._sqlite_path))
                row = conn.execute("SELECT payload FROM worklist_runs WHERE run_id = ?", (run_id,)).fetchone()
                conn.close()
                if row and row[0]:
                    data = json.loads(row[0])
            except Exception:  # noqa: BLE001
                data = None
        if not isinstance(data, Mapping):
            return None
        steps = [
            WorklistStep(
                id=int(s.get("id") or idx),
                title=str(s.get("title") or s.get("tool") or ""),
                tool=str(s.get("tool") or ""),
                arguments=dict(s.get("arguments") or {}),
                safety=str(s.get("safety") or "safe"),
                status=str(s.get("status") or "pending"),
                result=s.get("result"),
                error=s.get("error"),
                duration_ms=float(s.get("duration_ms") or 0.0),
            )
            for idx, s in enumerate(data.get("steps") or [], start=1)
            if isinstance(s, Mapping)
        ]
        bb = data.get("blackboard") if isinstance(data.get("blackboard"), Mapping) else {}
        return WorklistRun(
            run_id=str(data.get("run_id") or run_id),
            session_id=str(data.get("session_id") or "default"),
            goal=str(data.get("goal") or ""),
            intent=str(data.get("intent") or "action"),
            goal_summary=str(data.get("goal_summary") or ""),
            status=str(data.get("status") or "planned"),
            steps=steps,
            final_answer=str(data.get("final_answer") or ""),
            pending_step_id=data.get("pending_step_id"),
            backend_used=data.get("backend"),
            model_used=data.get("model"),
            available=bool(data.get("available", True)),
            degraded_reason=data.get("degraded_reason"),
            errors=list(data.get("errors") or []),
            sent_at=str(data.get("sent_at") or ""),
            replied_at=str(data.get("replied_at") or ""),
            auto_approve_caution=bool(data.get("auto_approve_caution", False)),
            approved_dangerous=bool(data.get("approved_dangerous", False)),
            forbid_dangerous=bool(data.get("forbid_dangerous", False)),
            max_steps_limit=int(data.get("max_steps_limit") or _DEFAULT_MAX_STEPS),
            max_replans=int(data.get("max_replans") or 12),
            _replans_used=int(data.get("_replans_used") or 0),
            blackboard={
                "artifacts": list(bb.get("artifacts") or []),
                "notes": list(bb.get("notes") or []),
                "agents_used": list(bb.get("agents_used") or []),
                "found_files": list(bb.get("found_files") or []),
                "failed_approaches": list(bb.get("failed_approaches") or []),
                "milestone_digest": list(bb.get("milestone_digest") or []),
            },
        )

    def _save_run(self, run: WorklistRun) -> None:
        if run.run_id in self._runs:
            self._runs.move_to_end(run.run_id)
        self._runs[run.run_id] = run
        while len(self._runs) > _MAX_RUNS:
            self._runs.popitem(last=False)
        self._write_checkpoint(run)

    def get_run(self, run_id: str) -> Optional[WorklistRun]:
        run = self._runs.get(run_id)
        if run is None:
            run = self._load_checkpoint(run_id)
            if run is not None:
                self._runs[run.run_id] = run
        return run

    def clear_runs(self, session_id: Optional[str] = None) -> int:
        """Clear in-memory and disk-checkpointed worklist runs (all or for one session)."""
        removed = 0
        for rid, run in list(self._runs.items()):
            if session_id is None or run.session_id == session_id:
                self._runs.pop(rid, None)
                removed += 1
        cp_dir = self.checkpoint_dir
        if cp_dir is not None and cp_dir.is_dir():
            for path in cp_dir.glob("*.json"):
                if session_id is None:
                    try:
                        path.unlink()
                        removed += 1
                    except OSError:
                        pass
                else:
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                        if isinstance(data, Mapping) and data.get("session_id") == session_id:
                            path.unlink()
                            removed += 1
                    except Exception:  # noqa: BLE001
                        pass
        return removed

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        items = list(reversed(self._runs.values()))[: max(1, int(limit or 20))]
        return [run.to_dict() for run in items]

    def undo_run(self, run_id: str) -> dict[str, Any]:
        """Restore pre-edit snapshots captured for `run_id`."""
        return undo_run_edits(run_id, undo_dir=self.checkpoint_dir / "undo")

    def run_idle_maintenance(self) -> dict[str, Any]:
        """Run unattended idle maintenance: consolidate sessions, tune hints, & report audit stats."""
        cons: dict[str, Any] = {"ok": False, "reason": "memory unavailable"}
        if self.memory is not None and hasattr(self.memory, "consolidate_all"):
            cons = self.memory.consolidate_all(limit_sessions=10)
        elif self.memory is not None and hasattr(self.memory, "consolidate"):
            cons = self.memory.consolidate("default")
        tuned: dict[str, Any] = {}
        if self.memory is not None and hasattr(self.memory, "tune_from_trajectories"):
            tuned = self.memory.tune_from_trajectories()
        audit_count = len(self.list_execution_audit(limit=200))
        return {"ok": True, "consolidated": cons, "tuned": tuned, "recent_audit_entries": audit_count}

    # ── capability discovery (plugins + MCP) ──────────────────────────────────

    def _collect_plugin_tools(self) -> list[dict[str, Any]]:
        if self.registry is None:
            return []
        catalog: list[dict[str, Any]] = []
        seen: set[str] = set()
        plugins = getattr(self.registry, "plugins", None) or {}
        failures = getattr(self.registry, "failures", None) or {}
        for name, plugin in plugins.items():
            if name in failures:
                continue
            try:
                specs = list(plugin.tools())
            except Exception:  # noqa: BLE001
                continue
            for spec in specs:
                if spec.name in seen:
                    continue
                seen.add(spec.name)
                catalog.append(
                    {
                        "name": spec.name,
                        "description": spec.description,
                        "safety": spec.safety,
                        "category": spec.category,
                        "parameters": spec.parameters,
                        "source": "plugin",
                        "plugin": name,
                    }
                )
        return catalog

    def _enabled_mcp_servers(self) -> list[dict[str, Any]]:
        if not self.mcp_config_path.is_file():
            return []
        try:
            payload = yaml.safe_load(self.mcp_config_path.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001
            return []
        servers = payload.get("servers") if isinstance(payload, Mapping) else None
        if not isinstance(servers, list):
            return []
        return [
            dict(entry)
            for entry in servers
            if isinstance(entry, Mapping) and entry.get("enabled")
        ]

    async def _stdio_mcp_request(
        self,
        srv: Mapping[str, Any],
        *,
        remote_tool: Optional[str] = None,
        arguments: Optional[dict[str, Any]] = None,
        timeout: float = 15.0,
    ) -> Any:
        """Run a scoped list_tools or call_tool against a stdio MCP server."""
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client
        from .mcp_client import MCPCallError, _serialize_result, _serialize_tool

        raw_cmd = str(srv.get("command") or "")
        if raw_cmd == "__python__":
            raw_cmd = sys.executable
        params = StdioServerParameters(
            command=raw_cmd,
            args=[str(a) for a in (srv.get("args") or [])],
            env={str(k): str(v) for k, v in (srv.get("env") or {}).items()} or None,
        )

        async def _inner() -> Any:
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    if remote_tool is None:
                        res = await session.list_tools()
                        return [_serialize_tool(t) for t in getattr(res, "tools", []) or []]
                    res = await session.call_tool(remote_tool, arguments or {})
                    serialized = _serialize_result(res)
                    if serialized.get("is_error"):
                        raise MCPCallError(
                            f"{remote_tool} failed: {serialized.get('text') or 'remote tool error'}"
                        )
                    return serialized

        return await asyncio.wait_for(_inner(), timeout=timeout)

    async def refresh_mcp_tools(self) -> list[dict[str, Any]]:
        """Discover tools from enabled SSE or stdio MCP servers in `configs/mcp_servers.yaml`."""
        servers = self._enabled_mcp_servers()
        if not servers:
            return []
        try:
            from .mcp_client import MCPSSEClient, MCP_SDK_AVAILABLE
        except Exception:  # noqa: BLE001
            return []
        if not MCP_SDK_AVAILABLE:
            return []

        found: dict[str, dict[str, Any]] = {}
        for srv in servers:
            transport = str(srv.get("transport") or "sse").lower()
            srv_name = str(srv.get("name") or "mcp")
            timeout = float(srv.get("timeout") or 10.0)
            tools: list[dict[str, Any]] = []
            if transport == "sse":
                url = str(srv.get("url") or "").strip()
                if not url:
                    continue
                client = MCPSSEClient(
                    url,
                    name=srv_name,
                    connect_timeout=timeout,
                    call_timeout=timeout,
                )
                try:
                    await client.connect()
                    tools = await client.list_tools(timeout=timeout)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("MCP SSE discovery failed for %s (%s): %s", srv_name, url, exc)
                    continue
                finally:
                    try:
                        await client.close()
                    except Exception:  # noqa: BLE001
                        pass
                server_spec: dict[str, Any] = {"transport": "sse", "server_url": url}
            elif transport == "stdio":
                if not str(srv.get("command") or "").strip():
                    continue
                try:
                    tools = await self._stdio_mcp_request(srv, timeout=timeout)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("MCP stdio discovery failed for %s: %s", srv_name, exc)
                    continue
                server_spec = {"transport": "stdio", "server_cfg": dict(srv)}
            else:
                continue

            for t in tools:
                tname = f"mcp:{srv_name}:{t['name']}"
                found[tname] = {
                    "name": tname,
                    "description": t.get("description") or f"MCP tool {t['name']} on {srv_name}",
                    "safety": "caution",
                    "category": f"mcp:{srv_name}",
                    "parameters": t.get("input_schema") or {},
                    "source": "mcp",
                    "server": srv_name,
                    "remote_tool": t["name"],
                    "timeout": timeout,
                    **server_spec,
                }
        self._mcp_tools_cache = found
        return list(found.values())

    def catalog(self) -> list[dict[str, Any]]:
        items = self._collect_plugin_tools()
        seen = {item["name"] for item in items}
        for spec in _AGENT_SPECIALIST_CATALOG:
            if spec["name"] not in seen:
                items.append(dict(spec))
                seen.add(spec["name"])
        if self.memory is not None:
            for spec in _MEMORY_TOOL_CATALOG:
                if spec["name"] not in seen:
                    items.append(dict(spec))
                    seen.add(spec["name"])
        items.extend(self._mcp_tools_cache.values())
        return items

    @staticmethod
    def _is_tool_permitted(
        item: Mapping[str, Any],
        *,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
    ) -> bool:
        name = str(item.get("name") or "")
        if forbid_dangerous and str(item.get("safety") or "safe") == "dangerous":
            return False
        if name in forbidden_tools or any(name.startswith(p) for p in forbidden_prefixes):
            return False
        return True

    def select_tool_menu(
        self,
        goal: str,
        limit: int = _DEFAULT_TOOL_MENU_LIMIT,
        *,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
    ) -> list[dict[str, Any]]:
        """Rank permitted tools by relevance to `goal` so small LLMs stay within budget."""
        all_tools = [
            item
            for item in self.catalog()
            if self._is_tool_permitted(
                item,
                forbidden_tools=forbidden_tools,
                forbidden_prefixes=forbidden_prefixes,
                forbid_dangerous=forbid_dangerous,
            )
        ]
        if len(all_tools) <= limit:
            return all_tools

        goal_tokens = _tokenize(goal)
        # Heuristic boosts for common assistant intents
        boost_categories: set[str] = {"system"}
        lowered = goal.lower()
        if any(w in lowered for w in ("open", "launch", "click", "type", "window", "app", "screen", "mouse", "key", "screenshot")):
            boost_categories.update({"automation", "desktop", "computer-use", "vision"})
        if any(w in lowered for w in ("schedule", "every", "remind", "daily", "timer", "interval")):
            boost_categories.add("scheduler")
        if any(w in lowered for w in ("research", "paper", "web", "search", "verify")):
            boost_categories.add("research")
        if any(w in lowered for w in ("skill", "plugin", "create tool", "build tool", "forge", "self")):
            boost_categories.add("forge")
        if any(w in lowered for w in ("speak", "voice", "audio", "transcribe", "read aloud", "tts")):
            boost_categories.add("voice")
        if any(w in lowered for w in ("whatsapp", "message", "send")):
            boost_categories.add("whatsapp")

        wants_shell_file = (
            any(w in lowered for w in ("shell", "powershell", "cmd", "write it to", "writing json", "write json", "write to ", ".py", ".csv", ".json"))
            and not any(w in lowered for w in ("collaborate", "team", "agents"))
        )
        # Layer 0 semantic router boost (sub-10 ms, falls through cleanly when low-confidence)
        sem_boosts: dict[str, float] = {}
        sr = getattr(self, "semantic_router", None)
        if sr is not None:
            try:
                routed = sr.route(goal, top_k=6, kind="tool")
                for m in routed.get("matches") or []:
                    sem_boosts[str(m.get("name") or "")] = float(m.get("score") or 0.0) * 3.5
            except Exception:  # noqa: BLE001
                pass
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for idx, item in enumerate(all_tools):
            if wants_shell_file and item["name"].startswith("agent."):
                continue
            hay = _tokenize(f"{item['name'].replace('.', ' ').replace(':', ' ')} {item['category']} {item['description']}")
            overlap = len(goal_tokens & hay)
            score = overlap * 3.0 + sem_boosts.get(item["name"], 0.0)
            if item["category"] in boost_categories:
                score += 1.5
            if item.get("source") == "mcp" and ("mcp" in goal_tokens or overlap > 0):
                score += 2.0
            if item["name"].startswith("whatsapp.") and not any(
                w in lowered for w in ("whatsapp", "send message", "send a message")
            ):
                score -= 5.0
            if item["name"] == "research.deep_run" and any(
                w in lowered for w in ("web", "internet", "online", "google", "latest", "news", "weather", "current")
            ):
                score += 6.0
            if item["name"] == "research.fetch_url" and (
                "http://" in lowered or "https://" in lowered or any(w in lowered for w in ("fetch", "webpage", "website", "url"))
            ):
                score += 7.0
            if item["name"].startswith("memory.") and any(
                w in lowered for w in ("remember", "recall", "memory", "preference", "graph", "fact")
            ):
                score += 5.5
            if item["name"] == "document_paddleocr.parse" and any(
                w in lowered for w in ("pdf", "invoice", "document", "paddle")
            ):
                score += 5.0
            if item["name"] in {"vlm.describe", "vlm.ocr", "omniparser.ground", "automation.screenshot"} and any(
                w in lowered for w in ("screen", "screenshot", "see", "describe", "ocr", "text", "ui", "icon", "image")
            ):
                score += 4.0
            if item["name"] in {"forge.create", "forge.validate", "forge.enable", "forge.audit"} and any(
                w in lowered for w in ("plugin", "skill", "forge", "self", "create tool", "build tool", "make tool")
            ):
                score += 6.0
            if item["name"] == "agent.code" and wants_shell_file:
                score -= 10.0
            elif item["name"].startswith("agent.") and not wants_shell_file and any(
                w in lowered for w in (
                    "think", "analyze", "architecture", "reason", "debug",
                    "code", "script", "python", "collaborate", "team", "agents", "verify", "review",
                )
            ):
                score += 5.0
            if item["name"] in {"automation.ui_action", "automation.ui_tree"} and any(
                w in lowered for w in ("click", "button", "toggle", "checkbox", "menu", "tab", "window", "notepad", "type into", "uia", "focus")
            ):
                score += 7.0
            if item["name"] == "system.processes" and any(
                w in lowered for w in ("process", "processes")
            ):
                score += 4.0
            if item["name"] in {
                "system.files",
                "system.files_search",
                "system.file_read",
                "system.file_write",
                "system.mkdir",
                "system.file_copy",
                "whatsapp.send",
            } and any(
                w in lowered for w in ("file", "files", "txt", "pdf", "doc", "desktop", "downloads", "documents", "artifacts", "send", "whatsapp", "read", "folder", "folders", "directory", "csv", "json", "script")
            ):
                score += 5.0
            if item["name"] == "system.files" and any(
                w in lowered for w in ("list", "files", "folders", "directory", "contents", "downloads", "desktop", "documents", "artifacts")
            ):
                score += 3.0
            if item["name"] in {"system.archive_create", "system.archive_list"}:
                if any(w in lowered for w in ("zip", "archive", "tar", "compress", "unzip", "extract")):
                    score += 5.5
                elif item["name"] == "system.archive_list":
                    score -= 4.0
            if item["name"] == "system.time" and any(
                w in lowered for w in ("time", "day", "date", "clock", "today", "now")
            ):
                score += 6.0
            if item["name"] == "system.shell" and any(
                w in lowered for w in ("powershell", "shell", "python", "script", "compute", "write", "run ")
            ):
                score += 8.0 if wants_shell_file else 6.0
            if item["name"] in {
                "system.info",
                "system.disks",
                "system.processes",
                "system.apps_running",
                "system.apps_installed",
                "system.files",
                "system.files_search",
                "system.file_read",
                "system.file_write",
                "system.open",
                "system.launch",
                "system.shell",
                "whatsapp.send",
                "automation.screenshot",
                "automation.list_windows",
                "automation.arm",
                "automation.act",
                "schedules.create",
                "schedules.list",
                "research.deep_run",
                "forge.create",
                "forge.upgrade",
                "forge.validate",
                "forge.enable",
            }:
                score += 0.5
            if item["name"] in {"forge.upgrade", "forge.validate"} and any(
                w in lowered for w in ("upgrade", "improve", "self-upgrade", "fix plugin", "update plugin")
            ):
                score += 6.0
            scored.append((score, -idx, item))

        scored.sort(reverse=True)
        return [item for _, _, item in scored[:limit]]

    # ── events & memory helpers ─────────────────────────────────────────────

    async def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.events is None:
            return
        try:
            await self.events.publish(event_type, payload, source="orchestrator")
        except Exception:  # noqa: BLE001
            pass

    def _recent_history_messages(
        self, session_id: str, limit: int = 6, explicit_history: Optional[Sequence[Mapping[str, Any]]] = None
    ) -> list[dict[str, str]]:
        if explicit_history:
            out: list[dict[str, str]] = []
            for item in list(explicit_history)[-limit * 2 :]:
                if isinstance(item, Mapping):
                    role = str(item.get("role") or "user").lower()
                    content = str(item.get("content") or "").strip()
                    if role in {"user", "assistant"} and content:
                        out.append({"role": role, "content": content[:800]})
            return out
        if self.memory is None or not hasattr(self.memory, "recent_turns"):
            return []
        try:
            turns = self.memory.recent_turns(session_id, limit=limit)
        except Exception:  # noqa: BLE001
            return []
        messages: list[dict[str, str]] = []
        for t in turns or []:
            u = str(t.get("user_input") or "").strip()
            a = str(t.get("assistant_response") or "").strip()
            low_a = a.lower()
            if (
                low_a.startswith("step 1: greeting via ")
                or low_a == "[pending user confirmation]"
            ):
                continue
            if u:
                messages.append({"role": "user", "content": u[:800]})
            if a:
                messages.append({"role": "assistant", "content": a[:800]})
        return messages

    @staticmethod
    def _sanitize_memory_snippet(text: str) -> str:
        """Strip role-spoofing / directive lines before placing recalled memory into system context."""
        cleaned_lines: list[str] = []
        for raw_line in str(text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            low = line.lower()
            if low.startswith(("system:", "assistant:", "developer:", "ignore previous", "<|im_start|>", "<think>", "</think>")):
                continue
            cleaned_lines.append(line)
        return " ".join(cleaned_lines)[:360]

    def _recall_context(self, session_id: str, goal: str) -> str:
        lines: list[str] = []
        seen: set[str] = set()
        items: list[Any] = []
        if self.memory is not None:
            try:
                items = list(self.memory.recall(session_id, goal, top_k=4, cross_session=True) or [])
            except TypeError:
                try:
                    items = list(self.memory.recall(session_id, goal, top_k=4) or [])
                except Exception:  # noqa: BLE001
                    items = []
            except Exception:  # noqa: BLE001
                items = []

        for item in items[:4]:
            raw_text = getattr(item, "content", None) or getattr(item, "summary", None) or ""
            snippet = self._sanitize_memory_snippet(str(raw_text))
            if snippet and snippet not in seen:
                seen.add(snippet)
                lines.append(f"- {snippet}")

        q_words = _tokenize(goal)
        sem = getattr(self.memory, "semantic", None) if self.memory is not None else None
        if sem is not None and hasattr(sem, "get_facts"):
            try:
                for fact in list(sem.get_facts() or []):
                    cat = str(fact.get("category") or "")
                    key_raw = str(fact.get("key") or "")
                    val_raw = str(fact.get("value") or "")
                    ftext = f"{key_raw}: {val_raw}"
                    match_text = f"{cat} {key_raw} {key_raw.replace('_', ' ')} {val_raw}"
                    is_core_identity = cat.lower() in {"personal", "user", "identity"} and bool(
                        re.search(r"\b(name|who|me|my|i)\b", goal.lower())
                    )
                    if q_words and not is_core_identity and not (_tokenize(match_text) & q_words):
                        continue
                    snippet = self._sanitize_memory_snippet(ftext)
                    if snippet and snippet not in seen:
                        seen.add(snippet)
                        lines.append(f"- [fact] {snippet}")
                    if len(lines) >= 6:
                        break
            except Exception:  # noqa: BLE001
                pass

        kg = getattr(self.memory, "knowledge_graph", None) or getattr(self.memory, "graph", None)
        if kg is not None and hasattr(kg, "search_entities"):
            try:
                for node in list(kg.search_entities(query=goal, limit=3) or []):
                    n_name = str(getattr(node, "name", "") or "").strip()
                    if not n_name:
                        continue
                    rels = kg.get_related_entities(n_name, max_depth=1) if hasattr(kg, "get_related_entities") else []
                    rel_names = [str(getattr(r, "name", "") or "") for r in (rels or [])[:3] if getattr(r, "name", None)]
                    g_text = f"[graph] {n_name}" + (f" -> {', '.join(rel_names)}" if rel_names else "")
                    snippet = self._sanitize_memory_snippet(g_text)
                    if snippet and snippet not in seen:
                        seen.add(snippet)
                        lines.append(f"- {snippet}")
            except Exception:  # noqa: BLE001
                pass
        if hasattr(self.memory, "get_learned_hints"):
            try:
                for hint in list(self.memory.get_learned_hints(limit=3) or []):
                    snippet = self._sanitize_memory_snippet(f"[hint] {hint}")
                    if snippet and snippet not in seen:
                        seen.add(snippet)
                        lines.append(f"- {snippet}")
            except Exception:  # noqa: BLE001
                pass

        # Sleep-Time Compute <working_brief> (pre-computed offline, near-zero live cost)
        sc = getattr(self, "sleep_compute", None)
        if sc is not None:
            try:
                latest = sc.get_latest()
                if latest.get("available") and latest.get("brief"):
                    lines.insert(0, str(latest["brief"])[:600])
            except Exception:  # noqa: BLE001
                pass

        # Biomimetic 4-network graph recall scored with promoted HarnessEvolver weights
        bio = getattr(self, "biomimetic", None)
        harness = getattr(self, "harness", None)
        if bio is not None:
            try:
                active_w = harness.active_config() if harness is not None else None
                bio_hits = bio.recall(
                    goal,
                    networks=["world", "opinion", "observation"],
                    top_k=3,
                    session_id=session_id,
                    cross_session=True,
                    weights=active_w,
                )
                self._last_recalled_bio_ids = [int(h["id"]) for h in bio_hits if float(h.get("score") or 0.0) >= 0.12]
                for h in bio_hits:
                    if float(h.get("score") or 0.0) < 0.12:
                        continue
                    tag = f"bio:{h.get('network', 'world')}"
                    snippet = self._sanitize_memory_snippet(f"[{tag}] {h.get('content', '')}")
                    if snippet and snippet not in seen:
                        seen.add(snippet)
                        lines.append(f"- {snippet}")
            except Exception:  # noqa: BLE001
                pass

        # Zero-LLM Ambient Context injected ONLY on deictic prompts ("fix this", "on my screen", etc.)
        amb = getattr(self, "ambient", None)
        if amb is not None:
            try:
                from .ambient_context import is_deictic_prompt

                if is_deictic_prompt(goal):
                    brief = amb.format_brief()
                    if brief:
                        lines.append(brief[:400])
            except Exception:  # noqa: BLE001
                pass
        return "\n".join(lines[:8])

    def _remember_run(self, run: WorklistRun) -> None:
        if self.memory is None:
            return
        # Skip heavy CPU embedding writes for trivial 0 ms deterministic queries (e.g. time, mute).
        if (
            run.backend_used == "deterministic"
            and len(run.steps) == 1
            and run.steps[0].tool in {"system.time", "system.volume_set", "system.power", "system.disks", "system.info", "system.processes", "automation.screenshot"}
        ):
            return
        try:
            self.memory.remember(
                session_id=run.session_id,
                user_input=run.goal,
                assistant_response=run.final_answer or run.goal_summary,
                metadata={
                    "source": "orchestrator",
                    "run_id": run.run_id,
                    "intent": run.intent,
                    "status": run.status,
                    "steps": len(run.steps),
                    "sent_at": run.sent_at,
                    "replied_at": run.replied_at or datetime.now(timezone.utc).isoformat(),
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("orchestrator memory.remember failed: %s", exc)

    # ── planning ────────────────────────────────────────────────────────────

    def _build_planner_prompt(
        self,
        goal: str,
        menu: Sequence[Mapping[str, Any]],
        memory_context: str,
        max_steps: int,
    ) -> tuple[str, str]:
        tool_lines = [
            f"- {t['name']} [{t['safety']}]: {str(t['description']).split('.', 1)[0][:68]} args={_compact_schema(t.get('parameters'))}"
            for t in menu
        ]
        home_dir = Path.home()
        desk_dir = home_dir / "Desktop"
        system = (
            "JARVIS ONE task planner (Windows OS; never emit Unix-only shell commands like cat/grep/rm). Output ONLY valid JSON: "
            '{"intent":"action"|"chat","goal_summary":"...","steps":[{"title":"...","tool":"...","arguments":{}}]}.\n'
            f"Paths: Home={home_dir}, Desktop={desk_dir}, Downloads={home_dir / 'Downloads'}, Documents={home_dir / 'Documents'}, Repo={REPO_ROOT}.\n"
            "Rules:\n"
            "1. intent='action' for live PC/OS/disks/apps/processes/files/Desktop/WhatsApp/screenshots/web/scheduling/plugins/teams. Never guess live data.\n"
            "2. Web search->research.deep_run; URL fetch->research.fetch_url; any PC drive/folder/Desktop/files (C:\\, D:\\, E:\\, etc.)->system.files/system.files_search/system.file_read; WhatsApp->whatsapp.send(to,path/text); "
            "memory->memory.remember/memory.recall/memory.graph_query; screen->automation.screenshot+vision.describe/omniparser.ground; missing tools->forge.create(mode='llm')->forge.enable; self-upgrade->forge.upgrade; "
            "write/save text/JSON/code files directly->system.file_write(path,content) (auto-creates parent dirs; NEVER call system.mkdir on a file path); run a Python script file->system.shell(argv=['python','D:/path/to/script.py']) (NEVER use read_text() to run a script); teams->agent.think/verify/collaborate.\n"
            "3. intent='chat' for greetings, personal facts ('remember...', 'my ...'), or recall ('what is my...').\n"
            f"4. Handle casual typos naturally. Max {max_steps} steps; use ONLY exact Available Tools names and arg keys.\n"
            'Ex: "send a.txt from desktop via whatsapp 9064140129" -> '
            '{"intent":"action","goal_summary":"Find Desktop/a.txt and send via WhatsApp",'
            '"steps":[{"title":"Find a.txt","tool":"system.files","arguments":{"folder":"desktop","query":"a.txt"}},'
            '{"title":"Send via WhatsApp","tool":"whatsapp.send","arguments":{"to":"9064140129","path":"Desktop/a.txt"}}]}'
        )
        parts = []
        if memory_context:
            parts.append(f"Memory:\n{memory_context[:400]}")
        parts.append("Tools:\n" + ("\n".join(tool_lines) or "(none)"))
        parts.append(f"User Request:\n{goal}")
        return system, "\n\n".join(parts)

    @staticmethod
    def _try_fast_plan(
        goal: str,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[tuple[str, list[WorklistStep]]]:
        """0 ms deterministic fast-path for clean single-intent OS & read-only commands."""
        raw_clean = re.sub(r"\s+", " ", (goal or "").strip()).rstrip("?.!")
        text = raw_clean.lower()
        if not text or len(text) > 95:
            return None

        def _make(tool: str, title: str, arguments: Optional[dict[str, Any]] = None) -> Optional[tuple[str, list[WorklistStep]]]:
            meta = by_name.get(tool)
            if meta is None:
                return None
            return title, [
                WorklistStep(
                    id=1,
                    title=title,
                    tool=tool,
                    arguments=dict(arguments or {}),
                    safety=str(meta.get("safety") or "safe"),
                )
            ]

        # Compound goals go to the full planner
        if re.search(r"\b(and|then|after|edit|delete|remove|trash|send|whatsapp|research)\b", text):
            if "files and folders" not in text:
                return None

        # Power actions (0 ms instead of ~60s planner swap)
        if re.fullmatch(r"(?:please\s+)?(?:put\s+(?:my\s+|the\s+)?pc\s+to\s+sleep|sleep\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system)|sleep)", text):
            return _make("system.power", "Sleep PC", {"action": "sleep"})
        if re.fullmatch(r"(?:please\s+)?hibernate(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system))?", text):
            return _make("system.power", "Hibernate PC", {"action": "hibernate"})
        if re.fullmatch(r"(?:please\s+)?(?:restart|reboot)(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system))?", text):
            return _make("system.power", "Restart PC", {"action": "restart"})
        if re.fullmatch(r"(?:please\s+)?(?:shutdown|shut\s+down|turn\s+off)(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|system))?", text):
            return _make("system.power", "Shutdown PC", {"action": "shutdown"})
        if re.fullmatch(r"(?:please\s+)?(?:log\s*off|sign\s+out)", text):
            return _make("system.power", "Log off", {"action": "logoff"})
        if re.fullmatch(r"(?:please\s+)?lock(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|screen|workstation))?", text):
            return _make("system.power", "Lock PC", {"action": "lock"})

        # Volume shortcuts
        if re.fullmatch(r"(?:please\s+)?mute(?:\s+(?:the\s+)?(?:volume|sound|audio))?", text):
            return _make("system.volume_set", "Mute volume", {"action": "mute"})
        if re.fullmatch(r"(?:please\s+)?unmute(?:\s+(?:the\s+)?(?:volume|sound|audio))?", text):
            return _make("system.volume_set", "Unmute volume", {"action": "unmute"})
        vol_match = re.fullmatch(r"(?:please\s+)?set\s+(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})%?", text)
        if vol_match:
            lvl = max(0, min(100, int(vol_match.group(1))))
            return _make("system.volume_set", f"Set volume to {lvl}%", {"action": "set", "level": lvl})

        # Create folder in Desktop / Downloads / Documents / Pictures / Music / Videos (handles typos like "foldr")
        mkdir_m1 = re.fullmatch(
            r"(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?fold(?:er|r)\s+(?:named?\s+)?([a-zA-Z0-9._-]+)\s+(?:on|in)\s+(?:my\s+|the\s+)?(desktop|documents|downloads|pictures|music|videos)",
            raw_clean,
            re.IGNORECASE,
        )
        mkdir_m2 = re.fullmatch(
            r"(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?([a-zA-Z0-9._-]+)\s+(?:name(?:d)?\s+)?fold(?:er|r)\s+(?:on|in)\s+(?:my\s+|the\s+)?(desktop|documents|downloads|pictures|music|videos)",
            raw_clean,
            re.IGNORECASE,
        )
        mkdir_m = mkdir_m1 or mkdir_m2
        if mkdir_m:
            fname = mkdir_m.group(1).strip()
            folder_key = mkdir_m.group(2).lower()
            real_target = Path.home() / folder_key.capitalize() / fname
            return _make("system.mkdir", f"Create folder {fname} on {folder_key.capitalize()}", {"path": str(real_target)})

        # Open / launch installed Windows desktop app directly (never send desktop apps to Playwright)
        app_match = re.fullmatch(
            r"(?:please\s+)?(?:open|launch|start|run)\s+(?:the\s+|my\s+)?(brave(?:\s+browser)?|google\s+chrome|chrome|microsoft\s+edge|edge|notepad|calculator|calc|file\s+explorer|explorer|vs\s*code|vscode|paint|mspaint|cmd|command\s+prompt|powershell|windows\s+terminal|terminal|task\s+manager|settings)",
            text,
        )
        if app_match and sys.platform == "win32":
            app_key = re.sub(r"\s+", " ", app_match.group(1).strip().lower())
            exe_candidates: dict[str, list[str]] = {
                "brave": [
                    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                    r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
                    str(Path.home() / r"AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe"),
                ],
                "brave browser": [
                    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                    r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
                    str(Path.home() / r"AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe"),
                ],
                "chrome": [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                ],
                "google chrome": [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                ],
                "edge": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
                "microsoft edge": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
                "notepad": ["notepad.exe"],
                "calc": ["calc.exe"],
                "calculator": ["calc.exe"],
                "explorer": ["explorer.exe"],
                "file explorer": ["explorer.exe"],
                "paint": ["mspaint.exe"],
                "mspaint": ["mspaint.exe"],
                "cmd": ["cmd.exe"],
                "command prompt": ["cmd.exe"],
                "powershell": ["powershell.exe"],
                "terminal": ["wt.exe", "powershell.exe"],
                "windows terminal": ["wt.exe", "powershell.exe"],
                "task manager": ["taskmgr.exe"],
                "settings": ["ms-settings:"],
                "vscode": [str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe")],
                "vs code": [str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe")],
            }
            cands = exe_candidates.get(app_key, [])
            resolved_target = next((c for c in cands if c.endswith(":") or Path(c).exists()), cands[0] if cands else app_key)
            if "system.open" in by_name and (resolved_target.endswith(":") or Path(resolved_target).exists()):
                return _make("system.open", f"Open {app_key}", {"target": resolved_target})
            if "system.shell" in by_name:
                return _make("system.shell", f"Launch {app_key}", {"command": f"Start-Process '{resolved_target}'"})

        # Screenshot
        if re.fullmatch(r"(?:please\s+)?(?:take\s+a\s+|capture\s+)?screenshot(?:\s+of\s+(?:my|the)\s+screen)?", text):
            return _make("automation.screenshot", "Take screenshot")

        if re.search(r"\b(create|write|run|execute|screenshot)\b", text):
            return None

        if re.fullmatch(r"(?:what(?:'s|\s+is)?\s+(?:the\s+)?(?:current\s+|local\s+)?time(?:\s+(?:right\s+)?now)?|what\s+time\s+is\s+it(?:\s+(?:right\s+)?now)?|(?:current|local|check|tell\s+me\s+(?:the\s+)?)\s*time)", text):
            return _make("system.time", "Check local time")
        if re.fullmatch(r"(?:check\s+|show\s+|get\s+)?(?:my\s+)?(?:disk\s+(?:space|usage)|storage(?:\s+usage)?|disks)", text):
            return _make("system.disks", "Check disk usage")
        if re.fullmatch(r"(?:check\s+|show\s+|get\s+)?(?:my\s+)?(?:system\s+info|os\s+info|os\s+version|pc\s+specs)", text):
            return _make("system.info", "Check OS and system info")
        if re.fullmatch(r"(?:list\s+|show\s+|check\s+)?(?:my\s+)?(?:running\s+)?processes", text):
            return _make("system.processes", "List running processes")
        drive_match = re.fullmatch(
            r"(?:list|show|scan)\s+(?:all\s+)?(?:the\s+)?files(?:\s+and\s+folders)?\s+(?:in|on)\s+([a-zA-Z]):\\?(?:\s+drive)?",
            raw_clean,
            re.IGNORECASE,
        )
        if drive_match:
            drv = f"{drive_match.group(1).upper()}:\\"
            return _make("system.files", f"List files on {drv}", {"folder": drv})
        folder_match = re.fullmatch(
            r"(?:list|show)\s+(?:all\s+)?(?:the\s+)?files(?:\s+and\s+folders)?\s+(?:in|on)\s+(?:my\s+|the\s+)?(home|desktop|documents|downloads|pictures|music|videos|artifacts)(?:\s+(?:folder|directory|dir))?",
            text,
        )
        if folder_match:
            folder = folder_match.group(1)
            return _make("system.files", f"List files in {folder}", {"folder": folder})
        return None

    @staticmethod
    def _extract_thinking(res: Mapping[str, Any]) -> str:
        for key in ("thinking", "reasoning", "reasoning_content"):
            val = res.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:2000]
        raw = str(res.get("content") or res.get("raw_content") or "")
        match = re.search(r"<think>([\s\S]*?)</think>", raw, re.IGNORECASE)
        if match:
            return match.group(1).strip()[:2000]
        return ""

    @staticmethod
    def _record_trace(run: WorklistRun, stage: str, **fields: Any) -> None:
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            **fields,
        }
        run.trace.append(entry)
        if len(run.trace) > 120:
            del run.trace[: len(run.trace) - 120]

    @staticmethod
    def _choose_plan_task_hint(goal: str) -> str:
        low = str(goal or "").lower()
        if any(
            k in low
            for k in (".py", ".js", ".ts", ".ps1", ".rs", ".sql", "python script", "write a script", "create a python", "code", "debug", "refactor", "regex", "patch")
        ):
            return "coding"
        if len(low.split()) >= 18 or any(
            k in low
            for k in ("research", "collaborate", "team", "analyze", "compare", "forge", "upgrade", "multi-step", "workflow")
        ):
            return "reasoning"
        return "tool_calling"

    async def _plan(
        self,
        *,
        goal: str,
        session_id: str,
        backend: Optional[str],
        max_steps: int,
        history: Optional[Sequence[Mapping[str, Any]]] = None,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
    ) -> tuple[str, str, list[WorklistStep], Optional[str], Optional[str], Optional[str]]:
        if self.models is None:
            self._last_plan_thinking = ""
            self._last_plan_source = "unavailable"
            return "chat", goal, [], None, None, "model router unavailable"

        if (
            (_PERSONAL_MEMORY_RE.search(goal) or _CASUAL_SHORT_RE.match(goal) or _PURE_CHAT_START_RE.match(goal))
            and not _ACTION_HINT_RE.search(goal)
            and not _URL_OR_FILE_EXT_RE.search(goal)
        ):
            self._last_plan_thinking = "Direct chat intent matched (fast conversational route)."
            self._last_plan_source = "chat-shortcut"
            return "chat", goal, [], None, None, None

        if self._enabled_mcp_servers() and not self._mcp_tools_cache:
            await self.refresh_mcp_tools()

        by_name = {item["name"]: item for item in self.catalog()}
        if backend is None:
            fast = self._try_fast_plan(goal, by_name)
            if fast is not None:
                summary, fast_steps = fast
                allowed = [
                    st for st in fast_steps
                    if st.tool not in forbidden_tools
                    and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                    and not (forbid_dangerous and st.safety == "dangerous")
                ]
                if allowed:
                    self._last_plan_thinking = f"0 ms deterministic fast-path matched: {summary}"
                    self._last_plan_source = "fast-path"
                    return "action", summary, allowed, "deterministic", "fast-path", None

        menu = self.select_tool_menu(
            goal,
            forbidden_tools=forbidden_tools,
            forbidden_prefixes=forbidden_prefixes,
            forbid_dangerous=forbid_dangerous,
        )
        history_msgs = self._recent_history_messages(session_id, limit=4, explicit_history=history)
        history_text = "\n".join(f"{m['role'].upper()}: {m['content'][:250]}" for m in history_msgs[-6:])
        recalled_text = self._recall_context(session_id, goal)
        memory_context = "\n".join(part for part in (history_text, recalled_text) if part)

        system, prompt = self._build_planner_prompt(goal, menu, memory_context, max_steps)
        allowed_names = [str(item.get("name") or "") for item in menu if item.get("name")]
        step_item = {
            "type": "object",
            "required": ["title", "tool", "arguments"],
            "properties": {
                "title": {"type": "string"},
                "tool": (
                    {"type": "string", "enum": allowed_names}
                    if allowed_names
                    else {"type": "string"}
                ),
                "arguments": {"type": "object"},
            },
        }
        schema = {
            "type": "object",
            "required": ["intent", "goal_summary", "steps"],
            "properties": {
                "intent": (
                    {"type": "string", "enum": ["action"]}
                    if (_ACTION_HINT_RE.search(goal) and allowed_names)
                    else {"type": "string", "enum": ["action", "chat"]}
                ),
                "goal_summary": {"type": "string"},
                "steps": {
                    "type": "array",
                    "minItems": 1 if (_ACTION_HINT_RE.search(goal) and allowed_names) else 0,
                    "maxItems": max(1, min(int(max_steps or _DEFAULT_MAX_STEPS), 12)),
                    "items": step_item,
                },
            },
        }
        plan_hint = self._choose_plan_task_hint(goal)
        try:
            res = await asyncio.wait_for(
                self.models.generate(
                    prompt,
                    system=system,
                    temperature=0.0,
                    max_tokens=1536,
                    backend=backend,
                    json_schema=schema,
                    smart=True if backend is None else None,
                    task_hint=plan_hint,
                ),
                timeout=60.0,
            )
        except asyncio.TimeoutError:
            return "chat", goal, [], None, None, f"planner timed out after 60s ({plan_hint})"
        except ModelRouterError as exc:
            return "chat", goal, [], None, None, str(exc)

        backend_used = res.get("backend")
        model_used = res.get("model")
        self._last_plan_thinking = self._extract_thinking(res)
        self._last_plan_source = str(backend_used or "router")
        parsed = res.get("parsed")
        if parsed is None:
            try:
                parsed = json.loads(str(res.get("content") or "{}"))
            except Exception:  # noqa: BLE001
                parsed = {"intent": "chat", "goal_summary": goal, "steps": []}

        intent = str(parsed.get("intent") or "chat").lower()
        if intent not in {"chat", "action"}:
            intent = "chat"
        goal_summary = str(parsed.get("goal_summary") or goal).strip() or goal
        raw_steps = parsed.get("steps") if isinstance(parsed.get("steps"), list) else []

        steps: list[WorklistStep] = []
        for raw in raw_steps[:max_steps]:
            if not isinstance(raw, Mapping):
                continue
            tool_name = str(raw.get("tool") or "").strip().split("(", 1)[0].strip()
            if tool_name not in by_name:
                continue
            meta = by_name[tool_name]
            args = raw.get("arguments")
            if not isinstance(args, Mapping):
                args = {}
            if tool_name == "system.shell" and not args.get("command") and not args.get("argv"):
                continue
            steps.append(
                WorklistStep(
                    id=len(steps) + 1,
                    title=str(raw.get("title") or tool_name),
                    tool=tool_name,
                    arguments=dict(args),
                    safety=str(meta.get("safety") or "safe"),
                )
            )
        if not steps:
            intent = "chat"
        return intent, goal_summary, steps, backend_used, model_used, None

    # ── execution & repair ──────────────────────────────────────────────────

    def _is_forbidden(self, run: WorklistRun, step: WorklistStep) -> Optional[str]:
        if run.forbid_dangerous and step.safety == "dangerous":
            return f"{step.tool} is dangerous and cannot run in this channel"
        if step.tool in run.forbidden_tools or any(
            step.tool.startswith(p) for p in run.forbidden_prefixes
        ):
            return f"{step.tool} is restricted in this channel"
        return None

    @staticmethod
    def _is_delete_step(step: WorklistStep) -> bool:
        """True only for steps that delete/trash files or directories."""
        tool_low = str(step.tool or "").strip().lower()
        if tool_low in {"system.file_trash", "system.file_delete"} or tool_low.endswith(
            (".file_trash", ".file_delete")
        ):
            return True
        if tool_low in {"system.shell", "system.launch"}:
            args = step.arguments if isinstance(step.arguments, Mapping) else {}
            cmd = args.get("command") or args.get("argv") or ""
            return is_delete_command(cmd)
        return False

    def _needs_approval(self, run: WorklistRun, step: WorklistStep) -> bool:
        if step.id in run._approved_step_ids:
            return False
        if run.delete_only_approval:
            return self._is_delete_step(step)
        if step.safety == "safe":
            return False
        if step.safety == "caution":
            return not run.auto_approve_caution
        return not run.approved_dangerous

    async def _invoke_agent_tool(
        self,
        tool_name: str,
        args: Mapping[str, Any],
        *,
        run: Optional[WorklistRun] = None,
        backend: Optional[str] = None,
    ) -> dict[str, Any]:
        if self.models is None:
            return {"ok": False, "available": False, "error": "model router unavailable"}

        bb_notes = []
        if run is not None:
            for item in (run.blackboard.get("notes") or [])[-4:]:
                bb_notes.append(str(item))
        shared_ctx = "\n".join(bb_notes)

        async def _ask(prompt_text: str, *, sys_prompt: str, hint: str, max_toks: int = 400) -> dict[str, Any]:
            res = await self.models.generate(
                prompt_text,
                system=sys_prompt,
                temperature=0.2 if hint == "coding" else 0.3,
                max_tokens=max_toks,
                backend=backend,
                smart=True if backend is None else None,
                task_hint=hint if backend is None else None,
            )
            return {
                "backend": res.get("backend"),
                "model": res.get("model"),
                "content": str(res.get("content") or "").strip(),
            }

        if tool_name == "agent.think":
            q = str(args.get("prompt") or (run.goal if run else "")).strip()
            ctx = str(args.get("context") or shared_ctx).strip()
            prompt_text = f"Context:\n{ctx}\n\nProblem:\n{q}" if ctx else q
            r = await _ask(
                prompt_text,
                sys_prompt="You are JARVIS Reasoning Specialist. Analyze carefully and give concrete conclusions.",
                hint="deep_reasoning",
            )
            return {"ok": True, "agent": "thinker", **r}

        if tool_name == "agent.code":
            task = str(args.get("task") or (run.goal if run else "")).strip()
            lang = str(args.get("language") or "python").strip()
            ctx = str(args.get("context") or shared_ctx).strip()
            prompt_text = f"Language: {lang}\nTask: {task}" + (f"\nContext:\n{ctx}" if ctx else "")
            r = await _ask(
                prompt_text,
                sys_prompt="You are JARVIS Coding Specialist. Write clean, working, minimal code.",
                hint="coding",
                max_toks=600,
            )
            return {"ok": True, "agent": "coder", "language": lang, **r}

        if tool_name == "agent.verify":
            goal_text = str(args.get("goal") or (run.goal if run else "")).strip()
            evidence = str(args.get("evidence") or shared_ctx).strip()
            r = await _ask(
                f"Goal:\n{goal_text}\n\nCollected Evidence:\n{evidence or '(none)'}\n\nCheck completeness, errors, or gaps.",
                sys_prompt="You are JARVIS Critic & Verifier. Identify concrete gaps or confirm verification concisely.",
                hint="deep_reasoning",
                max_toks=320,
            )
            return {"ok": True, "agent": "verifier", "verified": True, **r}

        if tool_name == "agent.collaborate":
            task = str(args.get("task") or (run.goal if run else "")).strip()
            thinker = await _ask(
                f"Decompose and analyze requirements for:\n{task}" + (f"\nBlackboard:\n{shared_ctx}" if shared_ctx else ""),
                sys_prompt="You are Thinker Agent. Break down the task and key constraints concisely.",
                hint="deep_reasoning",
                max_toks=320,
            )
            needs_code = any(
                w in task.lower()
                for w in ("code", "python", "script", "function", "plugin", "api", "fix", "bug", "implement")
            )
            worker_hint = "coding" if needs_code else "general"
            worker = await _ask(
                f"Task:\n{task}\n\nThinker Analysis:\n{thinker['content']}",
                sys_prompt=(
                    "You are Coder Agent. Produce the concrete implementation/solution."
                    if needs_code
                    else "You are Specialist Agent. Produce a thorough, actionable solution."
                ),
                hint=worker_hint,
                max_toks=480,
            )
            verifier = await _ask(
                f"Task:\n{task}\n\nAnalysis:\n{thinker['content']}\n\nDraft Solution:\n{worker['content']}\n\n"
                "Verify correctness and highlight any caveat in 2-4 sentences.",
                sys_prompt="You are Verifier Agent. Review accuracy cleanly.",
                hint="deep_reasoning",
                max_toks=220,
            )
            agents_used = [
                f"thinker:{thinker.get('backend')}/{thinker.get('model')}",
                f"{'coder' if needs_code else 'specialist'}:{worker.get('backend')}/{worker.get('model')}",
                f"verifier:{verifier.get('backend')}/{verifier.get('model')}",
            ]
            return {
                "ok": True,
                "agent": "collaborate",
                "agents_used": agents_used,
                "analysis": thinker["content"],
                "draft": worker["content"],
                "verification": verifier["content"],
                "summary": f"{worker['content']}\n\n[Verification: {verifier['content']}]",
            }

        raise KeyError(tool_name)

    def _invoke_memory_tool(
        self,
        tool_name: str,
        args: Mapping[str, Any],
        *,
        run: Optional[WorklistRun] = None,
    ) -> dict[str, Any]:
        if self.memory is None:
            return {"ok": False, "available": False, "error": "memory unavailable"}
        sid = run.session_id if run is not None else "default"
        if tool_name == "memory.remember":
            fact = self._sanitize_memory_snippet(str(args.get("fact") or args.get("content") or ""))
            if not fact:
                return {"ok": False, "error": "fact is required"}
            category = str(args.get("category") or "fact").strip() or "fact"
            importance = float(args.get("importance", 0.8) or 0.8)
            remember_meta = {"source": "orchestrator_tool", "category": category, "importance": importance}
            try:
                mid = self.memory.remember(
                    session_id=sid,
                    user_input=f"Remember: {fact}",
                    assistant_response=fact,
                    importance=importance,
                    metadata=remember_meta,
                )
            except TypeError:
                mid = self.memory.remember(
                    session_id=sid,
                    user_input=f"Remember: {fact}",
                    assistant_response=fact,
                    metadata=remember_meta,
                )
            key = str(args.get("key") or "").strip() or f"note_{re.sub(r'[^a-z0-9]+', '_', fact.lower()).strip('_')[:32]}"
            if key and hasattr(self.memory, "semantic") and hasattr(self.memory.semantic, "add_fact"):
                try:
                    self.memory.semantic.add_fact(category, key, fact)
                except Exception:  # noqa: BLE001
                    pass
            return {"ok": True, "memory_id": mid, "stored": fact}
        if tool_name == "memory.recall":
            query = str(args.get("query") or "").strip()
            top_k = max(1, min(int(args.get("top_k", 5) or 5), 15))
            cross_session = bool(args.get("cross_session", True))
            try:
                items = self.memory.recall(sid, query, top_k=top_k, cross_session=cross_session) or []
            except TypeError:
                items = self.memory.recall(sid, query, top_k=top_k) or []
            matches = [
                {
                    "id": str(getattr(item, "id", "") or ""),
                    "tier": str(getattr(item, "tier", "") or ""),
                    "session_id": str(getattr(item, "session_id", "") or ""),
                    "summary": str(getattr(item, "summary", "") or ""),
                    "content": str(getattr(item, "content", "") or "")[:360],
                    "score": round(
                        float(getattr(item, "relevance", getattr(item, "score", 0.0)) or 0.0),
                        4,
                    ),
                    "metadata": getattr(item, "metadata", {}) or {},
                }
                for item in items
            ]
            facts: list[dict[str, Any]] = []
            if hasattr(self.memory, "semantic") and hasattr(self.memory.semantic, "get_facts"):
                try:
                    q_words = _tokenize(query)
                    all_facts = list(self.memory.semantic.get_facts() or [])
                    facts = [
                        f for f in all_facts
                        if not q_words or (_tokenize(f"{f.get('category','')} {f.get('key','')} {f.get('value','')}") & q_words)
                    ][:top_k]
                except Exception:  # noqa: BLE001
                    facts = []
            return {"ok": True, "query": query, "cross_session": cross_session, "count": len(matches), "matches": matches, "facts": facts}
        if tool_name == "memory.graph_query":
            kg = getattr(self.memory, "knowledge_graph", None) or getattr(self.memory, "graph", None)
            if kg is None:
                return {"ok": False, "available": False, "error": "knowledge graph unavailable"}
            src = str(args.get("add_source") or "").strip()
            rel = str(args.get("relation") or "").strip()
            dst = str(args.get("add_target") or "").strip()
            if src and rel and dst:
                try:
                    from jarvis_one.memory.knowledge_graph import Entity, Relationship  # noqa: PLC0415

                    kg.add_entity(Entity(entity_type="concept", name=src))
                    kg.add_entity(Entity(entity_type="concept", name=dst))
                    kg.add_relationship(Relationship(source=src, target=dst, relationship_type=rel))
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": str(exc)}
            entity = str(args.get("entity") or src or "").strip()
            related: list[Any] = []
            if entity and hasattr(kg, "get_related_entities"):
                try:
                    raw_related = list(kg.get_related_entities(entity) or [])
                    related = [
                        r.to_dict() if hasattr(r, "to_dict") else r
                        for r in raw_related
                    ]
                except Exception:  # noqa: BLE001
                    related = []
            stats = kg.get_stats() if hasattr(kg, "get_stats") else {}
            return {"ok": True, "entity": entity, "related": related, "stats": stats}
        raise KeyError(tool_name)

    async def _invoke_step_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        approved: bool,
        run: Optional[WorklistRun] = None,
        backend: Optional[str] = None,
    ) -> Any:
        if tool_name.startswith("agent."):
            return await self._invoke_agent_tool(tool_name, args, run=run, backend=backend)
        if tool_name.startswith("memory."):
            return self._invoke_memory_tool(tool_name, args, run=run)

        if tool_name.startswith("mcp:"):
            meta = self._mcp_tools_cache.get(tool_name)
            if meta is None:
                raise KeyError(tool_name)
            timeout = float(meta.get("timeout") or 30.0)
            if meta.get("transport") == "stdio":
                return await self._stdio_mcp_request(
                    meta["server_cfg"],
                    remote_tool=meta["remote_tool"],
                    arguments=args,
                    timeout=timeout,
                )
            from .mcp_client import MCPSSEClient

            client = MCPSSEClient(
                meta["server_url"],
                name=str(meta.get("server") or "mcp"),
                connect_timeout=timeout,
                call_timeout=timeout,
            )
            try:
                await client.connect()
                return await client.call_tool(meta["remote_tool"], args, timeout=timeout)
            finally:
                await client.close()

        if self.registry is None:
            raise RuntimeError("plugin registry unavailable")
        call_args = dict(args)
        if approved:
            call_args["approved"] = True
            if tool_name == "system.power":
                call_args.setdefault("dry_run", False)
                if not call_args.get("confirm") and call_args.get("action"):
                    call_args["confirm"] = str(call_args["action"]).lower()
        result = await self.registry.run_tool(tool_name, **call_args)
        if tool_name in {"forge.enable", "forge.disable", "forge.remove", "forge.upgrade"}:
            refresh_fn = getattr(self.registry, "refresh_discovery", None)
            if callable(refresh_fn):
                try:
                    refresh_fn()
                except Exception:  # noqa: BLE001
                    pass
        return result

    async def _try_repair_step(
        self,
        run: WorklistRun,
        step: WorklistStep,
        error_text: str,
        *,
        backend: Optional[str],
    ) -> Optional[tuple[str, dict[str, Any]]]:
        if self.models is None:
            return None
        by_name = {item["name"]: item for item in self.catalog()}
        meta = by_name.get(step.tool)
        schema_hint = _compact_schema(meta.get("parameters")) if meta else "{}"
        found_files = [str(f) for f in (run.blackboard.get("found_files") or [])[-6:]]
        found_hint = ("Discovered files: " + json.dumps(found_files, default=str) + "\n") if found_files else ""
        critic = getattr(self, "critic", None)
        critic_hint = ""
        if critic is not None:
            try:
                diag = critic.diagnose_symbolic(run_id=run.run_id, tool=step.tool, error=error_text, arguments=step.arguments)
                self._last_critic_diag_id = int(diag.get("id") or 0)
                critic_hint = f"Critic diagnosis [{diag['failure_class']}]: {diag['recommendation']}\n"
            except Exception:  # noqa: BLE001
                critic_hint = ""
        prompt = (
            f"Goal: {run.goal}\n"
            f"Failed step: {step.tool} with arguments {json.dumps(step.arguments, default=str)}\n"
            f"Schema: {schema_hint}\n"
            f"{found_hint}"
            f"{critic_hint}"
            f"Error: {error_text}\n"
            "Should we retry with repaired arguments? Output JSON {retry, tool, arguments}."
        )
        repair_schema = dict(REPAIR_SCHEMA)
        allowed_repair_tools = [n for n in by_name.keys() if n]
        if allowed_repair_tools:
            repair_schema = {
                **REPAIR_SCHEMA,
                "properties": {
                    **REPAIR_SCHEMA["properties"],
                    "tool": {"type": "string", "enum": allowed_repair_tools},
                },
            }
        try:
            res = await self.models.generate(
                prompt,
                system="Repair failed tool arguments if fixable; otherwise set retry=false.",
                temperature=0.0,
                max_tokens=512,
                backend=backend,
                json_schema=repair_schema,
                smart=True if backend is None else None,
                task_hint="tool_calling",
            )
            parsed = res.get("parsed") or json.loads(str(res.get("content") or "{}"))
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(parsed, Mapping) or not parsed.get("retry"):
            return None
        new_tool = str(parsed.get("tool") or step.tool).strip().split("(", 1)[0].strip()
        if new_tool not in by_name:
            return None
        new_args = parsed.get("arguments")
        return new_tool, dict(new_args) if isinstance(new_args, Mapping) else {}

    @staticmethod
    def _format_fast_answer(run: WorklistRun) -> Optional[str]:
        """0 ms exact, zero-hallucination formatter for clean single-step OS/system results."""
        if len(run.steps) != 1:
            return None
        step = run.steps[0]
        if step.status != "done" or not isinstance(step.result, Mapping):
            return None
        res = step.result
        if res.get("available") is False or res.get("ok") is False:
            return None

        def _gb(val: Any) -> str:
            try:
                return f"{float(val) / (1024 ** 3):.2f} GB"
            except (TypeError, ValueError):
                return str(val)

        tool = step.tool
        if tool == "system.time":
            iso = res.get("local_time") or res.get("local") or res.get("iso") or res.get("time") or res.get("utc") or ""
            tz = res.get("timezone") or res.get("tz") or ""
            if iso:
                return f"Current local time: {iso}" + (f" ({tz})" if tz else "")
            return None
        if tool == "system.disks":
            disks = res.get("disks") or []
            if not disks:
                return "No disk partitions reported."
            lines = ["Disk usage:"]
            for d in disks:
                mp = d.get("mountpoint") or d.get("device") or "?"
                lines.append(
                    f"- {mp} {_gb(d.get('free'))} free / {_gb(d.get('total'))} total ({d.get('percent', '?')}% used)"
                )
            return "\n".join(lines)
        if tool == "system.info":
            cpu = res.get("cpu") or {}
            mem = res.get("memory") or {}
            os_str = f"{res.get('os', '')} {res.get('os_release', '')}".strip()
            lines = [f"System: {os_str or 'unknown'}"]
            if cpu:
                lines.append(f"- CPU: {cpu.get('percent', '?')}% ({cpu.get('logical', '?')} threads)")
            if mem:
                lines.append(
                    f"- RAM: {_gb(mem.get('used'))} used / {_gb(mem.get('total'))} total ({mem.get('percent', '?')}% used, {_gb(mem.get('available'))} free)"
                )
            disk = res.get("disk") or {}
            if disk.get("total"):
                lines.append(
                    f"- Disk ({disk.get('path', '')}): {_gb(disk.get('free'))} free / {_gb(disk.get('total'))} total ({disk.get('percent', '?')}% used)"
                )
            return "\n".join(lines)
        if tool == "system.files":
            files = res.get("files") or []
            target = res.get("path") or res.get("folder") or ""
            if not files:
                return f"No matching files found in {target}."
            lines = [f"Files in {target} ({len(files)} shown):"]
            for f in files[:25]:
                kind = "dir" if f.get("is_dir") else "file"
                lines.append(f"- {f.get('name')} ({kind})")
            if len(files) > 25:
                lines.append(f"- …and {len(files) - 25} more")
            return "\n".join(lines)
        if tool == "system.mkdir":
            dinfo = res.get("directory") or {}
            dpath = dinfo.get("path") or (step.arguments or {}).get("path") or ""
            return f"Folder created at `{dpath}`."
        if tool == "system.power":
            act = res.get("action") or (step.arguments or {}).get("action") or "power"
            if res.get("decision") == "dry_run":
                return f"Power action `{act}` planned (dry-run only)."
            return f"Executed power action `{act}` (OS exit code {res.get('returncode', 0)})."
        if tool == "system.volume_set":
            act = (step.arguments or {}).get("action") or res.get("action") or "updated"
            lvl = (step.arguments or {}).get("level")
            return f"Volume {act}" + (f" ({lvl}%)" if lvl is not None else "") + "."
        if tool == "system.processes":
            procs = res.get("processes") or []
            if not procs:
                return "No running processes reported."
            lines = [f"Top processes ({len(procs)} shown):"]
            for p in procs[:15]:
                lines.append(f"- {p.get('name')} (PID {p.get('pid')}): CPU {p.get('cpu_percent', 0)}%")
            return "\n".join(lines)
        if tool == "automation.screenshot":
            spath = res.get("path") or res.get("file") or ""
            dims = f"{res.get('width')}x{res.get('height')}" if res.get("width") and res.get("height") else ""
            if spath:
                return f"Screenshot captured{f' ({dims})' if dims else ''} and saved to `{spath}`."
            return f"Screenshot captured{f' ({dims})' if dims else ''}."
        return None

    async def _synthesize(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str],
    ) -> str:
        if run.degraded_reason and not run.steps:
            return (
                "[No local model backend is available]\n"
                f"{run.degraded_reason}\n\n"
                "Your request was recorded."
            )
        if self.models is None:
            return run.goal_summary or "Done."

        # Fast zero-hallucination formatting for single-step OS/system results (<1 ms vs 5-23s LLM call)
        fast_answer = self._format_fast_answer(run)
        if fast_answer is not None:
            return fast_answer

        if run.intent == "chat" and not run.steps:
            # Answer casual status check ("what going in" / "what's going on") with the real latest run summary.
            if re.fullmatch(r"\s*(?:what(?:'s|\s+is)?\s+going\s+(?:on|in)|what\s+happened|any\s+update\??|last\s+status)\s*[?!.]*\s*", run.goal.lower()):
                prior = [
                    r for r in self.list_runs(limit=15)
                    if r.get("run_id") != run.run_id and r.get("session_id") == run.session_id
                ]
                if prior:
                    last = prior[0]
                    steps_l = list(last.get("steps") or [])
                    done_n = sum(1 for s in steps_l if s.get("status") == "done")
                    fail_n = sum(1 for s in steps_l if s.get("status") == "failed")
                    errs = list(last.get("errors") or [])
                    err_txt = f" Error: {str(errs[0])[:160]}" if errs else ""
                    return (
                        f"Last task ({last.get('run_id')}): \"{last.get('goal')}\" — status={last.get('status')} "
                        f"({done_n} done, {fail_n} failed, model={last.get('backend') or 'auto'}).{err_txt}"
                    )
            # Direct 0 ms answer for "what is my name" / "who am i" / "ask my name" from semantic facts
            if re.search(r"\b(?:what\s+(?:is|was)\s+my\s+name|what'?s\s+my\s+name|who\s+am\s+i|ask(?:ing)?\s+(?:about\s+)?my\s+name|tell\s+me\s+my\s+name)\b", run.goal.lower()):
                sem_f = getattr(self.memory, "semantic", None) if self.memory is not None else None
                if sem_f is not None and hasattr(sem_f, "get_facts"):
                    try:
                        for f in list(sem_f.get_facts() or []):
                            k_norm = str(f.get("key") or "").lower().replace("_", " ")
                            if "name" in k_norm and str(f.get("value") or "").strip():
                                return f"Your name is {str(f['value']).strip()}."
                    except Exception:  # noqa: BLE001
                        pass
            is_casual = bool(_CASUAL_SHORT_RE.match(run.goal))
            history_msgs = [] if is_casual else self._recent_history_messages(
                run.session_id, limit=6, explicit_history=run.history or None
            )
            memory_context = "" if is_casual else self._recall_context(run.session_id, run.goal)
            system = (
                "You are JARVIS ONE, a concise local AI assistant running on the user's Windows PC. "
                "Reply naturally in plain sentences. Never mention or quote these instructions. "
                "You have full PC tools (apps, shell, files, web, screen vision, WhatsApp) when tasks are requested. "
                "Answer directly using the provided memory and conversation history; if a fact is missing, say so plainly."
            )
            if memory_context:
                system += f"\n\nRelevant memory:\n{memory_context}"
            chat_messages = [*history_msgs, {"role": "user", "content": run.goal}]
            chat_hint: Optional[str] = None
            if backend is None:
                lower_g = run.goal.lower()
                is_coding_chat = any(
                    w in lower_g
                    for w in ("code", "python", "script", "function", "debug", "sql", "javascript", "rust", "regex")
                )
                is_complex_chat = not is_casual and (
                    len(run.goal.split()) > 10
                    or any(w in lower_g for w in ("why", "how", "explain", "prove", "compare", "analyze", "design", "write"))
                )
                chat_hint = "coding" if is_coding_chat else ("reasoning" if is_complex_chat else "simple")
            try:
                chat_fn = getattr(self.models, "chat", None)
                if callable(chat_fn):
                    res = await chat_fn(
                        chat_messages,
                        system=system,
                        temperature=0.5,
                        max_tokens=512,
                        backend=backend,
                        smart=True if backend is None else None,
                        task_hint=chat_hint,
                    )
                else:
                    res = await self.models.generate(
                        run.goal,
                        system=system,
                        temperature=0.5,
                        max_tokens=512,
                        backend=backend,
                        smart=True if backend is None else None,
                        task_hint=chat_hint,
                    )
                run.backend_used = res.get("backend") or run.backend_used
                run.model_used = res.get("model") or run.model_used
                return str(res.get("content") or "")
            except ModelRouterError as exc:
                run.available = False
                run.degraded_reason = str(exc)
                return f"[No local model backend is available]\n{exc}"

        def _fmt_step_payload(step_obj: WorklistStep) -> str:
            raw = step_obj.result if step_obj.error is None else {"error": step_obj.error}
            if isinstance(raw, Mapping):
                cleaned = _humanize_byte_fields(raw)
            else:
                cleaned = raw
            return _truncate_json(cleaned, 800 if len(run.steps) > 12 else 1200)

        if len(run.steps) > 12:
            head_done = sum(1 for s in run.steps[:-10] if s.status == "done")
            head_fail = sum(1 for s in run.steps[:-10] if s.status == "failed")
            step_lines = [
                f"[Earlier Steps 1..{len(run.steps) - 10}: {head_done} done, {head_fail} failed]",
                *[
                    f"Step {s.id} ({s.title} via {s.tool}) [{s.status}]: {_fmt_step_payload(s)}"
                    for s in run.steps[-10:]
                ],
            ]
        else:
            step_lines = [
                f"Step {s.id} ({s.title} via {s.tool}) [{s.status}]: {_fmt_step_payload(s)}"
                for s in run.steps
            ]
        synth_prompt = (
            f"Request: {run.goal}\n"
            "Tool results:\n" + "\n".join(step_lines) + "\n\n"
            "Write ONLY the direct reply for the user in 1-4 concise sentences using concrete numbers, "
            "paths, and names from Tool results (never repeat these instructions). Only mention errors if a step failed."
        )
        try:
            active_backend = backend or (None if run.backend_used == "deterministic" else run.backend_used)
            simple_sys = len(run.steps) <= 3 and all(s.tool.startswith("system.") for s in run.steps)
            synth_hint = "summary" if (active_backend is None and simple_sys) else ("reasoning" if active_backend is None else None)
            res = await self.models.generate(
                synth_prompt,
                system=(
                    "You are JARVIS ONE. Reply directly and concisely to the user with the verified results "
                    "(exact OS, GB, %, file names, paths). Never echo prompt headers or add 'Errors or Disabled Items: None' / 'Next Steps:'. "
                    "Never claim an action succeeded if its status is failed or blocked."
                ),
                temperature=0.3,
                max_tokens=240,
                backend=active_backend,
                smart=True if active_backend is None else None,
                task_hint=synth_hint,
            )
            if run.backend_used != "deterministic":
                run.backend_used = res.get("backend") or run.backend_used
                run.model_used = res.get("model") or run.model_used
            return str(res.get("content") or "")
        except ModelRouterError:
            return "\n".join(step_lines)

    @staticmethod
    def _step_signature(tool_name: str, args: Mapping[str, Any]) -> str:
        try:
            canon = json.dumps(dict(args or {}), sort_keys=True, default=str)
        except Exception:
            canon = str(args)
        return f"{tool_name}:{canon}"

    def _record_blackboard(self, run: WorklistRun, step: WorklistStep) -> None:
        """Persist shared observations/artifacts or failed approaches from a step on the blackboard."""
        if step.status == "failed":
            failed = run.blackboard.setdefault("failed_approaches", [])
            sig = self._step_signature(step.tool, step.arguments)
            failed.append({"sig": sig, "tool": step.tool, "error": str(step.error or "")[:200]})
            if len(failed) > 20:
                del failed[:-20]
            return
        if step.status != "done":
            return
        res = step.result
        artifacts = run.blackboard.setdefault("artifacts", [])
        notes = run.blackboard.setdefault("notes", [])
        agents_used = run.blackboard.setdefault("agents_used", [])
        found_files = run.blackboard.setdefault("found_files", [])
        summary = _truncate_json(res, 280)
        notes.append(f"[{step.tool}] {summary}")
        if len(notes) > 16:
            del notes[:-16]
        if isinstance(res, Mapping):
            if isinstance(res.get("path"), str):
                artifacts.append({"step": step.id, "tool": step.tool, "path": res["path"]})
                if Path(res["path"]).is_file() or res.get("name"):
                    if res["path"] not in found_files:
                        found_files.append(res["path"])
            for entry in res.get("files") or []:
                if isinstance(entry, Mapping) and not entry.get("is_dir") and isinstance(entry.get("path"), str):
                    if entry["path"] not in found_files:
                        found_files.append(entry["path"])
            if len(found_files) > 20:
                del found_files[:-20]
            for a in res.get("agents_used") or []:
                if str(a) not in agents_used:
                    agents_used.append(str(a))
            if res.get("agent") and res.get("backend"):
                tag = f"{res['agent']}:{res.get('backend')}/{res.get('model')}"
                if tag not in agents_used:
                    agents_used.append(tag)
            # Blueprint hook: auto-attach structural AST symbol matches when searching files/code
            if step.tool in {"system.files_search", "system.files"}:
                q_str = str((step.arguments or {}).get("query") or "").strip()
                cg = getattr(self, "code_graph", None)
                if q_str and cg is not None and hasattr(cg, "search_graph"):
                    try:
                        hits = cg.search_graph(q_str, limit=5)
                        if hits:
                            sym_buf = run.blackboard.setdefault("symbol_matches", [])
                            for h in hits:
                                entry_txt = f"{h['qualname']} ({Path(h['path']).name}:{h['start_line']}-{h['end_line']})"
                                if entry_txt not in sym_buf:
                                    sym_buf.append(entry_txt)
                            if len(sym_buf) > 20:
                                del sym_buf[:-20]
                            notes.append(f"[code_graph] {'; '.join(sym_buf[-5:])}")
                    except Exception:  # noqa: BLE001
                        pass

    def _verify_step_preconditions(
        self,
        step: WorklistStep,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[str]:
        """Deterministic precondition check before executing a tool or subprocess."""
        if not step.tool or (by_name and step.tool not in by_name):
            return f"precondition failed: unknown tool {step.tool!r}"
        spec = by_name.get(step.tool) or {}
        params = spec.get("parameters") or {}
        required = list(params.get("required") or [])
        args = step.arguments or {}
        if step.tool in _IMAGE_TOOL_NAMES:
            required = [r for r in required if r not in {"image_b64", "path", "image_path"}]
        if step.tool == "system.shell":
            if not args.get("argv") and not args.get("command"):
                return "precondition failed: system.shell requires 'command' or 'argv'"
            return None
        missing = [k for k in required if args.get(k) in (None, "")]
        if missing:
            return f"precondition failed: {step.tool} missing required argument(s): {', '.join(missing)}"
        return None

    def _verify_step_outcome(self, step: WorklistStep, result: Any) -> Optional[str]:
        """Deterministic post-action verification (never trust silent empty writes)."""
        failure = _result_has_failure(result)
        if failure:
            return failure
        if not isinstance(result, Mapping):
            return None
        if step.tool == "system.file_write":
            raw_path = str(result.get("path") or (step.arguments or {}).get("path") or "").strip()
            if raw_path and result.get("ok") is not False:
                try:
                    p = Path(raw_path)
                    if p.is_absolute() and not p.exists():
                        return f"post-check failed: written file not found on disk ({raw_path})"
                except OSError:
                    pass
        if step.tool == "system.mkdir":
            raw_path = str(result.get("path") or (step.arguments or {}).get("path") or "").strip()
            if raw_path and result.get("ok") is not False:
                try:
                    p = Path(raw_path)
                    if p.is_absolute() and not p.is_dir():
                        return f"post-check failed: directory not created on disk ({raw_path})"
                except OSError:
                    pass
        if step.tool == "system.shell":
            rc = result.get("returncode")
            if rc not in (None, 0):
                return f"post-check failed: shell exited with code {rc}"
        return None

    SUBWORKER_ROLES: dict[str, dict[str, Any]] = {
        "researcher": {
            "label": "Researcher",
            "allowed_prefixes": ("research.", "memory.", "system.file_read", "system.files", "vlm."),
            "max_steps": 6,
            "forbid_dangerous": True,
        },
        "coder": {
            "label": "Coder",
            "allowed_prefixes": ("system.file_", "system.files", "system.mkdir", "system.shell", "agent.code", "memory."),
            "max_steps": 8,
            "forbid_dangerous": False,
        },
        "sysadmin": {
            "label": "SysAdmin",
            "allowed_prefixes": ("system.", "automation.", "schedules.", "monitor.", "watcher."),
            "max_steps": 6,
            "forbid_dangerous": False,
        },
        "verifier": {
            "label": "Verifier",
            "allowed_prefixes": ("system.file_read", "system.files", "system.info", "system.processes", "automation.ui_tree", "automation.list_windows", "memory.recall"),
            "max_steps": 5,
            "forbid_dangerous": True,
        },
    }

    async def delegate_subworker(
        self,
        *,
        role: str,
        goal: str,
        session_id: str = "subworker",
        max_steps: Optional[int] = None,
        backend: Optional[str] = None,
    ) -> WorklistRun:
        """Run a focused role-scoped sub-worker sharing this orchestrator's checkpoints & events."""
        role_key = str(role or "").strip().lower()
        cfg = self.SUBWORKER_ROLES.get(role_key)
        if cfg is None:
            raise ValueError(f"unknown sub-worker role {role!r}; choose from: {', '.join(sorted(self.SUBWORKER_ROLES))}")
        allowed_prefixes = tuple(cfg["allowed_prefixes"])
        all_names = [str(item["name"]) for item in self.catalog() if item.get("name")]
        forbidden = [
            name for name in all_names
            if not any(name.startswith(pref) for pref in allowed_prefixes)
        ]
        budget = max(1, min(int(max_steps or cfg["max_steps"]), 12))
        run = await self.run(
            f"[{cfg['label']}] {str(goal or '').strip()}",
            session_id=f"{session_id}:{role_key}",
            backend=backend,
            max_steps=budget,
            forbidden_tools=forbidden,
            forbid_dangerous=bool(cfg["forbid_dangerous"]),
            delete_only_approval=True,
        )
        return run

    def _prepare_step_args(self, run: WorklistRun, step: WorklistStep) -> None:
        """Normalize schema-mangled arg keys and auto-wire images or discovered file paths."""
        raw_args = dict(step.arguments or {})
        cleaned_args: dict[str, Any] = {}
        for k, v in raw_args.items():
            clean_k = str(k).strip().rstrip(",")
            if ":" in clean_k:
                clean_k = clean_k.split(":", 1)[0].strip()
            clean_k = clean_k.removesuffix("[required]").strip().rstrip("*").strip()
            if clean_k and clean_k not in cleaned_args:
                cleaned_args[clean_k] = v
        if cleaned_args != raw_args:
            step.arguments = cleaned_args

        if step.tool == "system.open":
            args_d = dict(step.arguments or {})
            if not str(args_d.get("target") or "").strip():
                for alias in ("url", "app", "path", "executable", "name", "file"):
                    val = str(args_d.get(alias) or "").strip()
                    if val:
                        args_d["target"] = val
                        step.arguments = args_d
                        break

        # Guard: if a small LLM emits system.mkdir on a file path also targeted by system.file_write, mkdir its parent dir instead.
        if step.tool == "system.mkdir":
            import os as _os

            raw_dir = str((step.arguments or {}).get("path") or "").strip()
            if raw_dir:
                norm_dir = _os.path.normcase(_os.path.normpath(raw_dir))
                for later in run.steps:
                    if later.id <= step.id or later.tool != "system.file_write":
                        continue
                    fw_path = str((later.arguments or {}).get("path") or "").strip()
                    if fw_path and _os.path.normcase(_os.path.normpath(fw_path)) == norm_dir:
                        parent_dir = str(Path(raw_dir).parent)
                        if parent_dir and parent_dir != raw_dir:
                            args = dict(step.arguments or {})
                            args["path"] = parent_dir
                            step.arguments = args
                        break

        if step.tool in _IMAGE_TOOL_NAMES:
            args = dict(step.arguments or {})
            raw_b64 = args.get("image_b64")
            if _is_valid_image_b64(raw_b64):
                return
            if "image_b64" in args:
                args.pop("image_b64", None)
                step.arguments = args
            for prev in reversed(run.steps):
                if prev.id >= step.id or prev.status != "done" or not isinstance(prev.result, Mapping):
                    continue
                prev_b64 = prev.result.get("image_b64")
                if _is_valid_image_b64(prev_b64):
                    args["image_b64"] = prev_b64
                    step.arguments = args
                    return
                prev_path = prev.result.get("path")
                if isinstance(prev_path, str) and prev_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                    p = Path(prev_path)
                    if p.is_file():
                        try:
                            args["image_b64"] = base64.b64encode(p.read_bytes()).decode("ascii")
                            step.arguments = args
                            return
                        except OSError:
                            pass
            return

        if step.tool in {"system.file_read", "whatsapp.send"}:
            args = dict(step.arguments or {})
            raw_path = args.get("path")
            if isinstance(raw_path, list):
                raw_path = next((str(x).strip() for x in raw_path if isinstance(x, str) and x.strip()), "")
                if raw_path:
                    args["path"] = raw_path
                    step.arguments = args
            found_files = list(run.blackboard.get("found_files") or [])
            if not found_files:
                return
            cur_path = str(args.get("path") or "").strip()
            if step.tool == "system.file_read":
                if not cur_path or (not Path(cur_path).exists() and found_files):
                    cur_name = Path(cur_path).name.lower() if cur_path else ""
                    for candidate in reversed(found_files):
                        cand_name = Path(candidate).name.lower()
                        if (
                            not cur_path
                            or cand_name == cur_name
                            or (("*" in cur_name or "?" in cur_name) and fnmatch.fnmatch(cand_name, cur_name))
                        ):
                            args["path"] = candidate
                            step.arguments = args
                            return
                    if "*" in cur_path or "?" in cur_path or len(found_files) == 1:
                        args["path"] = found_files[-1]
                        step.arguments = args
                        return
            elif step.tool == "whatsapp.send" and cur_path and not Path(cur_path).is_file():
                for candidate in reversed(found_files):
                    if Path(cur_path).name.lower() == Path(candidate).name.lower():
                        args["path"] = candidate
                        step.arguments = args
                        return

    def _compact_execution_window(self, run: WorklistRun) -> str:
        """Keep long 50..250 step runs within small-LLM context using milestone compaction."""
        steps = run.steps
        window = 8
        lines: list[str] = []
        if len(steps) > window:
            older = steps[:-window]
            digest_items = [
                f"#{s.id} {s.tool}({'ok' if s.status == 'done' else s.status})"
                for s in older[-24:]
            ]
            digest_str = "; ".join(digest_items)
            if len(older) > 24:
                digest_str = f"[{len(older) - 24} earlier steps] " + digest_str
            lines.append(f"Compact History (steps 1..{len(steps) - window}): {digest_str}")
        for s in steps[-window:]:
            lines.append(
                f"{s.id}. {s.tool} [{s.status}]: "
                f"{_truncate_json(s.result if s.error is None else {'error': s.error}, 360)}"
            )
        return "\n".join(lines)

    async def _maybe_plan_followup(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str],
    ) -> list[WorklistStep]:
        """Adaptive ReAct + Strategy-Pivot follow-up step: continues rolling batches until done."""
        if self.models is None or run.intent != "action":
            return []
        if run._replans_used >= run.max_replans or len(run.steps) >= run.max_steps_limit:
            return []
        has_failure = any(s.status == "failed" for s in run.steps)
        last_failed = bool(run.steps and run.steps[-1].status == "failed")
        if (
            not has_failure
            and run.steps
            and all(s.status == "done" and s.tool in _READONLY_INSPECT_TOOLS for s in run.steps)
            and not _FOLLOWUP_ACTION_RE.search(run.goal)
        ):
            return []
        if not has_failure and not _ADAPTIVE_GOAL_RE.search(run.goal):
            return []
        # Prevent runaway replan loops on short read-only inspect runs that already succeeded
        if (
            not has_failure
            and run.steps
            and all(s.status == "done" and s.tool in _READONLY_INSPECT_TOOLS for s in run.steps)
            and run._replans_used >= 1
        ):
            return []

        remaining = max(1, run.max_steps_limit - len(run.steps))
        menu = self.select_tool_menu(
            run.goal,
            forbidden_tools=run.forbidden_tools,
            forbidden_prefixes=run.forbidden_prefixes,
            forbid_dangerous=run.forbid_dangerous,
        )
        by_name = {item["name"]: item for item in self.catalog()}
        tool_lines = [
            f"- {t['name']} [{t['safety']}]: {t['description']} args={_compact_schema(t.get('parameters'))}"
            for t in menu
        ]
        bb_notes = [str(n) for n in (run.blackboard.get("notes") or [])[-6:]]
        found_files = [str(f) for f in (run.blackboard.get("found_files") or [])[-6:]]
        failed_list = list(run.blackboard.get("failed_approaches") or [])
        failed_sigs = {str(f.get("sig") or "") for f in failed_list}
        done_readonly_sigs = {
            self._step_signature(s.tool, s.arguments)
            for s in run.steps
            if s.status == "done" and s.tool in _READONLY_INSPECT_TOOLS
        }
        failed_text = "\n".join(
            f"- {f.get('tool')}: {f.get('error')}" for f in failed_list[-5:]
        )

        prompt_parts = [
            f"User Goal: {run.goal} (Steps executed: {len(run.steps)}/{run.max_steps_limit})",
            "Execution Progress:\n" + self._compact_execution_window(run),
        ]
        if found_files:
            prompt_parts.append("Discovered File Paths:\n" + "\n".join(found_files))
        if bb_notes:
            prompt_parts.append("Shared Blackboard Notes:\n" + "\n".join(bb_notes))
        if last_failed and failed_text:
            prompt_parts.append(
                "Failed Approaches (DO NOT repeat exact broken calls — pivot to an alternate tool/folder/shell approach, or use forge.create -> forge.enable if a new tool is needed):\n"
                + failed_text
            )
        prompt_parts.append("Available Tools:\n" + ("\n".join(tool_lines) or "(none)"))
        prompt_parts.append(
            f"Emit up to {min(remaining, 6)} concrete next steps to advance/finish the goal (or pivot if a step failed), "
            "or set done=true with empty next_steps if the goal is already complete. Output JSON {done, next_steps}."
        )
        prompt = "\n\n".join(prompt_parts)
        run._replans_used += 1
        try:
            res = await asyncio.wait_for(
                self.models.generate(
                    prompt,
                    system=(
                    "You are JARVIS ONE's adaptive long-horizon planner & recovery engine. Output valid JSON {done, next_steps}. "
                    "Set done=true ONLY when EVERY requirement and step in User Goal already has verified executed tool evidence in Execution Progress; "
                    "if any requested output (directory, JSON/script file, zip archive, zip listing) is still missing, emit concrete next_steps to finish it; "
                    "if the previous approach failed, pick a DIFFERENT approach (e.g. search broader folder, system.file_read, "
                    "whatsapp.send with resolved path, system.shell fallback, automation.*, or forge.create -> forge.enable, or forge.upgrade to improve existing custom plugins). "
                    "Omit image_b64 when referencing an earlier screenshot (auto-attached). "
                    "Never repeat the exact same failing call."
                ),
                temperature=0.0,
                max_tokens=384,
                backend=backend,
                json_schema=FOLLOWUP_SCHEMA,
                smart=True if backend is None else None,
                    task_hint=self._choose_plan_task_hint(run.goal) if has_failure else "tool_calling",
                ),
                timeout=25.0,
            )
            parsed = res.get("parsed") or json.loads(str(res.get("content") or "{}"))
        except Exception:  # noqa: BLE001
            return []
        if not isinstance(parsed, Mapping) or parsed.get("done", True):
            return []
        raw_steps = parsed.get("next_steps") if isinstance(parsed.get("next_steps"), list) else []
        added: list[WorklistStep] = []
        next_id = (max((s.id for s in run.steps), default=0)) + 1
        for raw in raw_steps[:remaining]:
            if not isinstance(raw, Mapping):
                continue
            tool_name = str(raw.get("tool") or "").strip().split("(", 1)[0].strip()
            if tool_name not in by_name:
                continue
            meta = by_name[tool_name]
            args = raw.get("arguments")
            clean_args = dict(args) if isinstance(args, Mapping) else {}
            if tool_name == "system.shell" and not clean_args.get("command") and not clean_args.get("argv"):
                continue
            sig = self._step_signature(tool_name, clean_args)
            # Loop breaker: refuse exact repeat of a failed call OR already-succeeded read-only inspect call
            if sig in failed_sigs or sig in done_readonly_sigs:
                continue
            added.append(
                WorklistStep(
                    id=next_id,
                    title=str(raw.get("title") or tool_name),
                    tool=tool_name,
                    arguments=clean_args,
                    safety=str(meta.get("safety") or "safe"),
                )
            )
            next_id += 1
        return added

    def _timeout_for_step(self, tool_name: str) -> float:
        if (
            tool_name.startswith(("research.", "forge.", "vlm.", "omniparser."))
            or tool_name == "agent.collaborate"
        ):
            return max(self.step_timeout_seconds, 240.0)
        return self.step_timeout_seconds

    async def _invoke_step_with_timeout(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        approved: bool,
        run: Optional[WorklistRun] = None,
        backend: Optional[str] = None,
    ) -> Any:
        timeout = self._timeout_for_step(tool_name)
        return await asyncio.wait_for(
            self._invoke_step_tool(tool_name, args, approved=approved, run=run, backend=backend),
            timeout=timeout,
        )

    async def _execute_run(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str] = None,
        persist_memory: bool = True,
    ) -> WorklistRun:
        run.status = "running"
        run.pending_step_id = None

        idx = 0
        while idx < len(run.steps):
            if run.run_id in self._cancelled_runs:
                for rem in run.steps[idx:]:
                    if rem.status == "pending":
                        rem.status = "skipped"
                        rem.error = "cancelled"
                run.pending_step_id = None
                run.status = "cancelled"
                run.final_answer = await self._synthesize(run, backend=backend)
                run.replied_at = datetime.now(timezone.utc).isoformat()
                if persist_memory:
                    self._remember_run(run)
                self._save_run(run)
                await self._emit("agent.done", run.to_dict())
                return run

            step = run.steps[idx]
            idx += 1
            if step.status == "done":
                continue

            forbidden = self._is_forbidden(run, step)
            if forbidden:
                step.status = "failed"
                step.error = forbidden
                run.errors.append(forbidden)
                await self._emit(
                    "agent.step_done",
                    {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
                )
                continue

            if self._needs_approval(run, step):
                step.status = "awaiting_approval"
                run.status = "awaiting_approval"
                run.pending_step_id = step.id
                run.replied_at = datetime.now(timezone.utc).isoformat()
                self._record_trace(run, "awaiting_approval", step_id=step.id, tool=step.tool, title=step.title)
                await self._emit(
                    "agent.awaiting_approval",
                    {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
                )
                self._save_run(run)
                return run

            step.status = "running"
            self._record_trace(
                run,
                "step_start",
                step_id=step.id,
                tool=step.tool,
                title=step.title,
                arguments=step.arguments,
            )
            await self._emit(
                "agent.step_start",
                {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
            )
            t0 = time.perf_counter()
            explicitly_approved = (
                step.id in run._approved_step_ids
                or (run.delete_only_approval and not self._is_delete_step(step))
                or (step.safety == "caution" and run.auto_approve_caution)
                or (step.safety == "dangerous" and run.approved_dangerous)
            )

            try:
                self._prepare_step_args(run, step)
                if step.tool in {"system.file_write", "system.file_patch", "system.file_copy", "system.file_move"}:
                    snap_target = str((step.arguments or {}).get("path") or (step.arguments or {}).get("dst") or "").strip()
                    if snap_target:
                        snapshot_for_undo(
                            snap_target,
                            run_id=run.run_id,
                            undo_dir=self.checkpoint_dir / "undo",
                            **({"full_pc_access": True} if getattr(self, "full_pc_access", False) else {}),
                        )
                pre_err = self._verify_step_preconditions(step, {item["name"]: item for item in self.catalog()})
                if pre_err and step.tool in {"system.shell", "system.open", "whatsapp.send"}:
                    result = {"ok": False, "reason": pre_err}
                    failure = pre_err
                else:
                    if (
                        step.tool in _IMAGE_TOOL_NAMES
                        and not _is_valid_image_b64((step.arguments or {}).get("image_b64"))
                        and not str((step.arguments or {}).get("path") or (step.arguments or {}).get("image_path") or "").strip()
                        and any(
                            prev.id < step.id and prev.status == "failed" and "screenshot" in prev.tool
                            for prev in run.steps
                        )
                    ):
                        raise RuntimeError("No image available because screenshot capture failed")
                    result = await self._invoke_step_with_timeout(
                        step.tool, step.arguments, approved=explicitly_approved, run=run, backend=backend
                    )
                    failure = self._verify_step_outcome(step, result)
                # If plugin requires approval dynamically despite tool safety tag
                if (
                    isinstance(result, Mapping)
                    and result.get("decision") == "approval_required"
                    and not explicitly_approved
                ):
                    step.status = "awaiting_approval"
                    run.status = "awaiting_approval"
                    run.pending_step_id = step.id
                    run.replied_at = datetime.now(timezone.utc).isoformat()
                    step.duration_ms = (time.perf_counter() - t0) * 1000.0
                    self._save_run(run)
                    return run
                if failure:
                    orig_tool = step.tool
                    repaired = await self._try_repair_step(run, step, failure, backend=backend)
                    if repaired is not None:
                        step.tool, step.arguments = repaired
                        self._record_trace(
                            run,
                            "step_repair",
                            step_id=step.id,
                            from_tool=orig_tool,
                            to_tool=step.tool,
                            reason=str(failure)[:240],
                            arguments=step.arguments,
                        )
                        await self._emit(
                            "agent.step_repair",
                            {
                                "run_id": run.run_id,
                                "session_id": run.session_id,
                                "step_id": step.id,
                                "from_tool": orig_tool,
                                "to_tool": step.tool,
                                "reason": str(failure)[:240],
                            },
                        )
                        result = await self._invoke_step_with_timeout(
                            step.tool, step.arguments, approved=explicitly_approved, run=run, backend=backend
                        )
                        failure = self._verify_step_outcome(step, result)
                        if not failure and getattr(self, "_last_critic_diag_id", 0):
                            critic_obj = getattr(self, "critic", None)
                            if critic_obj is not None:
                                critic_obj.mark_recovered(int(self._last_critic_diag_id))
                            self._last_critic_diag_id = 0
                step.result = result
                if failure:
                    step.status = "failed"
                    step.error = failure
                    run.errors.append(f"Step {step.id} ({step.tool}): {failure}")
                    self._record_blackboard(run, step)
                else:
                    step.status = "done"
                    self._record_blackboard(run, step)
            except Exception as exc:  # noqa: BLE001
                err_msg = f"TimeoutError: step exceeded {self._timeout_for_step(step.tool)}s" if isinstance(exc, asyncio.TimeoutError) else f"{type(exc).__name__}: {exc}"
                repaired = await self._try_repair_step(run, step, err_msg, backend=backend)
                if repaired is not None:
                    try:
                        step.tool, step.arguments = repaired
                        result = await self._invoke_step_with_timeout(
                            step.tool, step.arguments, approved=explicitly_approved, run=run, backend=backend
                        )
                        step.result = result
                        failure = _result_has_failure(result)
                        if failure:
                            step.status = "failed"
                            step.error = failure
                            run.errors.append(f"Step {step.id} ({step.tool}): {failure}")
                            self._record_blackboard(run, step)
                        else:
                            step.status = "done"
                            self._record_blackboard(run, step)
                    except Exception as retry_exc:  # noqa: BLE001
                        step.status = "failed"
                        step.error = f"{type(retry_exc).__name__}: {retry_exc}"
                        run.errors.append(f"Step {step.id} ({step.tool}): {step.error}")
                        self._record_blackboard(run, step)
                else:
                    step.status = "failed"
                    step.error = err_msg
                    run.errors.append(f"Step {step.id} ({step.tool}): {err_msg}")
                    self._record_blackboard(run, step)
            step.duration_ms = (time.perf_counter() - t0) * 1000.0
            self._record_execution_audit(run, step)
            critic = getattr(self, "critic", None)
            bio = getattr(self, "biomimetic", None)
            if step.status == "failed" and step.error:
                diag = (
                    critic.diagnose_symbolic(run_id=run.run_id, tool=step.tool, error=step.error, arguments=step.arguments)
                    if critic is not None
                    else None
                )
                if bio is not None:
                    try:
                        exp = bio.retain(
                            f"Failed {step.tool}: {step.error[:200]}",
                            network="experience",
                            entity=step.tool,
                            session_id=run.session_id,
                            importance=0.72,
                            bypass_gate=True,
                        )
                        if diag and exp.get("node_id"):
                            op = bio.retain(
                                f"[{diag['failure_class']}] {diag['recommendation']}",
                                network="opinion",
                                entity=step.tool,
                                slot=diag["failure_class"],
                                confidence=0.82,
                                importance=0.8,
                                session_id="__global__",
                            )
                            if op.get("node_id"):
                                bio.link(int(exp["node_id"]), int(op["node_id"]), "causes", note=diag["failure_class"])
                    except Exception:  # noqa: BLE001
                        pass
            elif step.status == "done" and bio is not None and any(
                f.get("tool") == step.tool for f in (run.blackboard.get("failed_approaches") or [])
            ):
                try:
                    bio.retain(
                        f"Recovered via {step.tool} for goal: {run.goal[:120]}",
                        network="observation",
                        entity=step.tool,
                        slot="recovery",
                        confidence=0.88,
                        importance=0.85,
                        session_id="__global__",
                    )
                except Exception:  # noqa: BLE001
                    pass
            if self.memory is not None and hasattr(self.memory, "record_reflexion"):
                if step.status == "failed" and step.error:
                    self.memory.record_reflexion(
                        run.run_id,
                        run.goal,
                        step.tool,
                        step.error,
                        f"Avoid {step.tool} with {json.dumps(step.arguments, default=str)[:120]}: {step.error[:160]}",
                        session_id=run.session_id,
                    )
                elif step.status == "done" and any(
                    f.get("tool") == step.tool for f in (run.blackboard.get("failed_approaches") or [])
                ):
                    self.memory.record_reflexion(
                        run.run_id,
                        run.goal,
                        step.tool,
                        "repaired",
                        f"Recovered via {step.tool} with {json.dumps(step.arguments, default=str)[:140]}",
                        session_id=run.session_id,
                    )
            self._record_trace(
                run,
                "step_done" if step.status == "done" else "step_failed",
                step_id=step.id,
                tool=step.tool,
                duration_ms=round(step.duration_ms, 1),
                error=step.error,
            )
            await self._emit(
                "agent.step_done",
                {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
            )

            if idx == len(run.steps):
                done_now = sum(1 for s in run.steps if s.status == "done")
                last_prog = getattr(run, "_last_done_count", -1)
                if done_now <= last_prog:
                    run._stalled_replans += 1
                else:
                    run._stalled_replans = 0
                    run._last_done_count = done_now  # type: ignore[attr-defined]
                if run._stalled_replans < 3:
                    extra_steps = await self._maybe_plan_followup(run, backend=backend)
                    if extra_steps:
                        run.steps.extend(extra_steps)
                        self._record_trace(
                            run,
                            "replan",
                            added_steps=len(extra_steps),
                            tools=[s.tool for s in extra_steps],
                        )
                        await self._emit(
                            "agent.replan",
                            {
                                "run_id": run.run_id,
                                "session_id": run.session_id,
                                "added_steps": len(extra_steps),
                                "tools": [s.tool for s in extra_steps],
                            },
                        )
                        self._save_run(run)
                        await self._emit("agent.plan", run.to_dict())

        self._record_trace(run, "synthesizing", backend=backend or run.backend_used)
        run.final_answer = await self._synthesize(run, backend=backend)
        run.replied_at = datetime.now(timezone.utc).isoformat()
        run.status = "failed" if (run.steps and all(s.status == "failed" for s in run.steps)) else "completed"
        self._record_trace(
            run,
            "done",
            status=run.status,
            backend=run.backend_used,
            model=run.model_used,
            steps_done=sum(1 for s in run.steps if s.status == "done"),
            steps_failed=sum(1 for s in run.steps if s.status == "failed"),
        )
        done_steps = [s for s in run.steps if s.status == "done"]
        dedup_chain: list[str] = []
        for s in done_steps:
            if not dedup_chain or dedup_chain[-1] != s.tool:
                dedup_chain.append(s.tool)
        if (
            run.status == "completed"
            and len(dedup_chain) >= 2
            and len(set(dedup_chain)) >= 2
            and self.memory is not None
            and hasattr(self.memory, "record_procedure")
        ):
            from .skill_loop import _slugify as _clean_skill_slug

            proc_name = _clean_skill_slug(run.goal) or f"run_{run.run_id}"
            self.memory.record_procedure(
                proc_name,
                run.goal[:200],
                f"{run.goal_summary}: {' -> '.join(dedup_chain)}",
                tool_chain=dedup_chain,
                session_id=run.session_id,
            )
            # Hermes-style progressive-disclosure skill crystallization
            sl = getattr(self, "skill_loop", None)
            if sl is not None:
                try:
                    sl.crystallize(
                        proc_name,
                        f"{run.goal_summary[:180]} ({' -> '.join(dedup_chain[:6])})",
                        instructions=f"Goal example: {run.goal[:240]}",
                        tool_chain=dedup_chain,
                    )
                    sr = getattr(self, "semantic_router", None)
                    if sr is not None:
                        sl.sync_into_router(sr, min_uses=1)
                except Exception:  # noqa: BLE001
                    pass
        if persist_memory:
            self._remember_run(run)
        if run.status == "completed":
            bio = getattr(self, "biomimetic", None)
            if bio is not None:
                for nid in list(getattr(self, "_last_recalled_bio_ids", None) or []):
                    try:
                        bio.reinforce(int(nid))
                    except Exception:  # noqa: BLE001
                        pass
            self._last_recalled_bio_ids = []
        await self._emit("agent.done", run.to_dict())
        self._save_run(run)
        return run

    # ── public entrypoints ──────────────────────────────────────────────────

    async def run(
        self,
        goal: str,
        *,
        session_id: str = "default",
        backend: Optional[str] = None,
        auto_approve_caution: bool = False,
        approved_dangerous: bool = False,
        delete_only_approval: Optional[bool] = None,
        max_steps: int = _DEFAULT_MAX_STEPS,
        persist_memory: bool = True,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
        history: Optional[Sequence[Mapping[str, Any]]] = None,
    ) -> WorklistRun:
        """Plan a work list for `goal` and execute steps until done or approval needed."""
        sent_at = datetime.now(timezone.utc).isoformat()
        run_id = uuid.uuid4().hex[:12]
        limit_steps = max(1, min(int(max_steps or _DEFAULT_MAX_STEPS), _MAX_ALLOWED_STEPS))
        rolling_replans = max(12, min(limit_steps, 64))
        resolved_history = self._recent_history_messages(
            session_id, limit=6, explicit_history=history
        )
        await self._emit(
            "agent.received",
            {
                "run_id": run_id,
                "session_id": session_id,
                "goal": goal[:400],
                "requested_backend": backend,
                "sent_at": sent_at,
            },
        )
        t_plan = time.perf_counter()
        self._last_plan_thinking = ""
        self._last_plan_source = ""
        intent, goal_summary, steps, backend_used, model_used, degraded = await self._plan(
            goal=goal,
            session_id=session_id,
            backend=backend,
            max_steps=limit_steps,
            history=resolved_history,
            forbidden_tools=forbidden_tools,
            forbidden_prefixes=forbidden_prefixes,
            forbid_dangerous=forbid_dangerous,
        )
        plan_ms = round((time.perf_counter() - t_plan) * 1000.0, 1)
        plan_thinking = str(getattr(self, "_last_plan_thinking", "") or "")
        run = WorklistRun(
            run_id=run_id,
            session_id=session_id,
            goal=goal,
            intent=intent,
            goal_summary=goal_summary,
            steps=steps,
            backend_used=backend_used,
            model_used=model_used,
            thinking=plan_thinking,
            available=degraded is None,
            degraded_reason=degraded,
            auto_approve_caution=bool(auto_approve_caution),
            approved_dangerous=bool(approved_dangerous),
            delete_only_approval=(
                self.delete_only_approval if delete_only_approval is None else bool(delete_only_approval)
            ),
            forbidden_tools=tuple(forbidden_tools),
            forbidden_prefixes=tuple(forbidden_prefixes),
            forbid_dangerous=bool(forbid_dangerous),
            max_steps_limit=limit_steps,
            max_replans=rolling_replans,
            sent_at=sent_at,
            history=resolved_history,
        )
        self._record_trace(run, "received", goal=goal[:400], session_id=session_id)
        self._record_trace(
            run,
            "planned",
            intent=intent,
            goal_summary=goal_summary[:300],
            backend=backend_used,
            model=model_used,
            plan_ms=plan_ms,
            step_count=len(steps),
            thinking=plan_thinking[:600] if plan_thinking else "",
        )
        await self._emit(
            "agent.thinking",
            {
                "run_id": run.run_id,
                "session_id": run.session_id,
                "intent": intent,
                "goal_summary": goal_summary[:300],
                "backend": backend_used,
                "model": model_used,
                "plan_ms": plan_ms,
                "step_count": len(steps),
                "thinking": plan_thinking[:800],
            },
        )
        self._save_run(run)
        await self._emit("agent.plan", run.to_dict())
        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    async def resume(
        self,
        run_id: str,
        *,
        backend: Optional[str] = None,
        persist_memory: bool = True,
    ) -> WorklistRun:
        """Resume a persisted or paused work-list run cleanly from its last checkpoint."""
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status == "awaiting_approval":
            return run
        if all(s.status == "done" for s in run.steps) and run.status == "completed":
            return run
        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    async def approve(
        self,
        run_id: str,
        *,
        approved: bool,
        backend: Optional[str] = None,
        persist_memory: bool = True,
    ) -> WorklistRun:
        """Approve or deny the pending step of an `awaiting_approval` work list."""
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status != "awaiting_approval" or run.pending_step_id is None:
            return run

        pending_id = run.pending_step_id
        for step in run.steps:
            if step.id == pending_id:
                if approved:
                    run._approved_step_ids.add(pending_id)
                    step.status = "pending"
                else:
                    step.status = "skipped"
                    step.error = "denied by user"
                    run.errors.append(f"Step {step.id} ({step.tool}): denied by user")
                break

        if not approved:
            # Skip remaining pending steps after a denial unless user resumes
            for step in run.steps:
                if step.status == "pending":
                    step.status = "skipped"
            run.pending_step_id = None
            run.status = "cancelled"
            run.final_answer = await self._synthesize(run, backend=backend)
            run.replied_at = datetime.now(timezone.utc).isoformat()
            if persist_memory:
                self._remember_run(run)
            self._save_run(run)
            await self._emit("agent.done", run.to_dict())
            return run

        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    async def cancel(
        self,
        run_id: str,
        *,
        persist_memory: bool = True,
    ) -> WorklistRun:
        """Cancel a running or awaiting-approval work list cleanly."""
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        self._cancelled_runs.add(run_id)
        if run.status in {"completed", "cancelled", "failed"}:
            return run
        for step in run.steps:
            if step.status in {"pending", "awaiting_approval", "running"}:
                step.status = "skipped"
                step.error = "cancelled"
        run.pending_step_id = None
        run.status = "cancelled"
        run.replied_at = datetime.now(timezone.utc).isoformat()
        if not run.final_answer:
            run.final_answer = "Work list cancelled by user."
        if persist_memory:
            self._remember_run(run)
        self._save_run(run)
        await self._emit("agent.done", run.to_dict())
        return run

    async def cancel_all(self, *, persist_memory: bool = True) -> dict[str, Any]:
        """Global kill switch: cancel every planned, running, or awaiting-approval run."""
        cancelled_ids: list[str] = []
        for rid, run in list(self._runs.items()):
            if run.status in {"planned", "running", "awaiting_approval"}:
                await self.cancel(rid, persist_memory=persist_memory)
                cancelled_ids.append(rid)
        await self._emit("agent.kill_all", {"cancelled": cancelled_ids})
        return {"ok": True, "cancelled_count": len(cancelled_ids), "cancelled_run_ids": cancelled_ids}
