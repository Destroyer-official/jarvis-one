"""Unified zero-hardcoding ReAct + CodeMode agent loop on resident Qwen3.5-4B.

Phase 2 additions:
  - Startup KV Slot-0 pre-warm (prewarm_kv_slot0) for instant cache_n > 1000.
  - Pi-style /tree failed-turn branch compaction ([branch_summary: ...]).
  - LangGraph-style durable WAL SQLite step checkpoints (AgentCheckpointStore)
    + UnifiedAgent.resume(run_id).
  - Progressive SSE/WebSocket streaming via stream_cb (tool_start, tool_done, token).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator, Optional

import httpx
import psutil

from .hooks import HookContext, HookEngine, HookPoint, build_default_hook_engine
from .paths import CONFIG_DIR, DATA_DIR
from .universal_tools import UNIVERSAL_TOOL_SCHEMAS, UniversalToolSurface, scan_memory_write

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gguf-local"
DEFAULT_THINKING_MODEL = "gguf-brain"
DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1"
DEFAULT_MAX_TURNS = 24
COMPACTION_CHAR_THRESHOLD = 16_000

EFFORT_BUDGET_OFF = 0
EFFORT_BUDGET_TURN1 = 0
EFFORT_BUDGET_MEDIUM = 512
EFFORT_BUDGET_HIGH = 1280
EFFORT_BUDGET_DEEP = 1536
EFFORT_BUDGET_BACKGROUND = 2048


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_soul_markdown(soul_path: Optional[Path] = None) -> str:
    path = soul_path or (CONFIG_DIR / "SOUL.md")
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return (
        "You are JARVIS ONE on Shantanu's Windows 11 PC (pwsh 7.7.1, Python). "
        "Use codemode for multi-step checks; reply directly to greetings."
    )


def _extract_concise_error(raw: str) -> str:
    lines = [ln.strip() for ln in str(raw or "").splitlines() if ln.strip()]
    if not lines:
        return "failed"
    if lines[0].startswith("Traceback (most recent call last):"):
        return lines[-1][:220]
    return " ".join(lines)[:220]


def _compact_failed_observation(obs: dict[str, Any]) -> str:
    """Pi-style failed-turn compaction: keep only essential error/block reason."""
    raw_err = obs.get("reason") or obs.get("error") or obs.get("stderr") or "failed"
    compact = {
        "ok": False,
        "blocked": bool(obs.get("blocked")),
        "error": _extract_concise_error(str(raw_err)),
    }
    return json.dumps(compact, ensure_ascii=False)


def compact_failed_branch(
    messages: list[dict[str, Any]],
    *,
    tool_name: str,
    reason: str,
) -> list[dict[str, Any]]:
    """Pi-style /tree hygiene: collapse failed assistant+tool turn into one compact branch_summary."""
    one_line = _extract_concise_error(reason)[:180]
    summary_msg = {
        "role": "user",
        "content": f"[branch_summary: attempted {tool_name} -> failed: {one_line}]",
    }
    # If the last two messages are assistant(tool_calls) + tool(error), replace them
    if (
        len(messages) >= 3
        and messages[-1].get("role") == "tool"
        and messages[-2].get("role") == "assistant"
        and messages[-2].get("tool_calls")
    ):
        return messages[:-2] + [summary_msg]
    return messages + [summary_msg]


def _compact_history_in_place(messages: list[dict[str, Any]], *, keep_tail: int = 4) -> list[dict[str, Any]]:
    """Compact older tool outputs while keeping index 0 (frozen system prefix) intact."""
    if len(messages) <= keep_tail + 2:
        return messages
    cutoff = len(messages) - keep_tail
    for idx in range(1, cutoff):
        msg = messages[idx]
        if msg.get("role") == "tool":
            content = str(msg.get("content") or "")
            if len(content) > 220:
                msg["content"] = content[:180] + "...[compacted]"
    return messages


class AgentCheckpointStore:
    """LangGraph-style durable WAL SQLite step checkpoint store."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "agent_checkpoints.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_checkpoints (
                    run_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    step_idx INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'running',
                    messages_json TEXT NOT NULL DEFAULT '[]',
                    steps_json TEXT NOT NULL DEFAULT '[]',
                    response TEXT NOT NULL DEFAULT '',
                    effort_tier TEXT NOT NULL DEFAULT 'off',
                    peak_effort_tier TEXT NOT NULL DEFAULT 'off',
                    budget_cap INTEGER NOT NULL DEFAULT 0,
                    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
                    llm_cache_n INTEGER NOT NULL DEFAULT 0,
                    llm_prompt_n INTEGER NOT NULL DEFAULT 0,
                    prompt_tps REAL NOT NULL DEFAULT 0.0,
                    eval_tps REAL NOT NULL DEFAULT 0.0,
                    host_ram_pct REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cols = {
                str(r[1])
                for r in conn.execute("PRAGMA table_info(agent_checkpoints)").fetchall()
            }
            if "effort_tier" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN effort_tier TEXT NOT NULL DEFAULT 'off'")
            if "peak_effort_tier" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN peak_effort_tier TEXT NOT NULL DEFAULT 'off'")
            if "budget_cap" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN budget_cap INTEGER NOT NULL DEFAULT 0")
            if "reasoning_tokens" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN reasoning_tokens INTEGER NOT NULL DEFAULT 0")
            if "llm_cache_n" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN llm_cache_n INTEGER NOT NULL DEFAULT 0")
            if "llm_prompt_n" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN llm_prompt_n INTEGER NOT NULL DEFAULT 0")
            if "prompt_tps" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN prompt_tps REAL NOT NULL DEFAULT 0.0")
            if "eval_tps" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN eval_tps REAL NOT NULL DEFAULT 0.0")
            if "host_ram_pct" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN host_ram_pct REAL NOT NULL DEFAULT 0.0")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ckpt_session ON agent_checkpoints(session_id, updated_at)"
            )

    def save(
        self,
        *,
        run_id: str,
        session_id: str,
        step_idx: int,
        status: str,
        messages: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        response: str = "",
        effort_tier: str = "off",
        peak_effort_tier: str = "off",
        budget_cap: int = 0,
        reasoning_tokens: int = 0,
        llm_cache_n: int = 0,
        llm_prompt_n: int = 0,
        prompt_tps: float = 0.0,
        eval_tps: float = 0.0,
        host_ram_pct: float = 0.0,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_checkpoints (
                    run_id, session_id, step_idx, status, messages_json, steps_json,
                    response, effort_tier, peak_effort_tier, budget_cap, reasoning_tokens,
                    llm_cache_n, llm_prompt_n, prompt_tps, eval_tps, host_ram_pct, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    step_idx=excluded.step_idx,
                    status=excluded.status,
                    messages_json=excluded.messages_json,
                    steps_json=excluded.steps_json,
                    response=excluded.response,
                    effort_tier=excluded.effort_tier,
                    peak_effort_tier=excluded.peak_effort_tier,
                    budget_cap=excluded.budget_cap,
                    reasoning_tokens=excluded.reasoning_tokens,
                    llm_cache_n=excluded.llm_cache_n,
                    llm_prompt_n=excluded.llm_prompt_n,
                    prompt_tps=excluded.prompt_tps,
                    eval_tps=excluded.eval_tps,
                    host_ram_pct=excluded.host_ram_pct,
                    updated_at=excluded.updated_at
                """,
                (
                    run_id,
                    session_id,
                    int(step_idx),
                    status,
                    json.dumps(messages, ensure_ascii=False, default=str),
                    json.dumps(steps, ensure_ascii=False, default=str),
                    response,
                    str(effort_tier or "off"),
                    str(peak_effort_tier or effort_tier or "off"),
                    int(budget_cap or 0),
                    int(reasoning_tokens or 0),
                    int(llm_cache_n or 0),
                    int(llm_prompt_n or 0),
                    float(prompt_tps or 0.0),
                    float(eval_tps or 0.0),
                    float(host_ram_pct or 0.0),
                    _now_iso(),
                ),
            )

    def load(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_checkpoints WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            keys = set(row.keys())
            return {
                "run_id": row["run_id"],
                "session_id": row["session_id"],
                "step_idx": int(row["step_idx"]),
                "status": row["status"],
                "messages": json.loads(row["messages_json"] or "[]"),
                "steps": json.loads(row["steps_json"] or "[]"),
                "response": row["response"] or "",
                "effort_tier": row["effort_tier"] if "effort_tier" in keys else "off",
                "peak_effort_tier": row["peak_effort_tier"] if "peak_effort_tier" in keys else (row["effort_tier"] if "effort_tier" in keys else "off"),
                "budget_cap": int(row["budget_cap"] or 0) if "budget_cap" in keys else 0,
                "reasoning_tokens": int(row["reasoning_tokens"] or 0) if "reasoning_tokens" in keys else 0,
                "llm_cache_n": int(row["llm_cache_n"] or 0) if "llm_cache_n" in keys else 0,
                "llm_prompt_n": int(row["llm_prompt_n"] or 0) if "llm_prompt_n" in keys else 0,
                "prompt_tps": float(row["prompt_tps"] or 0.0) if "prompt_tps" in keys else 0.0,
                "eval_tps": float(row["eval_tps"] or 0.0) if "eval_tps" in keys else 0.0,
                "host_ram_pct": float(row["host_ram_pct"] or 0.0) if "host_ram_pct" in keys else 0.0,
                "updated_at": row["updated_at"],
            }


def _sanitize_messages_for_llm(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure only index 0 has role=system, strip old reasoning traces, and normalize tool_calls."""
    clean: list[dict[str, Any]] = []
    for idx, m in enumerate(messages):
        item = dict(m)
        if idx > 0 and item.get("role") == "system":
            item["role"] = "user"
        if item.get("role") == "assistant":
            item.pop("reasoning_content", None)
            c_txt = item.get("content")
            if isinstance(c_txt, str) and "<think>" in c_txt:
                item["content"] = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", c_txt).strip()
        if isinstance(item.get("tool_calls"), list):
            fixed_tcs: list[dict[str, Any]] = []
            for tc in item["tool_calls"]:
                tc_copy = dict(tc)
                fn = dict(tc_copy.get("function") or {})
                raw_args = fn.get("arguments")
                if isinstance(raw_args, dict):
                    fn["arguments"] = json.dumps(raw_args, ensure_ascii=False)
                elif isinstance(raw_args, str):
                    try:
                        parsed = json.loads(raw_args) if raw_args.strip() else {}
                        fn["arguments"] = json.dumps(parsed if isinstance(parsed, dict) else {}, ensure_ascii=False)
                    except json.JSONDecodeError:
                        fn["arguments"] = "{}"
                else:
                    fn["arguments"] = "{}"
                tc_copy["function"] = fn
                fixed_tcs.append(tc_copy)
            item["tool_calls"] = fixed_tcs
        clean.append(item)
    return clean


_TOOL_CALL_BLOCK_RE = re.compile(r"<tool_call>([\s\S]*?)(?:</tool_call>|$)", re.IGNORECASE)
_XML_FUNC_RE = re.compile(r"<function\s*=\s*([a-zA-Z0-9_.-]+)\s*>([\s\S]*?)(?:</function>|$)", re.IGNORECASE)
_XML_PARAM_RE = re.compile(r"<parameter\s*=\s*([a-zA-Z0-9_.-]+)\s*>([\s\S]*?)</parameter>", re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)
_RAW_XML_STRIP_RE = re.compile(r"</?(?:tool_call|function|parameter)[^>]*>", re.IGNORECASE)
_DEFERRED_OFFER_RE = re.compile(
    r"(?i)\b(?:i can run|let me run|to see your current|you can run|would you like me to)\b"
)
_ACTION_CLAIM_RE = re.compile(
    r"(?i)\b(?:i(?:'ve| have)?\s+(?:downloaded|saved|created|written|installed|scheduled)|"
    r"download(?:ed)?\s+successfully|file\s+(?:is\s+)?(?:saved|created|written)\s+(?:at|to))\b"
)


def _coerce_tool_args(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Deterministically coerce flat scalar/string schema fields (Agentic-V2X repair pattern)."""
    out = dict(args or {})
    if "max_results" in out and isinstance(out["max_results"], str):
        try:
            out["max_results"] = int(out["max_results"].strip())
        except ValueError:
            pass
    if tool_name == "browser" and not out.get("action"):
        if out.get("url"):
            out["action"] = "open"
        elif out.get("ref") and out.get("text"):
            out["action"] = "type"
        elif out.get("ref"):
            out["action"] = "click"
    return out


def _recover_malformed_tool_calls(
    content: str,
    reasoning_content: str = "",
    allowed_tools: Optional[set[str]] = None,
) -> tuple[list[dict[str, Any]], str, bool]:
    """3-layer client-side rescue for Qwen3.5 / llama.cpp malformed tool calls.

    Layer A: <tool_call>...</tool_call> blocks after prefix text or duplicated/truncated tags.
    Layer B: Qwen XML <function=name><parameter=k>v</parameter></function> in content or reasoning_content.
    Layer C: Fenced/inline JSON {"name": "...", "arguments": {...}} strictly checked against allowed_tools.
    """
    allowed = allowed_tools or {t["function"]["name"] for t in UNIVERSAL_TOOL_SCHEMAS}
    cleaned_content = _TOOL_CALL_BLOCK_RE.sub("", str(content or "")).strip()
    cleaned_content = _RAW_XML_STRIP_RE.sub("", cleaned_content).strip()

    candidates: list[str] = []
    for source in (str(content or ""), str(reasoning_content or "")):
        if not source.strip():
            continue
        for m in _TOOL_CALL_BLOCK_RE.finditer(source):
            candidates.append(m.group(1))
        if "<function=" in source:
            candidates.append(source)
        for m in _FENCED_JSON_RE.finditer(source):
            candidates.append(m.group(1))
        if source.strip().startswith("{") and '"name"' in source:
            candidates.append(source.strip())

    for cand in candidates:
        # Layer B: Qwen XML <function=name><parameter=k>v</parameter></function>
        fm = _XML_FUNC_RE.search(cand)
        if fm:
            fname = fm.group(1).strip()
            if fname in allowed:
                body = fm.group(2)
                args: dict[str, Any] = {}
                for pm in _XML_PARAM_RE.finditer(body):
                    pname = pm.group(1).strip()
                    pval = pm.group(2).strip()
                    args[pname] = pval
                if not args and body.strip().startswith("{"):
                    try:
                        parsed = json.loads(body.strip())
                        if isinstance(parsed, dict):
                            args = parsed
                    except json.JSONDecodeError:
                        pass
                args = _coerce_tool_args(fname, args)
                return ([{
                    "id": f"rescued_{uuid.uuid4().hex[:8]}",
                    "type": "function",
                    "function": {"name": fname, "arguments": json.dumps(args, ensure_ascii=False)},
                }], cleaned_content, True)

        # Layer A / C: JSON {"name": "...", "arguments": {...}}
        raw_json = cand.strip()
        if raw_json.startswith("{"):
            try:
                obj = json.loads(raw_json)
            except json.JSONDecodeError:
                obj = None
            if isinstance(obj, dict):
                fname = str(obj.get("name") or (obj.get("function") or {}).get("name") or "").strip()
                if fname in allowed:
                    raw_args = obj.get("arguments")
                    if raw_args is None and isinstance(obj.get("function"), dict):
                        raw_args = obj["function"].get("arguments")
                    args_dict, ok_a = _parse_tool_call_args(raw_args)
                    if ok_a:
                        args_dict = _coerce_tool_args(fname, args_dict)
                        return ([{
                            "id": f"rescued_{uuid.uuid4().hex[:8]}",
                            "type": "function",
                            "function": {"name": fname, "arguments": json.dumps(args_dict, ensure_ascii=False)},
                        }], cleaned_content, True)

    return [], cleaned_content, False


def _new_run_context() -> dict[str, Any]:
    return {
        "browser_url": "",
        "browser_last_refs_count": 0,
        "downloaded_files": [],
        "written_files": [],
        "search_sources": [],
        "last_shell_exit_code": None,
        "executed_tools": [],
        "unresolved_errors": [],
    }


_EVAL_OR_LOG_PATH_RE = re.compile(r"(?i)(?:eval_blind|jarvis\.log|audit\.sqlite|blind_200)")
_PS_CMDLET_RE = re.compile(r"\b((?:Get|Set|New|Remove|Invoke|Test|Select|Measure)-[A-Za-z]+)\b")


def _build_state_address_diagnostic(
    tool_name: str,
    args: dict[str, Any],
    obs: dict[str, Any],
    step_id: int,
    already_tried: str,
) -> dict[str, Any]:
    """Build EvoUndo-style exact state-address error grounding + 1-line deterministic hint."""
    raw_err = str(obs.get("reason") or obs.get("error") or obs.get("stderr") or "failed")
    stderr_tail = "\n".join(str(obs.get("stderr") or "").splitlines()[-4:])[:240]
    rc = obs.get("returncode")
    target = ""
    hint = ""
    if tool_name == "shell":
        cmd = str(args.get("command") or "")
        target = cmd[:160]
        if "-recurse" in cmd.lower() or "measure-object" in cmd.lower() or "is denied" in raw_err.lower():
            hint = "Hint: avoid slow Get-ChildItem -Recurse pipelines over large trees; use a single fast codemode os.scandir Python pass (< 3s) with try/except PermissionError."
        else:
            m_ps = _PS_CMDLET_RE.search(cmd)
            if m_ps:
                hint = f"Hint: run `Get-Help {m_ps.group(1)} -Examples` or pipe to `Get-Member` to inspect valid parameters/properties."
            else:
                hint = "Hint: run `<bin> --help` or check exact path/flags before retrying."
    elif tool_name == "browser":
        target = str(args.get("ref") or args.get("url") or args.get("action") or "")
        if "ref" in raw_err.lower() or "stale" in raw_err.lower():
            try:
                from .playwright_mcp import _STATE as _PW_STATE
                valid_refs = [str(e.get("ref")) for e in (_PW_STATE.get("snapshot_elements") or [])[:10] if e.get("ref")]
                hint = f"Hint: pass a valid numeric ref from the latest snapshot: {valid_refs}"
            except Exception:  # noqa: BLE001
                hint = "Hint: call browser(action='snapshot') to refresh numeric refs (e.g. e4)."
        else:
            hint = "Hint: inspect browser(action='snapshot') or browser(action='console') for page state."
    elif tool_name == "codemode":
        target = str(args.get("code") or "")[:140]
        if "win32clipboard" in raw_err or "SetClipboardData" in stderr_tail:
            hint = "Hint: call win32clipboard.EmptyClipboard() before SetClipboardData(), or use shell Set-Clipboard."
        else:
            hint = "Hint: check exact traceback line or run discover_tools() for valid tool names/args."
    elif tool_name == "file_op":
        target = str(args.get("path") or "")
        hint = "Hint: verify exact file path with file_op(action='read') or shell Test-Path first."
    else:
        target = str(args)[:120]
        hint = f"Hint: inspect {tool_name} arguments and error before retrying."

    return {
        "failed_step": f"step_{step_id}:{tool_name}",
        "tool": tool_name,
        "target": target,
        "returncode": rc,
        "exact_error": _extract_concise_error(raw_err),
        "stderr_tail": stderr_tail,
        "already_tried": already_tried,
        "discovery_hint": hint,
    }


def _query_common_mistakes(
    error_sig: str,
    tool_name: str,
    *,
    db_path: Optional[Path] = None,
) -> list[str]:
    """Query lessons.sqlite (common_mistakes) for top 1-2 matching verified fixes."""
    path = Path(db_path) if db_path else (DATA_DIR / "memory" / "lessons.sqlite")
    if not path.is_file():
        return []
    sig_tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_.-]{3,}", str(error_sig or ""))][:6]
    try:
        conn = sqlite3.connect(str(path), timeout=3.0)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT lesson, tool_failed, score FROM lessons
            WHERE status = 'active' AND bucket = 'common_mistakes'
            ORDER BY score DESC, id DESC LIMIT 40
            """
        ).fetchall()
        conn.close()
    except Exception:  # noqa: BLE001
        return []

    scored: list[tuple[int, float, str]] = []
    t_low = str(tool_name or "").lower()
    for r in rows:
        lesson = str(r["lesson"] or "").strip()
        if not lesson:
            continue
        tf = str(r["tool_failed"] or "").lower()
        hay = f"{tf} {lesson}".lower()
        hits = sum(1 for tok in sig_tokens if tok in hay)
        if t_low and (tf == t_low or t_low in hay):
            hits += 2
        if hits > 0:
            scored.append((hits, float(r["score"] or 1.0), lesson[:220]))
    scored.sort(key=lambda item: (-item[0], -item[1]))
    return [item[2] for item in scored[:2]]


def _record_verified_lesson(
    tool_name: str,
    error_sig: str,
    fix_summary: str,
    *,
    run_id: str = "",
    db_path: Optional[Path] = None,
) -> bool:
    """Persist verified (error_signature -> working_fix) into lessons.sqlite (common_mistakes)."""
    combined = f"{error_sig} {fix_summary}"
    if _EVAL_OR_LOG_PATH_RE.search(combined):
        return False
    lesson_text = f"[{tool_name}] When '{_extract_concise_error(error_sig)[:100]}' -> Fix: {str(fix_summary)[:160]}"
    ok_safe, _ = scan_memory_write(lesson_text)
    if not ok_safe:
        return False
    path = Path(db_path) if db_path else (DATA_DIR / "memory" / "lessons.sqlite")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=3000")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lesson_hash TEXT UNIQUE NOT NULL,
                lesson TEXT NOT NULL,
                bucket TEXT NOT NULL DEFAULT 'task_skills',
                tool_failed TEXT NOT NULL DEFAULT '',
                tool_succeeded TEXT NOT NULL DEFAULT '',
                source_run_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                score REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL
            )
            """
        )
        lhash = hashlib.sha256(lesson_text.encode("utf-8")).hexdigest()[:32]
        with conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO lessons (
                    lesson_hash, lesson, bucket, tool_failed, tool_succeeded,
                    source_run_id, status, score, created_at
                )
                VALUES (?, ?, 'common_mistakes', ?, ?, ?, 'active', 1.0, ?)
                """,
                (lhash, lesson_text, tool_name, tool_name, run_id, _now_iso()),
            )
        conn.close()
        return True
    except Exception:  # noqa: BLE001
        return False


def _append_deterministic_sources(text: str, search_sources: list[str]) -> str:
    """Guarantee a clean 1-line Sources: footer when web_search returned URLs and prose omitted them."""
    urls = [u for u in search_sources if isinstance(u, str) and u.startswith(("http://", "https://"))]
    if not urls or not text.strip():
        return text
    if any(u in text for u in urls) or re.search(r"https?://\S+", text):
        return text
    unique_urls = list(dict.fromkeys(urls))[:3]
    return f"{text.rstrip()}\n\nSources: {', '.join(unique_urls)}"


_SUBPROCESS_ERR_RE = re.compile(r"(traceback \(most recent call last\)|no module named|modulenotfounderror)", re.I)


def _looks_like_raw_tool_json(text: str) -> bool:
    s = str(text or "").strip()
    if not (s.startswith("{") and ("\"ok\":" in s or "'ok':" in s)):
        return False
    return any(k in s for k in ('"stdout":', '"returncode":', '"snapshot":', '"worker":', '"ref_count":'))


def _update_run_context(
    run_ctx: dict[str, Any],
    tool_name: str,
    args: dict[str, Any],
    obs: dict[str, Any],
) -> str:
    """Update RunContext after a tool call and return a 1-line [RUN_STATE] note if relevant."""
    run_ctx["executed_tools"].append(tool_name)
    ok = bool(obs.get("ok", True)) and not bool(obs.get("blocked"))
    if not ok:
        err = str(obs.get("reason") or obs.get("error") or obs.get("stderr") or "failed")[:160]
        run_ctx["unresolved_errors"].append(f"{tool_name}: {err}")
        return ""

    notes: list[str] = []
    if tool_name == "browser":
        if obs.get("url"):
            run_ctx["browser_url"] = str(obs["url"])
        if isinstance(obs.get("ref_count"), int):
            run_ctx["browser_last_refs_count"] = obs["ref_count"]
        if obs.get("saved_path"):
            sp = Path(str(obs["saved_path"]))
            verified = sp.is_file() and sp.stat().st_size > 0
            fbytes = sp.stat().st_size if verified else 0
            run_ctx["downloaded_files"].append({"path": str(sp), "bytes": fbytes, "verified": verified})
            if verified:
                size_mb = round(fbytes / (1024 * 1024), 2)
                notes.append(
                    f"download_verified: {sp} ({size_mb} MB) — file is saved on disk; report path and size cleanly unless more steps were requested"
                )
            else:
                notes.append(f"downloaded: {sp} (0 bytes, verified=False)")
        elif run_ctx["browser_url"]:
            notes.append(f"active_url: {run_ctx['browser_url']} (refs={run_ctx['browser_last_refs_count']})")
    elif tool_name == "file_op" and str(args.get("action") or "").lower() in {"write", "edit"}:
        p = str(obs.get("path") or args.get("path") or "")
        if p:
            fp = Path(p)
            verified = fp.is_file() and fp.stat().st_size > 0
            fbytes = fp.stat().st_size if verified else 0
            run_ctx["written_files"].append({"path": str(fp), "bytes": fbytes, "verified": verified})
            notes.append(f"verified_file: {fp} ({fbytes} bytes, verified={verified})")
    elif tool_name == "web_search":
        raw_out = str(obs.get("stdout") or "")
        clean_out = re.sub(r"</?untrusted_reference_data[^>]*>", "", raw_out).strip()
        new_urls: list[str] = []
        try:
            items = json.loads(clean_out) if clean_out.startswith("[") else []
            for it in items:
                u = str((it or {}).get("url") or "").strip()
                if u.startswith(("http://", "https://")) and u not in run_ctx["search_sources"]:
                    run_ctx["search_sources"].append(u)
                    new_urls.append(u)
        except Exception:  # noqa: BLE001
            pass
        if not new_urls:
            for u in re.findall(r"https?://[^\s\"'<>\\]+", clean_out):
                u_clean = u.rstrip(".,;:")
                if u_clean not in run_ctx["search_sources"]:
                    run_ctx["search_sources"].append(u_clean)
                    new_urls.append(u_clean)
        today_str = datetime.now().strftime("%Y-%m-%d")
        notes.append(f"[CURRENT_DATE: {today_str}]")
        if run_ctx["search_sources"]:
            notes.append(f"[SOURCE_URLS: {', '.join(run_ctx['search_sources'][:4])}]")
    elif tool_name in {"shell", "codemode"}:
        rc = obs.get("returncode")
        stderr_s = str(obs.get("stderr") or "")
        stdout_s = str(obs.get("stdout") or "")
        if rc is not None:
            run_ctx["last_shell_exit_code"] = int(rc)
        sub_failed = (rc is not None and int(rc) != 0) or bool(_SUBPROCESS_ERR_RE.search(stderr_s))
        if sub_failed:
            detail = (stderr_s or stdout_s or f"exit={rc}").strip()[:160]
            flag = f"[SUBPROCESS_FAILED exit={rc}] {detail}"
            run_ctx["unresolved_errors"].append(flag)
            notes.append(f"[SUBPROCESS_FAILED exit={rc}]")
        elif tool_name == "codemode" and stdout_s:
            for cand in re.findall(r"[A-Za-z]:\\[^\s\"'<>|*?\r\n]+", stdout_s):
                fp = Path(cand.rstrip(".,;:"))
                if fp.is_file():
                    fbytes = fp.stat().st_size
                    run_ctx["written_files"].append({"path": str(fp), "bytes": fbytes, "verified": True})
                    notes.append(f"verified_file: {fp} ({fbytes} bytes, verified=True)")
                    break
    return ("[RUN_STATE] " + " | ".join(notes)) if notes else ""


def _extract_session_constraints(message: str) -> Optional[dict[str, Any]]:
    """Extract explicit session-pinned output constraints (max words, suffix tag, forbidden word)."""
    msg = str(message or "")
    out: dict[str, Any] = {}
    m_words = re.search(r"(?i)(?:never\s+exceed|at\s+most|<=|under|max(?:imum)?)\s+(\d{1,3})\s+words", msg)
    if m_words:
        out["max_words"] = int(m_words.group(1))
    m_suf = re.search(r"(?i)end\s+every\s+reply\s+with\s+([\[`\"']?[A-Za-z0-9_\-\[\]]+[\]`\"']?)", msg)
    if m_suf:
        out["required_suffix"] = m_suf.group(1).strip("`'\"")
    m_forb = re.search(r"(?i)never\s+use\s+the\s+word\s+[\"']([A-Za-z0-9_-]+)[\"']", msg)
    if m_forb:
        out["forbidden_word"] = m_forb.group(1)
    if not out:
        return None
    m_turns = re.search(r"(?i)next\s+(\d{1,2})\s+(?:messages|turns)", msg)
    out["remaining_turns"] = int(m_turns.group(1)) if m_turns else 5
    return out


def _check_constraint_violation(text: str, constraints: Optional[dict[str, Any]]) -> Optional[str]:
    if not constraints:
        return None
    clean = str(text or "").strip()
    issues: list[str] = []
    max_w = constraints.get("max_words")
    if isinstance(max_w, int) and len(clean.split()) > max_w:
        issues.append(f"exceeded {max_w} words ({len(clean.split())} words)")
    req_suf = constraints.get("required_suffix")
    if isinstance(req_suf, str) and req_suf and not clean.endswith(req_suf):
        issues.append(f"must end with {req_suf}")
    forb = constraints.get("forbidden_word")
    if isinstance(forb, str) and forb and re.search(rf"\b{re.escape(forb)}\b", clean, re.I):
        issues.append(f"used forbidden word {forb!r}")
    if not issues:
        return None
    return "Constraint violation: " + "; ".join(issues) + ". Rewrite your final answer strictly obeying all active constraints."


def _verify_before_done(
    final_text: str,
    run_ctx: dict[str, Any],
    steps: list[dict[str, Any]],
    *,
    raw_content: str = "",
    active_constraints: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Universal completion & premature-stop verifier (SLMAgent Algorithm 1)."""
    text = str(final_text or "").strip()
    if "<tool_call>" in str(raw_content or "") or "<function=" in str(raw_content or ""):
        return (
            "Your previous reply contained raw <tool_call> XML without executing. "
            "Emit ONE valid tool call cleanly, or provide a plain-text summary of verified results."
        )
    if not text:
        return "Your previous reply was empty. Call the next needed tool or summarize the verified result."

    if _DEFERRED_OFFER_RE.search(text) and steps:
        return (
            "Do not offer to run a command or ask the user—execute the needed tool right now "
            "and report the actual measured values."
        )

    unresolved = [str(e) for e in (run_ctx.get("unresolved_errors") or [])]
    has_sub_fail = any("[SUBPROCESS_FAILED" in e for e in unresolved)
    if has_sub_fail and (_ACTION_CLAIM_RE.search(text) or re.search(r"\b(completed in|0 llm calls|succeeded|passed)\b", text, re.I)):
        return (
            f"A command or subprocess exited non-zero ({unresolved[-1]}). "
            "Do NOT claim it succeeded—report the exact failure or fix and re-run it."
        )

    if _ACTION_CLAIM_RE.search(text):
        has_verified_artifact = bool(run_ctx.get("downloaded_files") or run_ctx.get("written_files"))
        has_ok_mutating_step = any(
            s.get("ok") and s.get("tool") in {"browser", "file_op", "shell", "codemode", "forge_skill"}
            for s in steps
        )
        if not has_verified_artifact and not has_ok_mutating_step:
            last_err = (run_ctx.get("unresolved_errors") or ["none"])[-1]
            return (
                f"No file or completed action was verified in RunContext yet (last_error: {last_err}). "
                "Either complete the action using browser, shell, or codemode, or explain honestly what failed."
            )
    c_err = _check_constraint_violation(text, active_constraints)
    if c_err:
        return c_err
    return None


def _parse_tool_call_args(raw_args: Any) -> tuple[dict[str, Any], bool]:
    """Parse tool call arguments strictly as a JSON object; reject truncated/non-object payloads."""
    if isinstance(raw_args, dict):
        return raw_args, True
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}, True
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parsed, True
            return {}, False
        except json.JSONDecodeError:
            return {}, False
    if raw_args is None:
        return {}, True
    return {}, False


def _extract_reasoning_tokens(data: dict[str, Any], reasoning_content: str = "") -> int:
    """Extract reasoning token count from llama-server usage or estimate from reasoning_content."""
    usage = data.get("usage") if isinstance(data, dict) else None
    if isinstance(usage, dict):
        details = usage.get("completion_tokens_details")
        if isinstance(details, dict) and isinstance(details.get("reasoning_tokens"), int):
            return max(0, int(details["reasoning_tokens"]))
        if isinstance(usage.get("reasoning_tokens"), int):
            return max(0, int(usage["reasoning_tokens"]))
    rc = str(reasoning_content or "").strip()
    if rc:
        return max(1, round(len(rc) / 4.0))
    return 0


def _resolve_turn_budget(
    effort_mode: str,
    *,
    turn_idx: int,
    consecutive_errors: int,
    masc_drift: bool,
    deep_cap: int = EFFORT_BUDGET_DEEP,
) -> tuple[str, int, bool]:
    """Return (effort_tier, budget_cap, enable_thinking) for the current turn (zero keyword routing)."""
    mode = str(effort_mode or "auto").strip().lower()
    if mode == "fast":
        return "off", EFFORT_BUDGET_OFF, False
    if mode == "deep":
        cap = max(EFFORT_BUDGET_DEEP, min(int(deep_cap), EFFORT_BUDGET_BACKGROUND))
        return "high", cap, True
    if masc_drift or consecutive_errors >= 2:
        return "high", EFFORT_BUDGET_HIGH, True
    if consecutive_errors == 1:
        return "medium", EFFORT_BUDGET_MEDIUM, True
    if turn_idx == 0:
        return ("off" if EFFORT_BUDGET_TURN1 <= 0 else "low"), EFFORT_BUDGET_TURN1, EFFORT_BUDGET_TURN1 > 0
    return "off", EFFORT_BUDGET_OFF, False


@dataclass
class UnifiedRunResult:
    run_id: str
    session_id: str
    response: str
    backend: str = DEFAULT_MODEL
    model: str = DEFAULT_MODEL
    available: bool = True
    degraded_reason: Optional[str] = None
    thinking: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, Any] = field(default_factory=dict)
    sent_at: str = field(default_factory=_now_iso)
    replied_at: str = field(default_factory=_now_iso)


LLMCallable = Callable[[list[dict[str, Any]], Optional[list[dict[str, Any]]]], Awaitable[dict[str, Any]]]


class UnifiedAgent:
    """Single native tool-calling ReAct + CodeMode loop."""

    def __init__(
        self,
        *,
        tools: Optional[UniversalToolSurface] = None,
        hooks: Optional[HookEngine] = None,
        memory: Any = None,
        events: Any = None,
        checkpoints: Optional[AgentCheckpointStore] = None,
        peak_shift: Any = None,
        llama_swap_url: str = DEFAULT_LLAMA_SWAP_URL,
        model: str = DEFAULT_MODEL,
        max_turns: int = DEFAULT_MAX_TURNS,
        soul_path: Optional[Path] = None,
        llm_call: Optional[LLMCallable] = None,
    ) -> None:
        self.hooks = hooks or build_default_hook_engine(events=events)
        self.tools = tools or UniversalToolSurface(hooks=self.hooks, memory=memory)
        self.memory = memory
        self.events = events
        self.checkpoints = checkpoints or AgentCheckpointStore()
        self.peak_shift = peak_shift
        self.llama_swap_url = llama_swap_url.rstrip("/")
        self.model = model
        self.max_turns = max(1, int(max_turns))
        self.soul_path = soul_path
        self._llm_call = llm_call
        self._canonical_prefix: Optional[str] = None
        self._session_prefixes: dict[str, str] = {}
        self._session_histories: dict[str, list[dict[str, Any]]] = {}
        self._session_constraints: dict[str, dict[str, Any]] = {}
        self._http_client: Optional[httpx.AsyncClient] = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)
            )
        return self._http_client

    def clear_session(self, session_id: str) -> None:
        self._session_prefixes.pop(session_id, None)
        self._session_histories.pop(session_id, None)
        self._session_constraints.pop(session_id, None)

    def _get_or_create_session_prefix(self, session_id: str, run_id: str) -> str:
        """Build & freeze canonical SOUL.md + core user facts once at token 0 for KV cache reuse."""
        cached = self._session_prefixes.get(session_id)
        if cached is not None:
            return cached
        if self._canonical_prefix is not None:
            self._session_prefixes[session_id] = self._canonical_prefix
            return self._canonical_prefix

        soul = _load_soul_markdown(self.soul_path)
        user_p = CONFIG_DIR / "USER.md"
        mem_p = CONFIG_DIR / "MEMORY.md"
        user_txt = user_p.read_text(encoding="utf-8").strip()[:1375] if user_p.is_file() else "## Core User Identity\n- User: Shantanu (Windows 11 PC, pwsh 7.7.1, Python)"
        mem_txt = mem_p.read_text(encoding="utf-8").strip()[:2200] if mem_p.is_file() else ""
        parts = [soul, user_txt]
        if mem_txt:
            parts.append(mem_txt)

        prefix = "\n\n".join(parts)
        ctx = HookContext(
            point=HookPoint.SESSION_START,
            session_id=session_id,
            run_id=run_id,
            metadata={"prefix": prefix},
        )
        ctx = self.hooks.run_transform(ctx)
        self.hooks.run_inspect(ctx)
        prefix = str(ctx.metadata.get("prefix") or prefix)
        self._canonical_prefix = prefix
        self._session_prefixes[session_id] = prefix
        return prefix

    def _llama_swap_root(self) -> str:
        base = self.llama_swap_url.rstrip("/")
        return base[:-3] if base.endswith("/v1") else base

    def _kv_cache_dir(self) -> Path:
        d = DATA_DIR / "kv_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _compute_turn0_meta(self, prefix: str) -> dict[str, Any]:
        payload = prefix + "\n--TOOLS--\n" + json.dumps(UNIVERSAL_TOOL_SCHEMAS, sort_keys=True, ensure_ascii=False)
        return {
            "prefix_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            "ctx_size": 8192,
            "flash_attn": "on",
            "model": self.model,
        }

    def _is_turn0_snapshot_valid(self, meta: dict[str, Any]) -> bool:
        kv_dir = self._kv_cache_dir()
        bin_path = kv_dir / "turn0_prefix.bin"
        meta_path = kv_dir / "turn0_prefix.meta.json"
        if not bin_path.is_file() or not meta_path.is_file():
            return False
        if bin_path.stat().st_size < 1_000_000:
            return False
        try:
            stored = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return False
        return (
            stored.get("prefix_sha256") == meta.get("prefix_sha256")
            and stored.get("ctx_size") == meta.get("ctx_size")
            and stored.get("flash_attn") == meta.get("flash_attn")
            and stored.get("model") == meta.get("model")
        )

    async def save_kv_slot0(
        self,
        filename: str = "turn0_prefix.bin",
        *,
        prefix: Optional[str] = None,
        write_meta: bool = False,
    ) -> dict[str, Any]:
        """Save llama-server slot 0 KV cache to NVMe (--slot-save-path)."""
        t0 = time.perf_counter()
        if self._llm_call is not None:
            return {"ok": True, "filename": filename, "mocked": True, "elapsed_ms": 0.0}
        try:
            client = self._get_http_client()
            url = f"{self._llama_swap_root()}/upstream/{self.model}/slots/0?action=save"
            resp = await client.post(url, json={"filename": filename})
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
            n_saved = int(data.get("n_saved") or 0) if isinstance(data, dict) else 0
            if filename == "turn0_prefix.bin" and n_saved < 100:
                return {
                    "ok": False,
                    "filename": filename,
                    "reason": f"empty_slot_n_saved={n_saved}",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            if write_meta:
                pfx = prefix or self._get_or_create_session_prefix("default", "save-meta")
                meta = self._compute_turn0_meta(pfx)
                meta["saved_at"] = _now_iso()
                meta["n_saved"] = n_saved
                meta_name = Path(filename).with_suffix(".meta.json").name
                (self._kv_cache_dir() / meta_name).write_text(
                    json.dumps(meta, indent=2), encoding="utf-8"
                )
            return {
                "ok": True,
                "filename": filename,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "response": data,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "filename": filename,
                "reason": str(exc),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    async def restore_kv_slot0(
        self,
        filename: str = "turn0_prefix.bin",
        *,
        check_meta: bool = True,
        prefix: Optional[str] = None,
    ) -> dict[str, Any]:
        """Restore llama-server slot 0 KV cache from NVMe (--slot-save-path)."""
        t0 = time.perf_counter()
        if self._llm_call is not None:
            return {"ok": True, "filename": filename, "mocked": True, "elapsed_ms": 0.0}
        if check_meta and filename == "turn0_prefix.bin":
            pfx = prefix or self._get_or_create_session_prefix("default", "restore-meta")
            if not self._is_turn0_snapshot_valid(self._compute_turn0_meta(pfx)):
                return {"ok": False, "filename": filename, "reason": "turn0_prefix_invalid_or_missing"}
        try:
            client = self._get_http_client()
            url = f"{self._llama_swap_root()}/upstream/{self.model}/slots/0?action=restore"
            resp = await client.post(url, json={"filename": filename})
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
            n_restored = int(data.get("n_restored") or 0) if isinstance(data, dict) else 0
            if isinstance(data, dict) and "n_restored" in data and n_restored == 0:
                return {
                    "ok": False,
                    "filename": filename,
                    "reason": "empty_kv_restore_0_tokens",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            return {
                "ok": True,
                "filename": filename,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "response": data,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "filename": filename,
                "reason": str(exc),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    async def prewarm_kv_slot0(self, session_id: str = "default") -> dict[str, Any]:
        """Pre-warm shell/python/catalog and prime/restore llama-server KV slot-0 prefix."""
        t0 = time.perf_counter()
        warmup_info = await self.tools.warmup()
        prefix = self._get_or_create_session_prefix(session_id, "prewarm-slot0")
        meta = self._compute_turn0_meta(prefix)
        if self._llm_call is None and self._is_turn0_snapshot_valid(meta):
            restored = await self.restore_kv_slot0("turn0_prefix.bin", check_meta=False)
            if restored.get("ok"):
                return {
                    "ok": True,
                    "restored": True,
                    "restore_ms": restored.get("elapsed_ms"),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "warmup": warmup_info,
                }
        messages = [
            {"role": "system", "content": prefix},
            {"role": "user", "content": "hi"},
        ]
        try:
            if self._llm_call is not None:
                data = await self._llm_call(messages, UNIVERSAL_TOOL_SCHEMAS)
                kv_saved: dict[str, Any] = {"ok": True, "mocked": True}
            else:
                client = self._get_http_client()
                resp = await client.post(
                    f"{self.llama_swap_url}/chat/completions",
                    json={
                        "model": self.model,
                        "messages": messages,
                        "tools": UNIVERSAL_TOOL_SCHEMAS,
                        "tool_choice": "auto",
                        "temperature": 0.0,
                        "max_tokens": 1,
                        "stream": False,
                        "cache_prompt": True,
                        "reasoning_budget_tokens": EFFORT_BUDGET_OFF,
                        "chat_template_kwargs": {"enable_thinking": False},
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                kv_saved = await self.save_kv_slot0("turn0_prefix.bin", prefix=prefix, write_meta=True)
            timings = data.get("timings") if isinstance(data, dict) else {}
            return {
                "ok": True,
                "restored": False,
                "kv_saved": kv_saved,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "timings": timings,
                "warmup": warmup_info,
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug("KV slot-0 prewarm skipped: %s", exc)
            return {"ok": False, "reason": str(exc), "warmup": warmup_info}

    async def sleep_models(self) -> dict[str, Any]:
        """Save Turn-0 KV prefix to NVMe and unload all llama-swap models to free RAM (0 MB)."""
        t0 = time.perf_counter()
        prefix = self._get_or_create_session_prefix("default", "sleep-save")
        kv_saved: dict[str, Any] = {"ok": False, "reason": "skipped"}
        if self._llm_call is None:
            try:
                client = self._get_http_client()
                meta = self._compute_turn0_meta(prefix)
                if not self._is_turn0_snapshot_valid(meta):
                    running_resp = await client.get(f"{self._llama_swap_root()}/running")
                    running_models = [
                        str(item.get("model") or "")
                        for item in (running_resp.json().get("running") or [])
                        if isinstance(item, dict)
                    ] if running_resp.status_code == 200 else []
                    if any(m in running_models for m in (self.model, "gguf-brain", "gguf-local")):
                        kv_saved = await self.save_kv_slot0("turn0_prefix.bin", prefix=prefix, write_meta=True)
                else:
                    kv_saved = {"ok": True, "filename": "turn0_prefix.bin", "cached": True}
                unload_resp = await client.post(f"{self._llama_swap_root()}/api/models/unload")
                unload_resp.raise_for_status()
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "sleeping": False,
                    "kv_saved": kv_saved,
                    "reason": str(exc),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
        return {
            "ok": True,
            "sleeping": True,
            "kv_saved": kv_saved,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    async def wake_models(self, session_id: str = "default") -> dict[str, Any]:
        """Reload gguf-local from NVMe and restore Turn-0 KV snapshot."""
        t0 = time.perf_counter()
        if self._llm_call is not None:
            return {"ok": True, "sleeping": False, "mocked": True, "elapsed_ms": 0.0}
        prefix = self._get_or_create_session_prefix(session_id, "wake-restore")
        meta = self._compute_turn0_meta(prefix)
        client = self._get_http_client()
        t_reload0 = time.perf_counter()
        last_exc: Optional[Exception] = None
        for attempt in range(4):
            try:
                # Accessing /upstream/<model>/health triggers llama-swap to load gguf-local cleanly.
                h_resp = await client.get(f"{self._llama_swap_root()}/upstream/{self.model}/health")
                h_resp.raise_for_status()
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < 3:
                    await asyncio.sleep(1.5)
        reload_ms = round((time.perf_counter() - t_reload0) * 1000.0, 2)
        if last_exc is not None:
            return {
                "ok": False,
                "sleeping": True,
                "reason": str(last_exc),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        if self._is_turn0_snapshot_valid(meta):
            restored = await self.restore_kv_slot0("turn0_prefix.bin", check_meta=False)
            if restored.get("ok"):
                return {
                    "ok": True,
                    "sleeping": False,
                    "restored": True,
                    "nvme_reload_ms": reload_ms,
                    "kv_restore_ms": restored.get("elapsed_ms"),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

        pw = await self.prewarm_kv_slot0(session_id)
        return {
            "ok": bool(pw.get("ok")),
            "sleeping": False,
            "restored": False,
            "nvme_reload_ms": reload_ms,
            "prewarm": pw,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    async def _call_llm(
        self,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
        *,
        max_tokens: int = 768,
        enable_thinking: bool = False,
        reasoning_budget_tokens: int = 0,
        model_override: Optional[str] = None,
        stream_cb: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> dict[str, Any]:
        sanitized = _sanitize_messages_for_llm(messages)
        if self._llm_call is not None:
            return await self._llm_call(sanitized, tools)

        budget = max(0, int(reasoning_budget_tokens))
        thinking_on = bool(enable_thinking) and budget > 0
        if not thinking_on:
            target_model = (
                model_override
                if (model_override and model_override != DEFAULT_THINKING_MODEL)
                else DEFAULT_MODEL
            )
        elif model_override:
            target_model = model_override
        elif self.model == DEFAULT_MODEL:
            target_model = DEFAULT_THINKING_MODEL
        else:
            target_model = self.model

        effective_max_tokens = int(max_tokens)
        if thinking_on and effective_max_tokens <= budget:
            effective_max_tokens = budget + 512

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": sanitized,
            "temperature": 0.25,
            "max_tokens": effective_max_tokens,
            "stream": True,
            "cache_prompt": True,
            "reasoning_budget_tokens": budget if thinking_on else 0,
            "thinking_budget_tokens": budget if thinking_on else 0,
            "chat_template_kwargs": {"enable_thinking": thinking_on},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        client = self._get_http_client()
        url = f"{self.llama_swap_url}/chat/completions"

        async def _stream_once(req_payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            if not hasattr(client, "stream"):
                non_stream_payload = dict(req_payload, stream=False)
                resp = await client.post(url, json=non_stream_payload)
                if resp.status_code == 500 and len(req_payload.get("messages") or []) > 2:
                    return 500, {}
                resp.raise_for_status()
                return 200, resp.json()
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
            tc_acc: dict[int, dict[str, Any]] = {}
            timings_out: dict[str, Any] = {}
            usage_out: dict[str, Any] = {}
            tokens_streamed = False
            async with client.stream("POST", url, json=req_payload) as resp:
                if resp.status_code == 500 and len(req_payload.get("messages") or []) > 2:
                    return 500, {}
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    raw_ev = line[6:].strip()
                    if raw_ev == "[DONE]":
                        break
                    try:
                        chunk = json.loads(raw_ev)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk.get("timings"), dict):
                        timings_out = chunk["timings"]
                    if isinstance(chunk.get("usage"), dict):
                        usage_out = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    d_rc = delta.get("reasoning_content")
                    if d_rc:
                        reasoning_parts.append(str(d_rc))
                    d_tcs = delta.get("tool_calls") or []
                    for dtc in d_tcs:
                        idx = int(dtc.get("index", 0))
                        entry = tc_acc.setdefault(
                            idx,
                            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        if dtc.get("id"):
                            entry["id"] = str(dtc["id"])
                        if dtc.get("type"):
                            entry["type"] = str(dtc["type"])
                        dfn = dtc.get("function") or {}
                        if dfn.get("name"):
                            entry["function"]["name"] += str(dfn["name"])
                        if dfn.get("arguments"):
                            entry["function"]["arguments"] += str(dfn["arguments"])
                    d_txt = delta.get("content")
                    if d_txt:
                        content_parts.append(str(d_txt))
                        if stream_cb is not None and not tc_acc:
                            tokens_streamed = True
                            await stream_cb({"type": "token", "text": str(d_txt)})

            assembled_tcs = [tc_acc[k] for k in sorted(tc_acc)] if tc_acc else []
            full_content = "".join(content_parts)
            if not thinking_on and "<think>" in full_content:
                full_content = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", full_content).strip()
            return 200, {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": full_content,
                        "reasoning_content": "".join(reasoning_parts) if thinking_on else "",
                        "tool_calls": assembled_tcs,
                    }
                }],
                "timings": timings_out,
                "usage": usage_out,
                "_tokens_streamed": tokens_streamed,
            }

        status_code, result_data = await _stream_once(payload)
        if status_code == 500 and len(sanitized) > 2:
            pruned = [sanitized[0]]
            for m in sanitized[-2:]:
                if m.get("role") == "user":
                    pruned.append(m)
            if len(pruned) == 1:
                pruned.append({"role": "user", "content": "Please continue and summarize the answer."})
            retry_payload = dict(payload)
            retry_payload["messages"] = pruned
            _, result_data = await _stream_once(retry_payload)
        return result_data

    def _emit_hud(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.events is not None and hasattr(self.events, "publish"):
            try:
                res = self.events.publish(event_type, payload)
                if asyncio.iscoroutine(res):
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(res)
                    except RuntimeError:
                        res.close()
            except Exception:  # noqa: BLE001
                pass

    async def run(
        self,
        message: str,
        *,
        session_id: str = "default",
        plan_only: bool = False,
        effort: str = "auto",
        deep_budget_cap: int = EFFORT_BUDGET_DEEP,
        stream_cb: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> UnifiedRunResult:
        """Execute one user turn through the unified native tool-calling loop."""
        sid_s = str(session_id or "")
        is_fg = not (sid_s.startswith("cron:") or sid_s.startswith("goal:"))
        if is_fg and self.peak_shift is not None:
            self.peak_shift.enter()
        try:
            run_id = f"uni-{uuid.uuid4().hex[:10]}"
            self._emit_hud("agent.received", {
                "run_id": run_id,
                "session_id": session_id,
                "goal": str(message),
                "requested_backend": self.model,
            })
            prefix = self._get_or_create_session_prefix(session_id, run_id)
            history = self._session_histories.setdefault(session_id, [])
            if len(history) > 12:
                history = history[-12:]
                self._session_histories[session_id] = history

            messages: list[dict[str, Any]] = [{"role": "system", "content": prefix}]
            messages.extend(history)
            user_content = str(message)
            new_c = _extract_session_constraints(user_content)
            if new_c:
                cur_c = self._session_constraints.get(session_id) or {}
                cur_c.update(new_c)
                self._session_constraints[session_id] = cur_c
            active_c = self._session_constraints.get(session_id)
            if active_c and active_c.get("remaining_turns", 0) > 0:
                c_parts: list[str] = []
                if active_c.get("max_words"):
                    c_parts.append(f"<= {active_c['max_words']} words")
                if active_c.get("required_suffix"):
                    c_parts.append(f"end with {active_c['required_suffix']}")
                if active_c.get("forbidden_word"):
                    c_parts.append(f"never use word {active_c['forbidden_word']!r}")
                if c_parts:
                    user_content += f"\n\n[ACTIVE_CONSTRAINTS: {'; '.join(c_parts)}]"
                active_c["remaining_turns"] = int(active_c["remaining_turns"]) - 1
            if hasattr(self.tools, "match_catalog_hints"):
                hints = self.tools.match_catalog_hints(str(message), max_hints=4)
                if hints:
                    user_content += "\n\n[CATALOG_HINTS]\n" + "\n".join(hints)
            if plan_only:
                user_content = "[READ-ONLY PLAN MODE: inspect and plan only; do not mutate files or state.]\n" + user_content
            messages.append({"role": "user", "content": user_content})

            pre_ctx = HookContext(
                point=HookPoint.PRE_TURN,
                session_id=session_id,
                run_id=run_id,
                messages=messages,
            )
            pre_ctx = self.hooks.run_transform(pre_ctx)
            self.hooks.run_inspect(pre_ctx)
            # Keep index 0 frozen and cap any PRE_TURN-injected extra context <= 1400 chars (~350 tokens)
            if len(pre_ctx.messages) > len(messages):
                extra_msgs = []
                budget_chars = 1400
                for em in pre_ctx.messages[1:-1]:
                    if em in messages:
                        extra_msgs.append(em)
                    else:
                        ec = str(em.get("content") or "")
                        if budget_chars > 0 and ec:
                            trimmed = ec[:budget_chars]
                            budget_chars -= len(trimmed)
                            extra_msgs.append({**em, "content": trimmed})
                messages = [pre_ctx.messages[0], *extra_msgs, pre_ctx.messages[-1]]
            else:
                messages = pre_ctx.messages

            eff = str(effort or "auto").strip().lower()
            if eff not in {"auto", "fast", "deep"}:
                eff = "auto"
            turn_cap = max(self.max_turns, 12) if eff == "deep" else self.max_turns
            tok_cap = 1024 if eff == "deep" else 768

            return await self._execute_loop(
                run_id=run_id,
                session_id=session_id,
                user_message=str(message),
                messages=messages,
                steps=[],
                start_turn=0,
                max_turns=turn_cap,
                max_tokens=tok_cap,
                effort_mode=eff,
                deep_budget_cap=deep_budget_cap,
                plan_only=bool(plan_only),
                stream_cb=stream_cb,
            )
        finally:
            if is_fg and self.peak_shift is not None:
                self.peak_shift.exit()

    async def resume(
        self,
        run_id: str,
        *,
        stream_cb: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> UnifiedRunResult:
        """Resume an interrupted run from its WAL SQLite checkpoint."""
        ckpt = self.checkpoints.load(run_id)
        if ckpt is None:
            return UnifiedRunResult(
                run_id=run_id,
                session_id="default",
                response=f"Checkpoint not found for run_id={run_id}",
                available=False,
                degraded_reason="checkpoint_not_found",
            )
        if ckpt["status"] == "completed" and ckpt["response"]:
            return UnifiedRunResult(
                run_id=run_id,
                session_id=ckpt["session_id"],
                response=ckpt["response"],
                available=True,
                steps=ckpt["steps"],
            )
        messages = ckpt["messages"]
        user_msg = ""
        for m in reversed(messages):
            if m.get("role") == "user" and not str(m.get("content", "")).startswith("[branch_summary:"):
                user_msg = str(m.get("content") or "")
                break
        return await self._execute_loop(
            run_id=run_id,
            session_id=ckpt["session_id"],
            user_message=user_msg,
            messages=messages,
            steps=ckpt["steps"],
            start_turn=int(ckpt["step_idx"]),
            stream_cb=stream_cb,
        )

    async def _synthesize_final_prose(
        self,
        messages: list[dict[str, Any]],
        trace: list[dict[str, Any]],
        failure_ledger: list[dict[str, str]],
        *,
        reason_hint: str,
        enable_thinking: bool = False,
        model_override: Optional[str] = None,
        run_ctx: Optional[dict[str, Any]] = None,
        session_constraints: Optional[dict[str, Any]] = None,
    ) -> tuple[str, float]:
        """Run one no-tools synthesis pass (effort='off', 0 thinking) with 4-part failure explanation."""
        ctx = run_ctx or {}
        ok_tools = [f"{t.get('tool')}" for t in trace if t.get("ok")]
        worked_facts: list[str] = []
        if ok_tools:
            worked_facts.append(f"tools succeeded: {', '.join(ok_tools[-4:])}")
        for df in (ctx.get("downloaded_files") or [])[:2]:
            worked_facts.append(f"downloaded {df.get('path')} ({df.get('bytes')} bytes)")
        for wf in (ctx.get("written_files") or [])[:2]:
            worked_facts.append(f"written {wf.get('path')} ({wf.get('bytes')} bytes)")
        worked_str = "; ".join(worked_facts) if worked_facts else "none"
        last_fail = failure_ledger[-1] if failure_ledger else {}
        failed_str = str(last_fail.get("exact_error") or reason_hint)
        tried_str = str(last_fail.get("already_tried") or ", ".join(sorted({str(t.get('tool') or '') for t in trace if t.get('tool')})) or "none")

        synth_msgs = list(messages) + [{
            "role": "user",
            "content": (
                f"Execution stopped ({reason_hint}). Do NOT output JSON or tool calls. "
                "Reply in plain prose using EXACTLY these 4 crisp lines grounded only in observed facts:\n"
                "Worked: <verified facts, exit-0 outputs, or exact absolute paths, or 'none'>\n"
                "Failed: <exact error, exit code, or security guard>\n"
                "Tried: <recovery actions attempted>\n"
                "Next: <concrete recommended fix or user action>"
            ),
        }]
        llm_t0 = time.perf_counter()
        data = await self._call_llm(
            synth_msgs,
            None,
            max_tokens=1024,
            enable_thinking=False,
            reasoning_budget_tokens=EFFORT_BUDGET_OFF,
            model_override=model_override,
        )
        wall_ms = (time.perf_counter() - llm_t0) * 1000.0
        choices = data.get("choices") or []
        raw_txt = str(((choices[0].get("message") or {}).get("content") or "") if choices else "").strip()
        cleaned = _RAW_XML_STRIP_RE.sub("", _TOOL_CALL_BLOCK_RE.sub("", raw_txt)).strip()
        if cleaned and not _looks_like_raw_tool_json(cleaned):
            if all(lbl in cleaned for lbl in ("Worked:", "Failed:", "Tried:", "Next:")):
                return self._enforce_constraints_on_prose(cleaned, session_constraints), wall_ms
        # Deterministic 4-part prose fallback grounded strictly in RunContext + failure_ledger
        next_hint = str(last_fail.get("discovery_hint") or f"Inspect the error ({reason_hint}) and retry with corrected parameters.")
        fallback = (
            f"Worked: {worked_str}\n"
            f"Failed: {failed_str}\n"
            f"Tried: {tried_str}\n"
            f"Next: {next_hint}"
        )
        return self._enforce_constraints_on_prose(fallback, session_constraints), wall_ms

    @staticmethod
    def _enforce_constraints_on_prose(text: str, constraints: Optional[dict[str, Any]]) -> str:
        """Apply active session word-cap and suffix constraints to synthesized/fallback prose (#212)."""
        out = str(text or "").strip()
        if not constraints or not out:
            return out
        req_suf = str(constraints.get("required_suffix") or "").strip()
        max_w = constraints.get("max_words")
        if isinstance(max_w, int) and max_w > 0:
            words = out.split()
            reserve = 1 if req_suf else 0
            limit = max(1, max_w - reserve)
            if len(words) > limit:
                out = " ".join(words[:limit]).rstrip(".,;:")
        if req_suf and not out.endswith(req_suf):
            out = f"{out} {req_suf}".strip()
        return out

    async def _execute_loop(
        self,
        *,
        run_id: str,
        session_id: str,
        user_message: str,
        messages: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        start_turn: int,
        max_turns: Optional[int] = None,
        max_tokens: int = 768,
        effort_mode: str = "auto",
        deep_budget_cap: int = EFFORT_BUDGET_DEEP,
        enable_thinking: Optional[bool] = None,
        model_override: Optional[str] = None,
        plan_only: bool = False,
        stream_cb: Optional[Callable[[dict[str, Any]], Awaitable[None]]],
    ) -> UnifiedRunResult:
        sent_at = _now_iso()
        t_start = time.perf_counter()
        trace: list[dict[str, Any]] = []
        llm_wall_ms = 0.0
        last_cache_n: Optional[int] = None
        last_prompt_n: Optional[int] = None
        last_prompt_ms: Optional[float] = None
        last_prompt_tps: Optional[float] = None
        last_eval_tps: Optional[float] = None
        last_host_ram_pct: float = round(float(psutil.virtual_memory().percent), 1)
        final_text = ""
        seen_calls: set[tuple[str, str]] = set()
        failed_sig_counts: dict[tuple[str, str], int] = {}
        pending_error_for_lesson: Optional[tuple[str, str]] = None
        web_search_calls = 0
        dup_streak = 0
        thinking_lines: list[str] = []
        failure_ledger: list[dict[str, str]] = []
        run_ctx = _new_run_context()
        nudges_used = 0
        recovered_calls = 0
        consecutive_error_turns = 0
        masc_drift = False
        last_effort_tier = "off"
        peak_effort_tier = "off"
        effort_rank = {"off": 0, "low": 1, "medium": 2, "high": 3}
        last_budget_cap = 0
        total_reasoning_tokens = 0
        effort_history: list[dict[str, Any]] = []
        allowed_tool_names = {t["function"]["name"] for t in UNIVERSAL_TOOL_SCHEMAS}
        effective_max_turns = max_turns or self.max_turns

        try:
            for turn_idx in range(start_turn, effective_max_turns):
                total_chars = sum(len(json.dumps(m, default=str)) for m in messages)
                if total_chars > COMPACTION_CHAR_THRESHOLD:
                    comp_ctx = HookContext(
                        point=HookPoint.CONTEXT_COMPACTION,
                        session_id=session_id,
                        run_id=run_id,
                        messages=messages,
                    )
                    comp_ctx = self.hooks.run_transform(comp_ctx)
                    messages = _compact_history_in_place(comp_ctx.messages)

                if enable_thinking is not None and effort_mode == "auto":
                    turn_tier = "high" if enable_thinking else "off"
                    turn_budget = EFFORT_BUDGET_HIGH if enable_thinking else EFFORT_BUDGET_OFF
                    turn_thinking = bool(enable_thinking)
                else:
                    turn_tier, turn_budget, turn_thinking = _resolve_turn_budget(
                        effort_mode,
                        turn_idx=turn_idx,
                        consecutive_errors=consecutive_error_turns,
                        masc_drift=masc_drift,
                        deep_cap=deep_budget_cap,
                    )
                last_effort_tier = turn_tier
                if effort_rank.get(turn_tier, 0) > effort_rank.get(peak_effort_tier, 0):
                    peak_effort_tier = turn_tier
                last_budget_cap = turn_budget
                turn_had_friction = False
                turn_had_masc_drift = False

                turn_think = f"Turn {turn_idx + 1}: reasoning with {self.model} (effort={turn_tier}, budget={turn_budget})..."
                thinking_lines.append(turn_think)
                if stream_cb is not None:
                    await stream_cb({
                        "type": "thinking",
                        "turn": turn_idx + 1,
                        "effort_tier": turn_tier,
                        "budget_cap": turn_budget,
                        "text": turn_think,
                    })

                llm_t0 = time.perf_counter()
                data = await self._call_llm(
                    messages,
                    UNIVERSAL_TOOL_SCHEMAS,
                    max_tokens=max_tokens,
                    enable_thinking=turn_thinking,
                    reasoning_budget_tokens=turn_budget,
                    model_override=model_override,
                    stream_cb=stream_cb,
                )
                llm_wall_ms += (time.perf_counter() - llm_t0) * 1000.0

                timings = data.get("timings") if isinstance(data, dict) else None
                if isinstance(timings, dict):
                    last_cache_n = timings.get("cache_n")
                    last_prompt_n = timings.get("prompt_n")
                    last_prompt_ms = timings.get("prompt_ms")
                    if timings.get("prompt_per_second") is not None:
                        last_prompt_tps = round(float(timings["prompt_per_second"]), 2)
                    if timings.get("predicted_per_second") is not None:
                        last_eval_tps = round(float(timings["predicted_per_second"]), 2)
                last_host_ram_pct = round(float(psutil.virtual_memory().percent), 1)

                choices = data.get("choices") or []
                msg = (choices[0].get("message") or {}) if choices else {}
                tool_calls = msg.get("tool_calls") or []
                raw_content = str(msg.get("content") or "").strip()
                reasoning_content = str(msg.get("reasoning_content") or "").strip()
                content = raw_content
                turn_reasoning_tokens = _extract_reasoning_tokens(data, reasoning_content)
                total_reasoning_tokens += turn_reasoning_tokens
                effort_history.append({
                    "turn": turn_idx + 1,
                    "effort_tier": turn_tier,
                    "budget_cap": turn_budget,
                    "reasoning_tokens": turn_reasoning_tokens,
                })

                if not tool_calls:
                    rescued, cleaned_content, was_recovered = _recover_malformed_tool_calls(
                        raw_content,
                        reasoning_content,
                        allowed_tool_names,
                    )
                    if was_recovered and rescued:
                        tool_calls = rescued
                        content = cleaned_content
                        recovered_calls += 1
                        turn_had_friction = True
                        logger.info("recovered_tool_call=True tool=%s turn=%d", rescued[0]["function"]["name"], turn_idx + 1)
                        thinking_lines.append(f"Turn {turn_idx + 1}: rescued malformed tool call ({rescued[0]['function']['name']})")
                    else:
                        nudge = _verify_before_done(
                            cleaned_content,
                            run_ctx,
                            steps,
                            raw_content=raw_content,
                            active_constraints=self._session_constraints.get(session_id),
                        )
                        if nudge and nudges_used < 2 and (turn_idx + 1) < effective_max_turns:
                            nudges_used += 1
                            turn_had_friction = True
                            consecutive_error_turns += 1
                            thinking_lines.append(f"Turn {turn_idx + 1}: completion verifier nudge #{nudges_used}")
                            messages.append({"role": "assistant", "content": cleaned_content or raw_content})
                            messages.append({"role": "user", "content": nudge})
                            continue
                        final_text = cleaned_content
                        if _looks_like_raw_tool_json(final_text):
                            final_text, extra_ms = await self._synthesize_final_prose(
                                messages,
                                trace,
                                failure_ledger,
                                reason_hint="raw JSON guard",
                                enable_thinking=False,
                                model_override=model_override,
                                run_ctx=run_ctx,
                                session_constraints=self._session_constraints.get(session_id),
                            )
                            llm_wall_ms += extra_ms
                            last_effort_tier = "off"
                            last_budget_cap = EFFORT_BUDGET_OFF
                        final_text = _append_deterministic_sources(
                            final_text,
                            list(run_ctx.get("search_sources") or []),
                        )
                        if stream_cb is not None and final_text and not data.get("_tokens_streamed"):
                            for i in range(0, len(final_text), 48):
                                await stream_cb({"type": "token", "text": final_text[i : i + 48]})
                        elif stream_cb is not None and data.get("_tokens_streamed") and run_ctx.get("search_sources"):
                            # If tokens were already streamed without Sources:, stream the deterministic Sources footer
                            footer_only = _append_deterministic_sources(
                                cleaned_content,
                                list(run_ctx.get("search_sources") or []),
                            )
                            if len(footer_only) > len(cleaned_content):
                                await stream_cb({"type": "token", "text": footer_only[len(cleaned_content):]})
                        break

                if content:
                    thinking_lines.append(content[:300])
                    if stream_cb is not None:
                        await stream_cb({"type": "thinking", "turn": turn_idx + 1, "text": content[:300]})

                sanitized_tcs: list[dict[str, Any]] = []
                parsed_tcs: list[tuple[str, str, dict[str, Any], bool]] = []
                for tc in tool_calls:
                    tc_id = str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}")
                    fn = dict(tc.get("function") or {})
                    tool_name = str(fn.get("name") or "").strip()
                    args, args_valid = _parse_tool_call_args(fn.get("arguments"))
                    fn["arguments"] = json.dumps(args, ensure_ascii=False)
                    sanitized_tcs.append({
                        "id": tc_id,
                        "type": str(tc.get("type") or "function"),
                        "function": fn,
                    })
                    parsed_tcs.append((tc_id, tool_name, args, args_valid))

                messages.append({
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": sanitized_tcs,
                })

                exec_jobs: list[tuple[int, str, str, dict[str, Any]]] = []
                for tc_id, tool_name, args, args_valid in parsed_tcs:
                    step_id = len(steps) + len(exec_jobs) + 1
                    if not args_valid:
                        turn_had_friction = True
                        trunc_err = (
                            "Tool call JSON was truncated; write a concise script <= 20 lines "
                            "or use web_search / discover_tools."
                        )
                        thinking_lines.append(f"Step {step_id} ({tool_name}): truncated tool-call JSON rejected")
                        step_record = {
                            "id": step_id,
                            "turn": turn_idx + 1,
                            "tool": tool_name,
                            "arguments": {},
                            "status": "error",
                            "ok": False,
                            "blocked": False,
                            "duration_ms": 0.0,
                            "reason": trunc_err,
                            "effort_tier": turn_tier,
                            "budget_cap": turn_budget,
                            "reasoning_tokens": turn_reasoning_tokens,
                        }
                        steps.append(step_record)
                        trace.append({**step_record, "output_preview": trunc_err})
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": json.dumps({"ok": False, "error": trunc_err}),
                        })
                        if len(parsed_tcs) == 1:
                            messages = compact_failed_branch(messages, tool_name=tool_name, reason=trunc_err)
                        if stream_cb is not None:
                            await stream_cb({"type": "tool_done", **step_record, "output_preview": trunc_err})
                        continue
                    call_sig = (tool_name, json.dumps(args, sort_keys=True, default=str))
                    if tool_name == "web_search" and web_search_calls >= 3:
                        dup_streak += 1
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": json.dumps({
                                "ok": False,
                                "error": "web_search limit reached for this turn; synthesize your final answer or use another tool.",
                            }),
                        })
                        if dup_streak >= 2:
                            break
                        continue
                    if tool_name == "web_search":
                        web_search_calls += 1
                    if call_sig in seen_calls or failed_sig_counts.get(call_sig, 0) >= 1:
                        dup_streak += 1
                        turn_had_masc_drift = True
                        lessons = _query_common_mistakes(tool_name, tool_name)
                        failure_ledger.append({
                            "failed_step": tool_name,
                            "exact_error": "repeated identical call (MASC drift/stagnation)",
                            "already_tried": ", ".join(sorted({s["tool"] for s in steps[-4:]})),
                            "discovery_hint": "Switch to a different tool or corrected arguments, or conclude with a grounded summary.",
                        })
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": json.dumps({
                                "note": "Duplicate tool call intercepted before execution. Change tool or arguments, or conclude now.",
                                "failure_state": failure_ledger[-1],
                                "recovery_lessons": lessons,
                            }),
                        })
                        if dup_streak >= 2:
                            break
                        continue
                    seen_calls.add(call_sig)
                    dup_streak = 0
                    exec_jobs.append((step_id, tc_id, tool_name, args))

                if exec_jobs:
                    async def _run_one(job: tuple[int, str, str, dict[str, Any]]) -> tuple[dict[str, Any], float]:
                        s_id, _t_id, t_name, t_args = job
                        s_t0 = time.perf_counter()
                        self._emit_hud("agent.step_start", {
                            "run_id": run_id,
                            "session_id": session_id,
                            "step": {
                                "id": s_id,
                                "tool": t_name,
                                "title": f"{t_name} (turn {turn_idx + 1})",
                                "arguments": t_args,
                                "status": "running",
                            },
                        })
                        if stream_cb is not None:
                            await stream_cb({"type": "tool_start", "step": s_id, "tool": t_name, "arguments": t_args})
                        res_obs = await self.tools.execute(
                            t_name,
                            t_args,
                            session_id=session_id,
                            run_id=run_id,
                            plan_only=plan_only,
                        )
                        return res_obs, round((time.perf_counter() - s_t0) * 1000.0, 2)

                    if len(exec_jobs) == 1:
                        job_results = [await _run_one(exec_jobs[0])]
                    else:
                        job_results = list(await asyncio.gather(*[_run_one(j) for j in exec_jobs]))

                    for (step_id, tc_id, tool_name, args), (obs, step_ms) in zip(exec_jobs, job_results):
                        ok = bool(obs.get("ok", True)) and not bool(obs.get("blocked"))
                        blocked = bool(obs.get("blocked"))
                        rc_val = obs.get("returncode")
                        has_nonzero = rc_val is not None and int(rc_val) != 0
                        err_lower = str(obs.get("error") or obs.get("reason") or "").lower()
                        is_ref_miss = "invalid ref" in err_lower or "ref is required" in err_lower
                        is_empty_unexpected = (
                            ok
                            and not has_nonzero
                            and tool_name in {"shell", "codemode", "web_search"}
                            and not str(obs.get("stdout") or "").strip()
                            and not str(obs.get("output") or "").strip()
                            and tool_name == "web_search"
                        )
                        if not ok or has_nonzero or is_ref_miss or is_empty_unexpected:
                            turn_had_friction = True
                        if not ok and not blocked:
                            sig = (tool_name, json.dumps(args, sort_keys=True, default=str))
                            seen_calls.discard(sig)
                            failed_sig_counts[sig] = failed_sig_counts.get(sig, 0) + 1
                        state_note = _update_run_context(run_ctx, tool_name, args, obs)
                        if not ok or has_nonzero or is_ref_miss:
                            err_reason = str(obs.get("reason") or obs.get("error") or obs.get("stderr") or f"returncode={rc_val}")
                            err_ctx = HookContext(
                                point=HookPoint.TOOL_ERROR_RECOVERY,
                                session_id=session_id,
                                run_id=run_id,
                                tool_name=tool_name,
                                arguments=args,
                                result=obs,
                                error=err_reason,
                            )
                            err_ctx = self.hooks.run_transform(err_ctx)
                            self.hooks.run_inspect(err_ctx)
                            already_tried_s = ", ".join(sorted({s["tool"] for s in steps} | {tool_name}))
                            diag = _build_state_address_diagnostic(
                                tool_name, args, obs, step_id, already_tried_s
                            )
                            known_fixes = _query_common_mistakes(err_reason, tool_name)
                            if known_fixes:
                                diag["known_fixes"] = known_fixes
                            failure_ledger.append(diag)
                            if not blocked:
                                pending_error_for_lesson = (tool_name, _extract_concise_error(err_reason))
                            obs_str = json.dumps({
                                "ok": False,
                                "blocked": blocked,
                                "error": diag["exact_error"],
                                "failure_state": diag,
                            }, ensure_ascii=False)
                            messages.append({"role": "tool", "tool_call_id": tc_id, "content": obs_str})
                            if len(parsed_tcs) == 1:
                                messages = compact_failed_branch(messages, tool_name=tool_name, reason=err_reason)
                        else:
                            if pending_error_for_lesson is not None:
                                prev_tool, prev_err = pending_error_for_lesson
                                fix_target = str(args.get("command") or args.get("action") or args.get("code") or tool_name)[:140]
                                _record_verified_lesson(
                                    prev_tool,
                                    prev_err,
                                    f"{tool_name}({fix_target})",
                                    run_id=run_id,
                                )
                                pending_error_for_lesson = None
                            if state_note:
                                obs = {**obs, "run_state": state_note}
                            obs_str = json.dumps(obs, ensure_ascii=False, default=str)
                            messages.append({"role": "tool", "tool_call_id": tc_id, "content": obs_str})

                        step_record = {
                            "id": step_id,
                            "turn": turn_idx + 1,
                            "tool": tool_name,
                            "arguments": args,
                            "status": "blocked" if blocked else ("done" if (ok and not has_nonzero) else "error"),
                            "ok": ok and not has_nonzero,
                            "blocked": blocked,
                            "duration_ms": step_ms,
                            "reason": obs.get("reason") if blocked else None,
                            "effort_tier": turn_tier,
                            "budget_cap": turn_budget,
                            "reasoning_tokens": turn_reasoning_tokens,
                            "llm_cache_n": last_cache_n,
                            "llm_prompt_n": last_prompt_n,
                            "prompt_tps": last_prompt_tps,
                            "eval_tps": last_eval_tps,
                            "host_ram_pct": last_host_ram_pct,
                        }
                        steps.append(step_record)
                        trace.append({**step_record, "output_preview": obs_str[:300]})
                        self._emit_hud("agent.step_done", {
                            "run_id": run_id,
                            "session_id": session_id,
                            "step": {
                                **step_record,
                                "title": f"{tool_name} (turn {turn_idx + 1})",
                            },
                        })
                        if stream_cb is not None:
                            await stream_cb({"type": "tool_done", **step_record, "output_preview": obs_str[:300]})

                if dup_streak >= 2:
                    final_text, extra_ms = await self._synthesize_final_prose(
                        messages,
                        trace,
                        failure_ledger,
                        reason_hint="repeated identical call",
                        enable_thinking=False,
                        model_override=model_override,
                        run_ctx=run_ctx,
                        session_constraints=self._session_constraints.get(session_id),
                    )
                    llm_wall_ms += extra_ms
                    last_effort_tier = "off"
                    last_budget_cap = EFFORT_BUDGET_OFF
                    final_text = _append_deterministic_sources(final_text, list(run_ctx.get("search_sources") or []))
                    if stream_cb is not None and final_text:
                        for i in range(0, len(final_text), 48):
                            await stream_cb({"type": "token", "text": final_text[i : i + 48]})
                    break

                if turn_had_masc_drift:
                    consecutive_error_turns += 1
                    masc_drift = True
                elif turn_had_friction:
                    consecutive_error_turns += 1
                    masc_drift = False
                else:
                    consecutive_error_turns = 0
                    masc_drift = False

                self.checkpoints.save(
                    run_id=run_id,
                    session_id=session_id,
                    step_idx=turn_idx + 1,
                    status="running",
                    messages=messages,
                    steps=steps,
                    effort_tier=turn_tier,
                    peak_effort_tier=peak_effort_tier,
                    budget_cap=turn_budget,
                    reasoning_tokens=total_reasoning_tokens,
                    llm_cache_n=int(last_cache_n or 0),
                    llm_prompt_n=int(last_prompt_n or 0),
                    prompt_tps=float(last_prompt_tps or 0.0),
                    eval_tps=float(last_eval_tps or 0.0),
                    host_ram_pct=last_host_ram_pct,
                )
            else:
                final_text, extra_ms = await self._synthesize_final_prose(
                    messages,
                    trace,
                    failure_ledger,
                    reason_hint="max steps reached",
                    enable_thinking=False,
                    model_override=model_override,
                    run_ctx=run_ctx,
                    session_constraints=self._session_constraints.get(session_id),
                )
                llm_wall_ms += extra_ms
                last_effort_tier = "off"
                last_budget_cap = EFFORT_BUDGET_OFF
                final_text = _append_deterministic_sources(final_text, list(run_ctx.get("search_sources") or []))
                if stream_cb is not None and final_text:
                    for i in range(0, len(final_text), 48):
                        await stream_cb({"type": "token", "text": final_text[i : i + 48]})

        except Exception as exc:  # noqa: BLE001
            err_detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            logger.exception("UnifiedAgent run failed: %s", err_detail)
            self.checkpoints.save(
                run_id=run_id,
                session_id=session_id,
                step_idx=len(steps),
                status="error",
                messages=messages,
                steps=steps,
                response=err_detail,
                effort_tier=last_effort_tier,
                peak_effort_tier=peak_effort_tier,
                budget_cap=last_budget_cap,
                reasoning_tokens=total_reasoning_tokens,
            )
            total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
            return UnifiedRunResult(
                run_id=run_id,
                session_id=session_id,
                response=f"Unified agent error: {err_detail}",
                backend=self.model,
                model=self.model,
                available=False,
                degraded_reason=err_detail,
                steps=steps,
                trace=trace,
                timings={
                    "llm_wall_ms": round(llm_wall_ms, 2),
                    "effort_mode": effort_mode,
                    "effort_tier": last_effort_tier,
                    "final_effort_tier": last_effort_tier,
                    "peak_effort_tier": peak_effort_tier,
                    "budget_cap": last_budget_cap,
                    "reasoning_tokens": total_reasoning_tokens,
                    "effort_history": effort_history,
                    "total_ms": total_ms,
                },
                sent_at=sent_at,
                replied_at=_now_iso(),
            )

        self.checkpoints.save(
            run_id=run_id,
            session_id=session_id,
            step_idx=len(steps),
            status="completed",
            messages=messages,
            steps=steps,
            response=final_text,
            effort_tier=last_effort_tier,
            peak_effort_tier=peak_effort_tier,
            budget_cap=last_budget_cap,
            reasoning_tokens=total_reasoning_tokens,
            llm_cache_n=int(last_cache_n or 0),
            llm_prompt_n=int(last_prompt_n or 0),
            prompt_tps=float(last_prompt_tps or 0.0),
            eval_tps=float(last_eval_tps or 0.0),
            host_ram_pct=last_host_ram_pct,
        )
        self._emit_hud("agent.done", {
            "run_id": run_id,
            "session_id": session_id,
            "status": "completed",
            "final_answer": final_text,
            "effort_tier": last_effort_tier,
            "final_effort_tier": last_effort_tier,
            "peak_effort_tier": peak_effort_tier,
            "budget_cap": last_budget_cap,
            "reasoning_tokens": total_reasoning_tokens,
            "llm_cache_n": last_cache_n,
            "llm_prompt_n": last_prompt_n,
            "prompt_tps": last_prompt_tps,
            "eval_tps": last_eval_tps,
            "host_ram_pct": last_host_ram_pct,
        })

        if user_message:
            history = self._session_histories.setdefault(session_id, [])
            history.append({"role": "user", "content": user_message})
            history.append({"role": "assistant", "content": final_text})
            self._session_histories[session_id] = history[-12:]
            if self.memory is not None and hasattr(self.memory, "remember"):
                remember_kwargs = {
                    "session_id": session_id,
                    "user_input": user_message,
                    "assistant_response": final_text,
                    "metadata": {
                        "source": "unified_agent",
                        "run_id": run_id,
                        "backend": self.model,
                        "thinking": "\n".join(thinking_lines),
                        "steps": steps,
                    },
                }
                try:
                    asyncio.create_task(asyncio.to_thread(self.memory.remember, **remember_kwargs))
                except Exception:  # noqa: BLE001
                    pass

        post_ctx = HookContext(
            point=HookPoint.POST_TURN,
            session_id=session_id,
            run_id=run_id,
            result=final_text,
            metadata={"steps": steps},
        )
        self.hooks.run_inspect(post_ctx)

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        return UnifiedRunResult(
            run_id=run_id,
            session_id=session_id,
            response=final_text,
            backend=self.model,
            model=self.model,
            available=True,
            thinking="\n".join(thinking_lines),
            steps=steps,
            trace=trace,
            timings={
                "llm_wall_ms": round(llm_wall_ms, 2),
                "llm_cache_n": last_cache_n,
                "llm_prompt_n": last_prompt_n,
                "llm_prompt_ms": last_prompt_ms,
                "prompt_tps": last_prompt_tps,
                "eval_tps": last_eval_tps,
                "host_ram_pct": last_host_ram_pct,
                "effort_mode": effort_mode,
                "effort_tier": last_effort_tier,
                "final_effort_tier": last_effort_tier,
                "peak_effort_tier": peak_effort_tier,
                "budget_cap": last_budget_cap,
                "reasoning_tokens": total_reasoning_tokens,
                "effort_history": effort_history,
                "tool_calls": len(steps),
                "recovered_calls": recovered_calls,
                "nudges_used": nudges_used,
                "run_context": run_ctx,
                "total_ms": total_ms,
            },
            sent_at=sent_at,
            replied_at=_now_iso(),
        )
