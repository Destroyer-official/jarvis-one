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
from datetime import datetime, timedelta, timezone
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
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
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

    def get_recent(self, *, limit: int = 5, since_hours: Optional[float] = None) -> list[dict[str, Any]]:
        """Return recent compiled working briefs, optionally bounded by UTC age."""
        cap = max(1, min(int(limit or 5), 50))
        clauses: list[str] = []
        params: list[Any] = []
        if since_hours is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(hours=max(0.0, float(since_hours)))
            clauses.append("created_at >= ?")
            params.append(cutoff.isoformat())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(cap)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, brief, source_mode, fact_count, procedure_count, reflexion_count, created_at "
                f"FROM working_brief {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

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

    @staticmethod
    def merge_working_brief_deltas(existing_brief: str, delta_lines: list[str], *, max_chars: int = 1800) -> str:
        """ACE pattern: merge new delta bullets into `<working_brief>` without lossy full rewrites."""
        raw = str(existing_brief or "").strip()
        kept: list[str] = []
        seen: set[str] = set()
        for line in raw.splitlines():
            s = line.strip()
            if not s or s in {"<working_brief>", "</working_brief>"}:
                continue
            key = s.lower()
            if key not in seen:
                seen.add(key)
                kept.append(s)
        for d in delta_lines:
            s = str(d or "").strip()
            if not s:
                continue
            bullet = s if s.startswith(("-", "Facts:", "Verified Skills:", "Lessons", "Activity:", "Triples:", "Overrides:")) else f"- {s}"
            key = bullet.lower()
            if key not in seen:
                seen.add(key)
                kept.append(bullet)
        body = "\n".join(kept)
        if len(body) > max_chars - 40:
            body = body[-(max_chars - 40):]
        return f"<working_brief>\n{body}\n</working_brief>"

    def consolidate_and_maintain(
        self,
        memory: Any = None,
        *,
        timeline: Any = None,
        biomimetic: Any = None,
        audit_db: Optional[Path] = None,
        max_audit_rows: int = 5000,
    ) -> dict[str, Any]:
        """6-layer idle Sleep-Time maintenance: experience+timeline ACE deltas, HGP triples, Foresight expiry, decay, audit rotation & PRAGMA optimize."""
        bio = biomimetic or (getattr(memory, "biomimetic", None) if memory is not None else None)
        deltas: list[str] = []
        triples_added = 0
        links_added = 0
        expired_count = 0
        audit_rotated = 0
        decay_res: dict[str, Any] = {}
        timeline_pruned = 0

        # 1a. Distill recent semantic facts into ACE deltas + HGP triples
        if memory is not None:
            sem = getattr(memory, "semantic", None)
            if sem is not None and hasattr(sem, "get_facts"):
                try:
                    for f in list(sem.get_facts() or [])[:12]:
                        cat = str(f.get("category") or "general")
                        k = str(f.get("key") or "").strip()
                        v = str(f.get("value") or "").strip()
                        if not (k and v):
                            continue
                        deltas.append(f"- [{cat}] {k}: {v[:120]}")
                        if bio is not None and hasattr(bio, "add_triple"):
                            subj = "user" if cat.lower() in {"personal", "user", "identity", "preference"} else cat
                            tr = bio.add_triple(subj, k.upper(), v, wing="global_user", source_agent="sleep_compute", trust_ring=1)
                            if tr.get("ok") and not tr.get("deduplicated") and not tr.get("blocked"):
                                triples_added += 1
                except Exception:  # noqa: BLE001
                    pass

        # 1b. Distill recent biomimetic experience nodes (Ring 0/1 only — never Ring 3 external)
        if bio is not None:
            try:
                with bio._connect() as conn:
                    exp_rows = conn.execute(
                        "SELECT entity, slot, content FROM nodes "
                        "WHERE network = 'experience' AND superseded_at IS NULL AND quarantined = 0 AND trust_ring <= 1 "
                        "ORDER BY id DESC LIMIT 6"
                    ).fetchall()
                for er in exp_rows:
                    txt = str(er["content"] or "").strip()[:120]
                    if txt:
                        deltas.append(f"- [exp] {txt}")
                        ent = str(er["entity"] or "").strip()
                        slt = str(er["slot"] or "").strip()
                        if ent and slt and hasattr(bio, "add_triple"):
                            tr = bio.add_triple(ent, slt.upper(), txt, wing="global_user", source_agent="sleep_compute", trust_ring=1)
                            if tr.get("ok") and not tr.get("deduplicated") and not tr.get("blocked"):
                                triples_added += 1
            except Exception:  # noqa: BLE001
                pass

        if timeline is not None and hasattr(timeline, "search"):
            try:
                recent_ev = timeline.search("", limit=10)
                seen_procs: list[str] = []
                for ev in recent_ev:
                    proc = str(ev.get("process") or "").strip()
                    if proc and proc not in seen_procs:
                        seen_procs.append(proc)
                if seen_procs:
                    deltas.append(f"- Activity: recent apps={', '.join(seen_procs[:5])}")
                if hasattr(timeline, "prune_old"):
                    timeline_pruned = int((timeline.prune_old() or {}).get("pruned") or 0)
            except Exception:  # noqa: BLE001
                pass

        # 2. Two-stage consolidation: reinforce co-occurring active nodes, expire Foresight, apply decay
        if bio is not None:
            now_iso = datetime.now(timezone.utc).isoformat()
            try:
                with bio._connect() as conn:
                    # Expire past valid_until Foresight rows safely (soft supersede)
                    cur_n = conn.execute(
                        "UPDATE nodes SET superseded_at = ? WHERE superseded_at IS NULL AND valid_until IS NOT NULL AND valid_until <= ?",
                        (now_iso, now_iso),
                    )
                    cur_t = conn.execute(
                        "UPDATE triples SET superseded_at = ? WHERE superseded_at IS NULL AND valid_until IS NOT NULL AND valid_until <= ?",
                        (now_iso, now_iso),
                    )
                    expired_count = int(cur_n.rowcount or 0) + int(cur_t.rowcount or 0)

                    # Add associative links between newest active nodes sharing an entity
                    active_nodes = conn.execute(
                        "SELECT id, entity FROM nodes WHERE superseded_at IS NULL AND quarantined = 0 AND entity != '' ORDER BY id DESC LIMIT 40"
                    ).fetchall()
                    by_ent: dict[str, list[int]] = {}
                    for r in active_nodes:
                        by_ent.setdefault(str(r["entity"]).lower(), []).append(int(r["id"]))
                    for _ent, ids in by_ent.items():
                        if len(ids) >= 2:
                            a, b = ids[0], ids[1]
                            exists = conn.execute(
                                "SELECT 1 FROM edges WHERE (src_id = ? AND dst_id = ?) OR (src_id = ? AND dst_id = ?) LIMIT 1",
                                (a, b, b, a),
                            ).fetchone()
                            if exists is None:
                                conn.execute(
                                    "INSERT INTO edges (src_id, dst_id, edge_type, weight, note, created_at) VALUES (?, ?, 'semantic', 0.8, 'sleep_consolidate', ?)",
                                    (a, b, now_iso),
                                )
                                links_added += 1
                    conn.execute("PRAGMA optimize")
            except Exception:  # noqa: BLE001
                pass
            try:
                decay_res = bio.apply_decay()
            except Exception:  # noqa: BLE001
                decay_res = {}

        # 3. Save merged ACE <working_brief> delta
        latest = self.get_latest()
        merged_brief = self.merge_working_brief_deltas(latest.get("brief", ""), deltas)
        saved = self.save_brief(merged_brief, source_mode="sleep_ace_delta", fact_count=len(deltas))

        # 4. Safe audit log rotation (keep newest max_audit_rows) & PRAGMA optimize
        target_audit = Path(audit_db) if audit_db else (DATA_DIR / "logs" / "audit.sqlite")
        if target_audit.is_file():
            try:
                acon = sqlite3.connect(str(target_audit), timeout=10.0)
                acon.execute("PRAGMA journal_mode=WAL")
                acon.execute("PRAGMA busy_timeout=5000")
                cur = acon.execute(
                    "DELETE FROM audit_events WHERE id NOT IN (SELECT id FROM audit_events ORDER BY id DESC LIMIT ?)",
                    (max(100, int(max_audit_rows)),),
                )
                audit_rotated = int(cur.rowcount or 0)
                acon.commit()
                acon.execute("PRAGMA optimize")
                acon.close()
            except Exception:  # noqa: BLE001
                pass

        with self._connect() as conn:
            conn.execute("PRAGMA optimize")

        # 5. GUI-HARVEST recurring failure scan during idle maintenance (zero GPU cost)
        gui_harvest_report: dict[str, Any] = {}
        try:
            from .critic_harness import HarnessEvolver  # noqa: PLC0415

            gui_harvest_report = HarnessEvolver().propose_gui_harvest_updates(min_occurrences=2)
        except Exception:  # noqa: BLE001
            gui_harvest_report = {}

        # 6. Auto-mine failed critic_events into 80/20 GEPA eval pool (zero GPU cost)
        critic_mined: dict[str, Any] = {}
        try:
            from .self_evolution import mine_critic_evals  # noqa: PLC0415

            critic_mined = mine_critic_evals(limit=30, holdout_ratio=0.2)
        except Exception:  # noqa: BLE001
            critic_mined = {}

        return {
            "ok": True,
            "brief_id": saved["id"],
            "deltas_merged": len(deltas),
            "triples_added": triples_added,
            "links_added": links_added,
            "foresight_expired": expired_count,
            "timeline_pruned": timeline_pruned,
            "audit_rotated": audit_rotated,
            "decay": decay_res,
            "gui_harvest": gui_harvest_report,
            "critic_evals_mined": int(critic_mined.get("total_mined") or 0),
        }
