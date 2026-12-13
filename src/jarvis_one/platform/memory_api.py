"""
Unified Memory API — Phase 3.

Single interface across all JARVIS ONE memory tiers:

  working   → WorkingMemory   (RAM + TTL scratchpad)
  episodic  → SQLite + Chroma (recent conversations, time-indexed)
  semantic  → MemoryModule/Chroma + SemanticStore (long-term facts, vector search)
  graph     → KnowledgeGraph  (entities & relationships)
  core      → JSON            (identity, directives, preferences)

Every call is atomic per tier: a failure in one tier never wipes another.
All storage is 100% local. Zero cloud dependencies.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from jarvis_one.platform.paths import (
    DATA_DIR,
    MEMORY_EMBEDDER_DIR,
    REPO_ROOT,
    local_model_dir,
)
from jarvis_one.memory.unified_memory import UnifiedMemory
from jarvis_one.memory.working_memory import WorkingMemory
from jarvis_one.memory.episodic_store import EpisodicStore
from jarvis_one.memory.semantic_store import SemanticStore
from jarvis_one.memory.knowledge_graph import KnowledgeGraph
from jarvis_one.memory.memory_module import MemoryModule
from jarvis_one.memory.memory_decision_engine import MemoryDecisionEngine, ExtractedFact, MemoryAction
from jarvis_one.core.errors import get_logger

logger = get_logger()


@dataclass
class MemoryItem:
    """A single retrievable memory."""
    id: str
    tier: str                 # working | episodic | semantic | graph | core
    content: str
    summary: str
    timestamp: str
    session_id: str
    metadata: dict[str, Any] = field(default_factory=dict)
    relevance: float = 0.0


def _embedding_model_path(memory_cfg: dict[str, Any]) -> Optional[Path]:
    """Resolve the embedding model from disk; downloading is opt-in only.

    Returns a local directory when one exists, the configured hub id only when
    `memory.allow_model_download` is true, and None otherwise.
    """
    configured = str(memory_cfg.get("embedding_model") or "").strip()
    candidates: list[Path] = []
    if configured:
        path = Path(configured)
        candidates.append(path if path.is_absolute() else REPO_ROOT / path)
    candidates.append(MEMORY_EMBEDDER_DIR)

    local = local_model_dir(*candidates)
    if local is not None:
        return local
    if bool(memory_cfg.get("allow_model_download", False)):
        # Explicit opt-in: this may fetch the model from Hugging Face.
        return Path(configured or "all-MiniLM-L6-v2")
    return None


class MemoryAPI:
    """
    Unified memory interface. Plugins and the agent call this instead of
    touching SQLite/Chroma/JSON directly.
    """

    # ── lifecycle ──────────────────────────────────────────────────────────

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        settings = settings or {}
        memory_cfg = settings.get("memory", {})

        persist_dir = Path(
            memory_cfg.get("persist_directory", DATA_DIR / "memory")
        )
        persist_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()

        # Core (JSON)
        self.core = UnifiedMemory(persist_dir=str(persist_dir / "core"))

        # Working (RAM + TTL)
        self.working = WorkingMemory(
            persist_dir=str(persist_dir / "working"),
            default_ttl=memory_cfg.get("recall_max_turns", 50) * 60.0,
        )

        # Episodic (SQLite conversations + Chroma temporal)
        self.episodic_db = persist_dir / "episodic.sqlite"
        self._init_episodic_db()
        try:
            self.episodic_vec = EpisodicStore(
                persist_dir=str(persist_dir / "episodic_chroma")
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Episodic vector store unavailable: %s", exc)
            self.episodic_vec = None

        # Semantic facts (SQLite) + archival vectors (Chroma)
        self.semantic = SemanticStore(db_path=str(persist_dir / "semantic.sqlite"))
        embedder = _embedding_model_path(memory_cfg)
        if embedder is None:
            logger.warning(
                "Archival vector store disabled: no local embedding model at %s. "
                "Set memory.embedding_model or memory.allow_model_download: true "
                "to opt in.",
                MEMORY_EMBEDDER_DIR,
            )
            self.archival = None
        else:
            try:
                self.archival = MemoryModule(
                    persist_directory=str(persist_dir / "archival_chroma"),
                    embedding_model_path=str(embedder),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Archival vector store unavailable: %s", exc)
                self.archival = None

        # Graph
        try:
            self.graph = KnowledgeGraph(
                persist_path=str(persist_dir / "knowledge_graph.json")
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Knowledge graph unavailable: %s", exc)
            self.graph = None

        # Fact extraction (LLM-backed, degrades to keyword heuristics)
        self.decision_engine = MemoryDecisionEngine(
            persist_dir=str(persist_dir / "facts")
        )

        # Stats
        self._stats: dict[str, int] = {
            "stored": 0,
            "recalled": 0,
            "forgotten": 0,
            "consolidated": 0,
        }

        logger.info("MemoryAPI initialized at %s", persist_dir)

    # ── internal helpers ──────────────────────────────────────────────────

    def _init_episodic_db(self) -> None:
        conn = sqlite3.connect(str(self.episodic_db))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id TEXT UNIQUE NOT NULL,
                session_id TEXT NOT NULL,
                user_input TEXT NOT NULL,
                assistant_response TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                metadata TEXT DEFAULT '{}'
            )
            """
        )
        # Schema migration: add memory_id column to legacy tables that lack it.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        if "memory_id" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN memory_id TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_session ON conversations(session_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_memory_id ON conversations(memory_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_time ON conversations(timestamp)"
        )
        conn.commit()
        conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    # ── public API ─────────────────────────────────────────────────────────

    def remember(
        self,
        session_id: str,
        user_input: str,
        assistant_response: str,
        facts: Optional[list[dict[str, Any]]] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> str:
        """
        Store a conversation turn across working + episodic + archival tiers.
        Returns the memory id.
        """
        memory_id = uuid.uuid4().hex
        ts = self._now()
        meta = metadata or {}

        with self._lock:
            # 1. Working memory (TTL scratchpad)
            try:
                self.working._items[memory_id] = None  # type: ignore[attr-defined]
                # WorkingMemory uses WorkingMemoryItem; store a lightweight entry
                from jarvis_one.memory.working_memory import WorkingMemoryItem

                self.working._items[memory_id] = WorkingMemoryItem(  # type: ignore[attr-defined]
                    key=memory_id,
                    content=f"USER: {user_input}\nASSISTANT: {assistant_response}",
                    category="conversation",
                    importance=0.5,
                    task_id=session_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Working memory write skipped: %s", exc)

            # 2. Episodic (SQLite)
            try:
                conn = sqlite3.connect(str(self.episodic_db))
                conn.execute(
                    "INSERT INTO conversations "
                    "(memory_id, session_id, user_input, assistant_response, timestamp, metadata) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (memory_id, session_id, user_input, assistant_response, ts, json.dumps(meta)),
                )
                conn.commit()
                conn.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Episodic SQLite write failed: %s", exc)

            # 2b. Episodic vector (Chroma temporal)
            if self.episodic_vec is not None:
                try:
                    self.episodic_vec.store_episode(  # type: ignore[attr-defined]
                        episode_id=memory_id,
                        text=f"{user_input} | {assistant_response}",
                        metadata={"session_id": session_id, "id": memory_id, **meta},
                        importance=0.5,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Episodic vector write skipped: %s", exc)

            # 3. Semantic facts (if provided)
            if facts:
                for fact in facts:
                    try:
                        self.semantic.add_fact(  # type: ignore[attr-defined]
                            category=fact.get("category", "general"),
                            key=fact["key"],
                            value=fact["value"],
                            confidence=fact.get("confidence", 1.0),
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Semantic fact write skipped: %s", exc)

            # 4. Archival (Chroma semantic)
            if self.archival is not None:
                try:
                    self.archival.store_conversation(  # type: ignore[attr-defined]
                        user_msg=user_input,
                        assistant_msg=assistant_response,
                        metadata={"session_id": session_id, "id": memory_id},
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Archival write skipped: %s", exc)

            self._stats["stored"] += 1

        logger.debug("remembered %s for session %s", memory_id, session_id)
        return memory_id

    def recall(
        self,
        session_id: str,
        query: str,
        top_k: int = 5,
        tier: str = "all",
    ) -> list[MemoryItem]:
        """
        Retrieve relevant memories for a query across tiers.
        """
        results: list[MemoryItem] = []
        seen_ids: set[str] = set()

        with self._lock:
            # Episodic (SQLite recent + keyword match)
            if tier in {"all", "episodic"}:
                try:
                    conn = sqlite3.connect(str(self.episodic_db))
                    conn.row_factory = sqlite3.Row
                    rows = conn.execute(
                        """
                        SELECT memory_id, id, user_input, assistant_response, timestamp, metadata
                        FROM conversations
                        WHERE session_id = ?
                          AND (user_input LIKE ? OR assistant_response LIKE ?)
                        ORDER BY timestamp DESC
                        LIMIT ?
                        """,
                        (session_id, f"%{query}%", f"%{query}%", top_k),
                    ).fetchall()
                    conn.close()
                    for r in rows:
                        mid = r["memory_id"] or str(r["id"])
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="episodic",
                                content=f"{r['user_input']} | {r['assistant_response']}",
                                summary=r["user_input"][:120],
                                timestamp=r["timestamp"],
                                session_id=session_id,
                                metadata=json.loads(r["metadata"] or "{}"),
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Episodic recall failed: %s", exc)

            # Episodic vector (Chroma semantic)
            if tier in {"all", "episodic"} and self.episodic_vec is not None:
                try:
                    hits = self.episodic_vec.search_episodes(  # type: ignore[attr-defined]
                        query=query, limit=max(top_k * 3, top_k)
                    )
                    added = 0
                    for h in hits:
                        mid = h.get("id")
                        if mid in seen_ids:
                            continue
                        metadata = h.get("metadata", {}) or {}
                        hit_session = metadata.get("session_id")
                        # Never leak another session's turns into this one.
                        if hit_session and hit_session != session_id:
                            continue
                        seen_ids.add(mid)
                        # distance -> similarity (lower distance = higher relevance)
                        dist = h.get("distance", 0.0)
                        relevance = max(0.0, 1.0 - dist)
                        results.append(
                            MemoryItem(
                                id=str(mid),
                                tier="episodic",
                                content=h.get("text", ""),
                                summary=h.get("text", "")[:120],
                                timestamp=self._now(),
                                session_id=session_id,
                                metadata=metadata,
                                relevance=relevance,
                            )
                        )
                        added += 1
                        if added >= top_k:
                            break
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Episodic vector recall skipped: %s", exc)

            # Semantic facts
            if tier in {"all", "semantic"}:
                try:
                    for fact in self.semantic.get_facts():  # type: ignore[attr-defined]
                        mid = f"fact:{fact['category']}:{fact['key']}"
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="semantic",
                                content=f"{fact['key']}: {fact['value']}",
                                summary=fact["value"][:120],
                                timestamp=str(fact.get("timestamp", self._now())),
                                session_id=session_id,
                                metadata={
                                    "category": fact["category"],
                                    "confidence": fact["confidence"],
                                },
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Semantic recall failed: %s", exc)

            # Archival vectors
            if tier in {"all", "semantic"} and self.archival is not None:
                try:
                    hits = self.archival.retrieve_similar(  # type: ignore[attr-defined]
                        query=query, top_k=top_k
                    )
                    for h in hits:
                        mid = h.id
                        if mid in seen_ids:
                            continue
                        metadata = h.metadata or {}
                        hit_session = metadata.get("session_id")
                        if hit_session and hit_session != session_id:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=str(mid),
                                tier="semantic",
                                content=h.content,
                                summary=h.content[:120],
                                timestamp=h.timestamp or self._now(),
                                session_id=session_id,
                                metadata=metadata,
                                relevance=h.relevance_score,
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Archival recall skipped: %s", exc)

            # Graph
            if tier in {"all", "graph"} and self.graph is not None:
                try:
                    nodes = self.graph.search_entities(  # type: ignore[attr-defined]
                        query=query, limit=top_k
                    )
                    for n in nodes:
                        mid = f"graph:{n.id}"
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="graph",
                                content=n.name,
                                summary=n.name[:120],
                                timestamp=n.created_at or self._now(),
                                session_id=session_id,
                                metadata=asdict(n),
                                relevance=0.8,
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Graph recall skipped: %s", exc)

            # Core memory
            if tier in {"all", "core"}:
                try:
                    core = getattr(self.core, "core_memory", {}) or {}
                    for k, v in core.items():
                        mid = f"core:{k}"
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="core",
                                content=f"{k}: {v}",
                                summary=str(v)[:120],
                                timestamp=self._now(),
                                session_id=session_id,
                                metadata={"key": k},
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Core recall skipped: %s", exc)

        # Sort by relevance desc, then timestamp desc
        results.sort(key=lambda m: (m.relevance, m.timestamp), reverse=True)
        self._stats["recalled"] += 1
        return results[:top_k]

    def forget(self, session_id: str, memory_id: str) -> bool:
        """Delete a specific memory across tiers. Returns True if anything removed."""
        removed = False
        with self._lock:
            # Episodic SQLite
            try:
                conn = sqlite3.connect(str(self.episodic_db))
                cur = conn.execute(
                    "DELETE FROM conversations WHERE memory_id = ? AND session_id = ?",
                    (memory_id, session_id),
                )
                conn.commit()
                if cur.rowcount:
                    removed = True
                conn.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Episodic forget skipped: %s", exc)

            # Episodic vector
            if self.episodic_vec is not None:
                try:
                    if self.episodic_vec.delete_episode(memory_id):  # type: ignore[attr-defined]
                        removed = True
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Episodic vector forget skipped: %s", exc)

            # Working memory
            try:
                if memory_id in self.working._items:  # type: ignore[attr-defined]
                    del self.working._items[memory_id]  # type: ignore[attr-defined]
                    removed = True
            except Exception as exc:  # noqa: BLE001
                logger.debug("Working forget skipped: %s", exc)

            # Semantic fact (parse fact:category:key)
            try:
                if memory_id.startswith("fact:"):
                    _, category, key = memory_id.split(":", 2)
                    if self.semantic.delete_fact(category, key):  # type: ignore[attr-defined]
                        removed = True
            except Exception as exc:  # noqa: BLE001
                logger.debug("Semantic forget skipped: %s", exc)

            if removed:
                self._stats["forgotten"] += 1
        return removed

    def consolidate(self, session_id: str) -> dict[str, Any]:
        """
        Summarize older turns in a session into semantic facts + archival.
        Returns a summary dict. Safe to run repeatedly.
        """
        summary: dict[str, Any] = {
            "session_id": session_id,
            "turns_processed": 0,
            "facts_extracted": 0,
            "errors": [],
        }

        with self._lock:
            # Pull recent turns for this session
            try:
                conn = sqlite3.connect(str(self.episodic_db))
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT user_input, assistant_response, timestamp
                    FROM conversations
                    WHERE session_id = ?
                    ORDER BY timestamp DESC
                    LIMIT 100
                    """,
                    (session_id,),
                ).fetchall()
                conn.close()
            except Exception as exc:  # noqa: BLE001
                summary["errors"].append(f"episodic read: {exc}")
                return summary

            turns = [
                f"USER: {r['user_input']}\nASSISTANT: {r['assistant_response']}"
                for r in rows
            ]
            summary["turns_processed"] = len(turns)

            if not turns:
                return summary

            # Combine into one text for fact extraction
            combined = "\n".join(turns)

            # Try LLM-backed extraction via decision engine, fallback to keyword heuristics
            extracted: list[ExtractedFact] = []
            try:
                extracted = self.decision_engine.extract_facts(  # type: ignore[attr-defined]
                    combined
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("LLM fact extraction failed, using heuristics: %s", exc)
                extracted = self._heuristic_facts(combined)

            # Persist extracted facts
            for fact in extracted:
                try:
                    self.semantic.add_fact(  # type: ignore[attr-defined]
                        category=fact.category,
                        key=fact.key,
                        value=fact.value,
                        confidence=fact.confidence,
                    )
                    summary["facts_extracted"] += 1
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"fact persist {fact.key}: {exc}")

            # Archive the consolidated turn text
            if self.archival is not None:
                try:
                    self.archival.add_memory(  # type: ignore[attr-defined]
                        content=combined[:4000],
                        role="consolidation",
                        metadata={"session_id": session_id, "turns": len(turns)},
                    )
                except Exception as exc:  # noqa: BLE001
                    summary["errors"].append(f"archival: {exc}")

            self._stats["consolidated"] += 1

        logger.info(
            "Consolidated session %s: %d turns, %d facts",
            session_id,
            summary["turns_processed"],
            summary["facts_extracted"],
        )
        return summary

    def profile(self, user_id: str = "default_user") -> dict[str, Any]:
        """Return the user profile: core facts + preferences + graph entities."""
        profile: dict[str, Any] = {
            "user_id": user_id,
            "core": {},
            "facts": [],
            "entities": [],
            "stats": dict(self._stats),
        }

        with self._lock:
            # Core memory
            try:
                core = getattr(self.core, "core_memory", {}) or {}
                profile["core"] = dict(core)
            except Exception as exc:  # noqa: BLE001
                profile["core"] = {"_error": str(exc)}

            # Semantic facts
            try:
                profile["facts"] = self.semantic.get_facts()  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                profile["facts"] = [{"_error": str(exc)}]

            # Graph entities
            try:
                kg_entities = self.graph.query("", limit=50)  # type: ignore[attr-defined]
                profile["entities"] = [asdict(e) for e in kg_entities]
            except Exception as exc:  # noqa: BLE001
                profile["entities"] = [{"_error": str(exc)}]

        return profile

    # ── heuristics fallback ───────────────────────────────────────────────

    @staticmethod
    def _heuristic_facts(text: str) -> list[ExtractedFact]:
        """Cheap keyword-based fact extraction when the LLM engine is unavailable."""
        facts: list[ExtractedFact] = []
        lower = text.lower()
        import re

        # Name
        m = re.search(r"my name is ([A-Z][a-z]+)", text)
        if m:
            facts.append(ExtractedFact(key="user_name", value=m.group(1), category="personal"))

        # Location
        m = re.search(r"i (live|am) in ([A-Z][a-z]+(?: [A-Z][a-z]+)?)", text)
        if m:
            facts.append(ExtractedFact(key="user_location", value=m.group(2), category="personal"))

        # Preferences (simple "i like X" / "i prefer X")
        for m in re.finditer(r"i (like|prefer) ([a-z0-9 ]+)", lower):
            val = m.group(2).strip()
            if len(val) > 2:
                facts.append(
                    ExtractedFact(
                        key=f"pref_{val.replace(' ', '_')[:30]}",
                        value=val,
                        category="preference",
                        confidence=0.6,
                    )
                )
        return facts

    # ── introspection ─────────────────────────────────────────────────────

    def health(self) -> dict[str, Any]:
        """Return per-tier health for diagnostics."""
        return {
            "working": "ok",
            "episodic_sqlite": self.episodic_db.exists(),
            "episodic_vector": self.episodic_vec is not None,
            "semantic_sqlite": True,
            "archival_vector": self.archival is not None,
            "graph": self.graph is not None,
            "stats": dict(self._stats),
        }
