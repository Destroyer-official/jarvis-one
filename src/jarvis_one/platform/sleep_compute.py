"""Sleep-Time Compute engine for JARVIS ONE.

Decouples heavy reflection from live response latency:
  * During idle time (or on explicit trigger via `POST /api/sleep/run`), reads
    recent semantic facts, procedural playbooks, and Reflexion critiques from
    memory and compiles a compact `~300`-token `<working_brief>` stored in SQLite.
  * When an optional LLM router (`models`) is passed, synthesizes the brief with
    the stronger model (`gguf-brain`/`gguf-coder`); otherwise builds a clean,
    deterministic structured brief with zero GPU cost.
  * Fast live models (`MiniCPM5-1B` / `LFM3-1.7B`) automatically read this
    pre-computed `<working_brief>` for sharper context at minimal token cost.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .paths import DATA_DIR


class SleepTimeCompute:
    """Persistent SQLite `<working_brief>` compiler and store."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "working_brief.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS working_brief (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    brief TEXT NOT NULL,
                    source_mode TEXT NOT NULL,
                    fact_count INTEGER DEFAULT 0,
                    procedure_count INTEGER DEFAULT 0,
                    reflexion_count INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )

    def get_latest(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, brief, source_mode, fact_count, procedure_count, reflexion_count, created_at "
                "FROM working_brief ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return {"available": False, "brief": "", "created_at": None}
        return {"available": True, **dict(row)}

    def save_brief(
        self,
        brief: str,
        *,
        source_mode: str = "deterministic",
        fact_count: int = 0,
        procedure_count: int = 0,
        reflexion_count: int = 0,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        text = str(brief or "").strip()[:1800]
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO working_brief (brief, source_mode, fact_count, procedure_count, reflexion_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (text, source_mode, int(fact_count), int(procedure_count), int(reflexion_count), now),
            )
            bid = int(cur.lastrowid or 0)
        return {
            "available": True,
            "id": bid,
            "brief": text,
            "source_mode": source_mode,
            "fact_count": int(fact_count),
            "procedure_count": int(procedure_count),
            "reflexion_count": int(reflexion_count),
            "created_at": now,
        }

    def compile_deterministic(self, memory: Any) -> dict[str, Any]:
        """Compile a clean ~300-token `<working_brief>` from live memory tiers with zero LLM cost."""
        facts: list[dict[str, Any]] = []
        procedures: list[dict[str, Any]] = []
        reflexions: list[dict[str, Any]] = []
        if memory is not None:
            sem = getattr(memory, "semantic", None)
            if sem is not None and hasattr(sem, "get_facts"):
                try:
                    facts = list(sem.get_facts() or [])
                except Exception:  # noqa: BLE001
                    facts = []
            if hasattr(memory, "recall_procedures"):
                try:
                    procedures = list(memory.recall_procedures("", top_k=6) or [])
                except Exception:  # noqa: BLE001
                    procedures = []
            if hasattr(memory, "recall_reflexions"):
                try:
                    reflexions = list(memory.recall_reflexions("", top_k=6) or [])
                except Exception:  # noqa: BLE001
                    reflexions = []

        lines = ["<working_brief>"]
        if facts:
            lines.append("Facts:")
            for f in facts[:12]:
                lines.append(f"- [{f.get('category', 'general')}] {f.get('key')}: {str(f.get('value', ''))[:120]}")
        if procedures:
            lines.append("Verified Skills:")
            for p in procedures[:5]:
                raw_chain = [str(x) for x in (p.get("tool_chain") or [])]
                dedup_chain: list[str] = []
                for step_name in raw_chain:
                    if not dedup_chain or dedup_chain[-1] != step_name:
                        dedup_chain.append(step_name)
                if not dedup_chain:
                    continue
                lines.append(f"- {p.get('name') or p.get('trigger')}: {' -> '.join(dedup_chain[:6])}")
        if reflexions:
            lines.append("Lessons to Avoid Repeating:")
            seen_lessons: set[str] = set()
            for r in reflexions:
                msg = str(r.get("lesson") or r.get("rule") or r.get("error") or "").strip()[:120]
                if not msg:
                    continue
                key = f"{r.get('tool', 'tool')}:{msg.lower()}"
                if key in seen_lessons:
                    continue
                seen_lessons.add(key)
                lines.append(f"- [{r.get('tool', 'tool')}] {msg}")
                if len(seen_lessons) >= 5:
                    break
        if len(lines) == 1:
            lines.append("No long-term facts, procedures, or lessons recorded yet.")
        lines.append("</working_brief>")
        return self.save_brief(
            "\n".join(lines),
            source_mode="deterministic",
            fact_count=len(facts),
            procedure_count=len(procedures),
            reflexion_count=len(reflexions),
        )

    async def compile_with_llm(self, memory: Any, models: Any) -> dict[str, Any]:
        """Use heavier local LLM during idle time to synthesize a sharper `<working_brief>`."""
        base = self.compile_deterministic(memory)
        if models is None or not hasattr(models, "generate"):
            return base
        prompt = (
            "Distill the following JARVIS memory state into a concise <working_brief> (~150-250 words) "
            "highlighting active facts, user preferences, verified multi-step workflows, and failure lessons. "
            "Do NOT invent any facts.\n\n" + base["brief"]
        )
        try:
            res = await models.generate(
                prompt,
                system="You are JARVIS Sleep-Time Compute synthesizer. Output concise bullet points only.",
                temperature=0.1,
                max_tokens=400,
                smart=True,
                task_hint="summary",
            )
            content = str(res.get("content") or "").strip()
            if content:
                wrapped = content if "<working_brief>" in content else f"<working_brief>\n{content}\n</working_brief>"
                return self.save_brief(
                    wrapped,
                    source_mode=f"llm:{res.get('backend') or 'auto'}",
                    fact_count=base["fact_count"],
                    procedure_count=base["procedure_count"],
                    reflexion_count=base["reflexion_count"],
                )
        except Exception:  # noqa: BLE001
            pass
        return base
