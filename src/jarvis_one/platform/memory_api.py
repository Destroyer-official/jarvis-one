"""
Unified Memory API — Phase 3.

Single interface across all JARVIS ONE memory tiers:

  working   → WorkingMemory   (RAM + TTL scratchpad)
  episodic  → SQLite + sqlite-vec (recent conversations, time-indexed)
  semantic  → MemoryModule/sqlite-vec + SemanticStore (long-term facts, vector search)
  graph     → KnowledgeGraph  (entities & relationships)
  core      → JSON            (identity, directives, preferences)

Every call is atomic per tier: a failure in one tier never wipes another.
All storage is 100% local. Zero cloud dependencies.

Honesty contract for ``remember()`` (see its docstring): the primary
episodic SQLite tier decides whether a turn counts as ``stored``. Per-tier
failures are recorded in ``MemoryAPI.last_remember_result["errors"]``
(``{tier: message}``) instead of being silently swallowed while the call
reports success.

Optional cross-encoder reranking for ``recall()`` (see its docstring):
gated by ``memory.rerank_enabled`` (default ``False``). When enabled,
recall over-fetches dense candidates (``memory.rerank_overfetch``
multiplier) and reranks them with the real local CrossEncoder via the
``memory_rerank`` plugin's sync hybrid helper (BM25 lexical fusion +
reciprocal-rank fusion + cross-encoder). When the plugin/model is
unavailable it falls back to dense order and records
``rerank_applied: False`` plus a ``reason`` in
``MemoryAPI.last_recall_result`` / ``health()`` — scores are never faked.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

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
    # Additive rerank fields (default None = no real score was computed).
    # ``rerank_score`` is the cross-encoder logit when reranking was
    # actually applied; ``bm25_score`` is the lexical score computed over
    # the candidate pool. Both stay None on the disabled/fallback paths —
    # never populated with fabricated values. See MemoryAPI.recall().
    rerank_score: Optional[float] = None
    bm25_score: Optional[float] = None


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


def _cfg_bool(value: Any, default: bool = False) -> bool:
    """Coerce a settings value to bool (accepts config-style strings)."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off", ""}:
            return False
        return default
    return bool(value)


def _cfg_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    """Coerce a settings value to int, falling back to *default*."""
    if value is None or value == "":
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _cfg_float(value: Any, default: float) -> float:
    """Coerce a settings value to float, falling back to *default*."""
    if value is None or value == "":
        return default
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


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
        self.persist_dir = persist_dir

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
        model_backends_cfg = settings.get("model_backends", {})
        llama_swap_cfg = (
            model_backends_cfg.get("llama_swap", {})
            if isinstance(model_backends_cfg, dict)
            else {}
        )
        llama_swap_base_url = (
            str(memory_cfg.get("embedding_base_url") or "").strip()
            or (
                str(llama_swap_cfg.get("base_url") or "").strip()
                if isinstance(llama_swap_cfg, dict) and llama_swap_cfg.get("enabled", True)
                else ""
            )
        ) or None
        allow_local_fallback = _cfg_bool(
            memory_cfg.get("local_embedding_fallback", memory_cfg.get("allow_local_fallback", False)),
            default=False,
        )
        embedding_provider = str(memory_cfg.get("embedding_provider") or "").strip().lower()
        embedder = (
            None
            if embedding_provider in {"llama_swap", "llama-swap", "http"}
            else _embedding_model_path(memory_cfg)
        )
        if embedder is None and not llama_swap_base_url:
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
                    embedding_model_path=str(embedder or ""),
                    embedding_base_url=llama_swap_base_url,
                    allow_local_fallback=allow_local_fallback,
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

        # Procedural & Reflexion stores (4th cognitive layer)
        self.procedural_db = persist_dir / "procedural.sqlite"
        self._init_procedural_db()

        # Biomimetic 4-network graph + HGP triples + Trust Rings + tombstones (single shared store)
        try:
            from .biomimetic_memory import BiomimeticMemory

            self.biomimetic: Any = BiomimeticMemory(db_path=persist_dir / "biomimetic.sqlite")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Biomimetic memory unavailable: %s", exc)
            self.biomimetic = None

        # Fact extraction (LLM-backed, degrades to keyword heuristics)
        self.decision_engine = MemoryDecisionEngine(
            persist_dir=str(persist_dir / "facts")
        )

        # Stats. ``stored`` counts only turns whose primary (episodic
        # SQLite) write actually persisted; ``remember_failed`` counts
        # primary-tier failures. See remember().
        # Optional cross-encoder reranking for recall() (settings-gated,
        # default off — mirrors the yaml memory-section defaults style):
        #   memory.rerank_enabled: bool = False
        #   memory.rerank_top_n: int | None = None (None -> caller's top_k;
        #       when set, the returned count is min(top_k, rerank_top_n))
        #   memory.rerank_overfetch: multiplier >= 1 = 3 (candidate pool =
        #       ceil(final_n * overfetch) when reranking is enabled)
        #   memory.rerank_model_path / rerank_model: optional explicit
        #       local reranker dir handed to the plugin (None -> plugin
        #       default resolution under models/reranker/).
        # The plugin/model is imported and loaded lazily on first
        # reranked recall, never at construction.
        raw_rerank_top_n = _cfg_int(memory_cfg.get("rerank_top_n"), None)
        if raw_rerank_top_n is not None and raw_rerank_top_n < 1:
            logger.warning(
                "memory.rerank_top_n=%r is invalid (<1); ignoring it",
                memory_cfg.get("rerank_top_n"),
            )
            raw_rerank_top_n = None
        self._rerank_enabled = _cfg_bool(memory_cfg.get("rerank_enabled", False), False)
        self._rerank_top_n: Optional[int] = raw_rerank_top_n
        raw_overfetch = _cfg_float(memory_cfg.get("rerank_overfetch", 3), 3.0)
        if raw_overfetch < 1.0:
            logger.warning(
                "memory.rerank_overfetch=%r is invalid (<1); clamping to 1.0",
                memory_cfg.get("rerank_overfetch"),
            )
            raw_overfetch = 1.0
        self._rerank_overfetch = raw_overfetch
        self._rerank_model_path: Optional[str] = (
            str(memory_cfg.get("rerank_model_path") or memory_cfg.get("rerank_model") or "").strip()
            or None
        )
        self._rerank_allow_download = _cfg_bool(
            memory_cfg.get("rerank_allow_model_download", False), False
        )
        swap_cfg = dict((settings.get("model_backends") or {}).get("llama_swap") or {})
        env_swap = (os.environ.get("JARVIS_LLAMA_SWAP_URL") or "").strip()
        rerank_provider = str(memory_cfg.get("rerank_provider") or "").strip().lower()
        self._rerank_api_only = rerank_provider in {"llama_swap", "llama-swap", "http"}
        if bool(swap_cfg.get("enabled", False)) or env_swap or self._rerank_api_only:
            self._rerank_api_base: Optional[str] = env_swap or str(
                swap_cfg.get("base_url") or "http://127.0.0.1:8080/v1"
            )
        else:
            self._rerank_api_base = None
        self._rerank_plugin: Any = None
        self._rerank_lock = threading.Lock()

        self._stats: dict[str, int] = {
            "stored": 0,
            "recalled": 0,
            "forgotten": 0,
            "consolidated": 0,
            "remember_failed": 0,
            "reranked_recalls": 0,
            "rerank_fallbacks": 0,
        }

        # Outcome of the most recent remember() call, updated under
        # self._lock on every call:
        #   {"memory_id": str|None, "stored": bool (primary persisted),
        #    "primary_tier": "episodic", "tiers_succeeded": [...],
        #    "errors": {tier: message}, "facts_stored": int,
        #    "facts_failed": int}
        self.last_remember_result: dict[str, Any] = {
            "memory_id": None,
            "stored": False,
            "primary_tier": "episodic",
            "tiers_succeeded": [],
            "errors": {},
            "facts_stored": 0,
            "facts_failed": 0,
        }

        # Outcome of the most recent recall()/hybrid_recall() call:
        #   {"rerank_enabled": bool, "rerank_applied": bool,
        #    "reason": str|None, "candidate_count": int,
        #    "returned_count": int, "top_n": int,
        #    "model_path": str|None, "bm25_applied": bool}
        # Exposed (copy-snapped) as health()["last_recall"] and mirrored
        # by the "rerank" section of health().
        self.last_recall_result: dict[str, Any] = {
            "rerank_enabled": self._rerank_enabled,
            "rerank_applied": False,
            "reason": "no recall yet",
            "candidate_count": 0,
            "returned_count": 0,
            "top_n": 0,
            "model_path": None,
            "bm25_applied": False,
        }

        logger.info("MemoryAPI initialized at %s", persist_dir)

    @property
    def knowledge_graph(self) -> Any:
        """Backwards-compatible alias for `self.graph`."""
        return self.graph

    # ── rerank config introspection ──────────────────────────────────────

    @property
    def rerank_enabled(self) -> bool:
        return self._rerank_enabled

    @property
    def rerank_top_n(self) -> Optional[int]:
        return self._rerank_top_n

    @property
    def rerank_overfetch(self) -> float:
        return self._rerank_overfetch

    # ── internal helpers ──────────────────────────────────────────────────

    @staticmethod
    def _connect_wal(path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(str(path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_episodic_db(self) -> None:
        conn = self._connect_wal(self.episodic_db)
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

    def _init_procedural_db(self) -> None:
        conn = self._connect_wal(self.procedural_db)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS procedures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                trigger_goal TEXT NOT NULL,
                playbook TEXT NOT NULL,
                tool_chain TEXT DEFAULT '[]',
                source_path TEXT DEFAULT '',
                git_commit TEXT DEFAULT '',
                session_id TEXT DEFAULT '__global__',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reflexions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                goal TEXT NOT NULL,
                tool TEXT NOT NULL,
                error TEXT NOT NULL,
                rule TEXT NOT NULL,
                session_id TEXT DEFAULT '__global__',
                created_at TEXT NOT NULL
            )
            """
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
        importance: float = 0.5,
    ) -> str:
        """Store a conversation turn across working + episodic + archival tiers.

        Returns:
            The memory id (``str``). This return type is deliberately kept
            backwards-compatible: existing callers treat it as a string
            (gateway ``/api/memory/remember`` returns ``{"memory_id": mid}``
            and broadcasts it, the CLI shell prints it, tests compare
            ``r.id == str(mid)``). Changing it to a dict would break them.

        Honest-outcome semantics (failures surface, never fake success):
            * The **primary episodic SQLite tier** decides whether the turn
              counts as stored. ``stats["stored"]`` is incremented *only*
              when that insert actually commits; on failure it is left
              unchanged and ``stats["remember_failed"]`` is incremented.
            * Every call records its per-tier outcome in
              ``self.last_remember_result`` (also exposed, copy-snapped, as
              ``health()["last_remember"]``)::

                  {"memory_id": str, "stored": bool,
                   "primary_tier": "episodic",
                   "tiers_succeeded": ["working", "episodic", ...],
                   "errors": {"episodic": "unable to open database file", ...},
                   "facts_stored": int, "facts_failed": int}

              ``stored`` is True iff the primary tier persisted.
            * Best-effort tiers (working, episodic-vector, archival) and
              individual semantic facts never flip ``stored`` and never
              abort the call — a mirror failing must not lose the primary
              record — but their failures are recorded under
              ``errors[<tier>]`` instead of being swallowed. A semantic
              ``add_fact`` returning ``False`` (SemanticStore reports DB
              errors that way instead of raising) also counts as a failure.
            * This method still does not raise for per-tier failures:
              gateway chat calls it *after* the reply is generated, so
              raising would turn a memory hiccup into a failed chat
              response. Callers that need the failure (retries, alerts,
              tests) read ``last_remember_result`` / ``health()``.
        """
        memory_id = uuid.uuid4().hex
        ts = self._now()
        meta = metadata or {}

        errors: dict[str, str] = {}
        tiers_succeeded: list[str] = []
        facts_stored = 0
        facts_failed = 0
        episodic_ok = False

        def _msg(exc: BaseException) -> str:
            return str(exc) or type(exc).__name__

        with self._lock:
            # 1. Working memory (TTL scratchpad, best-effort)
            try:
                from jarvis_one.memory.working_memory import WorkingMemoryItem

                self.working._items[memory_id] = WorkingMemoryItem(  # type: ignore[attr-defined]
                    key=memory_id,
                    content=f"USER: {user_input}\nASSISTANT: {assistant_response}",
                    category="conversation",
                    importance=max(0.1, min(float(importance or 0.5), 1.0)),
                    task_id=session_id,
                )
                tiers_succeeded.append("working")
            except Exception as exc:  # noqa: BLE001
                errors["working"] = _msg(exc)
                logger.debug("Working memory write skipped: %s", exc)

            # 2. Episodic (SQLite) — PRIMARY tier: decides `stored`.
            conn: Optional[sqlite3.Connection] = None
            try:
                conn = self._connect_wal(self.episodic_db)
                try:
                    conn.execute(
                        "INSERT INTO conversations "
                        "(memory_id, session_id, user_input, assistant_response, timestamp, metadata) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (memory_id, session_id, user_input, assistant_response, ts, json.dumps(meta)),
                    )
                    conn.commit()
                finally:
                    conn.close()
                episodic_ok = True
                tiers_succeeded.append("episodic")
            except Exception as exc:  # noqa: BLE001
                errors["episodic"] = _msg(exc)
                logger.warning("Episodic SQLite write failed: %s", exc)

            # 2b. Episodic vector (Chroma temporal, best-effort mirror)
            index_vectors = not (meta.get("source") == "orchestrator" and meta.get("skip_vector_index") is True)
            if index_vectors and self.episodic_vec is not None:
                try:
                    self.episodic_vec.store_episode(  # type: ignore[attr-defined]
                        episode_id=memory_id,
                        text=f"{user_input} | {assistant_response}",
                        metadata={"session_id": session_id, "id": memory_id, **meta},
                        importance=0.5,
                    )
                    tiers_succeeded.append("episodic_vector")
                except Exception as exc:  # noqa: BLE001
                    errors["episodic_vector"] = _msg(exc)
                    logger.debug("Episodic vector write skipped: %s", exc)

            # 3. Semantic facts (explicit or auto-extracted durable personal facts)
            effective_facts: list[dict[str, Any]] = list(facts) if facts else []
            if facts is None and user_input:
                effective_facts = [
                    {
                        "category": ef.category,
                        "key": ef.key,
                        "value": ef.value,
                        "confidence": ef.confidence,
                    }
                    for ef in self._heuristic_facts(str(user_input))
                ]
            if effective_facts:
                fact_errors: list[str] = []
                for fact in effective_facts:
                    try:
                        if not isinstance(fact, dict) or "key" not in fact or "value" not in fact:
                            raise ValueError(
                                f"malformed fact (need dict with 'key' and 'value'): {fact!r}"
                            )
                        result = self.semantic.add_fact(  # type: ignore[attr-defined]
                            category=fact.get("category", "general"),
                            key=fact["key"],
                            value=fact["value"],
                            confidence=fact.get("confidence", 1.0),
                        )
                        if result is False:
                            # SemanticStore.add_fact swallows DB errors and
                            # returns False instead of raising.
                            raise RuntimeError(
                                f"semantic store rejected fact {fact.get('key')!r}"
                            )
                        facts_stored += 1
                    except Exception as exc:  # noqa: BLE001
                        facts_failed += 1
                        fact_errors.append(_msg(exc))
                        logger.debug("Semantic fact write skipped: %s", exc)
                if facts_stored and not fact_errors:
                    tiers_succeeded.append("semantic")
                if fact_errors:
                    errors["semantic"] = "; ".join(fact_errors)

            # 4. Archival (Chroma semantic, best-effort mirror with SurprisalGate)
            if index_vectors and self.archival is not None:
                gate = getattr(self, "_surprisal_gate", None)
                if gate is None:
                    from .biomimetic_memory import SurprisalGate

                    gate = SurprisalGate(threshold=0.22)
                    self._surprisal_gate = gate
                gate_verdict = gate.evaluate(user_input, has_facts=bool(facts))
                if not gate_verdict.get("novel", True):
                    self._stats["archival_gated"] = self._stats.get("archival_gated", 0) + 1
                    tiers_succeeded.append("archival_gated")
                else:
                    try:
                        self.archival.store_conversation(  # type: ignore[attr-defined]
                            user_msg=user_input,
                            assistant_msg=assistant_response,
                            metadata={"session_id": session_id, "id": memory_id, "surprisal": gate_verdict.get("surprisal")},
                        )
                        tiers_succeeded.append("archival")
                    except Exception as exc:  # noqa: BLE001
                        errors["archival"] = _msg(exc)
                        logger.debug("Archival write skipped: %s", exc)

            # Honest counters: only a persisted primary counts as stored.
            if episodic_ok:
                self._stats["stored"] += 1
            else:
                self._stats["remember_failed"] = (
                    self._stats.get("remember_failed", 0) + 1
                )

            self.last_remember_result = {
                "memory_id": memory_id,
                "stored": episodic_ok,
                "primary_tier": "episodic",
                "tiers_succeeded": list(tiers_succeeded),
                "errors": dict(errors),
                "facts_stored": facts_stored,
                "facts_failed": facts_failed,
            }

        if episodic_ok:
            logger.debug("remembered %s for session %s", memory_id, session_id)
        else:
            logger.warning(
                "remember %s for session %s NOT stored (primary episodic "
                "failed): %s",
                memory_id,
                session_id,
                errors.get("episodic", "unknown error"),
            )
        return memory_id

    def _collect_candidates(
        self,
        session_id: str,
        query: str,
        tier: str,
        limit: int,
        *,
        cross_session: bool = False,
        wings: Optional[list[str]] = None,
    ) -> list[MemoryItem]:
        """Gather dense-order candidates across tiers (the pre-rerank pool).

        This is the original ``recall()`` gathering logic, parameterised
        by *limit* (how many candidates to pull per tier) instead of
        ``top_k`` so reranking can over-fetch. Returns items in dense
        order: relevance descending, then timestamp descending. Session
        isolation and per-tier best-effort failure handling are unchanged
        unless ``cross_session=True`` is explicitly requested.
        """
        results: list[MemoryItem] = []
        seen_ids: set[str] = set()
        allowed_wings = None if wings is None else {str(wing) for wing in wings}
        query_tokens = [
            tok for tok in re.findall(r"[a-z0-9_]+", (query or "").lower())
            if len(tok) >= 3
        ][:6]

        with self._lock:
            # Episodic (SQLite recent + keyword match)
            if tier in {"all", "episodic"}:
                try:
                    conn = self._connect_wal(self.episodic_db)
                    conn.row_factory = sqlite3.Row
                    if not cross_session:
                        rows = conn.execute(
                            """
                            SELECT memory_id, id, session_id, user_input, assistant_response, timestamp, metadata
                            FROM conversations
                            WHERE session_id = ?
                              AND (user_input LIKE ? OR assistant_response LIKE ?)
                            ORDER BY timestamp DESC
                            LIMIT ?
                            """,
                            (session_id, f"%{query}%", f"%{query}%", limit),
                        ).fetchall()
                    elif query_tokens:
                        clauses = " OR ".join(
                            "(user_input LIKE ? OR assistant_response LIKE ?)"
                            for _ in query_tokens
                        )
                        sql_params: list[Any] = []
                        for tok in query_tokens:
                            like = f"%{tok}%"
                            sql_params.extend([like, like])
                        sql_params.append(max(limit * 4, 20))
                        rows = conn.execute(
                            f"""
                            SELECT memory_id, id, session_id, user_input, assistant_response, timestamp, metadata
                            FROM conversations
                            WHERE {clauses}
                            ORDER BY id DESC
                            LIMIT ?
                            """,
                            sql_params,
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            """
                            SELECT memory_id, id, session_id, user_input, assistant_response, timestamp, metadata
                            FROM conversations
                            WHERE user_input LIKE ? OR assistant_response LIKE ?
                            ORDER BY id DESC
                            LIMIT ?
                            """,
                            (f"%{query}%", f"%{query}%", max(limit * 2, limit)),
                        ).fetchall()
                    conn.close()
                    scored_rows: list[tuple[float, int, Any]] = []
                    for idx, r in enumerate(rows):
                        row_text = f"{r['user_input'] or ''} {r['assistant_response'] or ''}".lower()
                        overlap = (
                            sum(1 for tok in query_tokens if tok in row_text) / len(query_tokens)
                            if query_tokens
                            else 0.5
                        )
                        same_sess_bonus = 0.05 if (r["session_id"] == session_id) else 0.0
                        row_meta = json.loads(r["metadata"] or "{}")
                        if row_meta.get("quarantined") in (True, "true", "True", 1, "1"):
                            continue
                        row_score = overlap + same_sess_bonus
                        if row_meta.get("status") == "failed":
                            row_score = max(0.0, row_score - 0.35)
                        scored_rows.append((row_score, -idx, r, row_meta))
                    if cross_session:
                        scored_rows.sort(key=lambda item: (item[0], item[1]), reverse=True)
                        scored_rows = scored_rows[:limit]
                    for rel_score, _, r, row_meta in scored_rows:
                        mid = r["memory_id"] or str(r["id"])
                        if mid in seen_ids:
                            continue
                        if (
                            allowed_wings is not None
                            and str(row_meta.get("wing") or "global_user") not in allowed_wings
                        ):
                            continue
                        seen_ids.add(mid)
                        row_sid = str(r["session_id"] or session_id)
                        if cross_session and "session_id" not in row_meta:
                            row_meta["session_id"] = row_sid
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="episodic",
                                content=f"{r['user_input']} | {r['assistant_response']}",
                                summary=r["user_input"][:120],
                                timestamp=r["timestamp"],
                                session_id=row_sid,
                                metadata=row_meta,
                                relevance=round(float(rel_score), 4) if cross_session else 0.0,
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Episodic recall failed: %s", exc)

            # Episodic vector (Chroma semantic)
            suppressed = self._suppressed_contents()
            if tier in {"all", "episodic"} and self.episodic_vec is not None:
                try:
                    hits = self.episodic_vec.search_episodes(  # type: ignore[attr-defined]
                        query=query, limit=max(limit * 3, limit)
                    )
                    added = 0
                    for h in hits:
                        mid = h.get("id")
                        if mid in seen_ids:
                            continue
                        metadata = h.get("metadata", {}) or {}
                        if metadata.get("quarantined") in (True, "true", "True", 1, "1"):
                            continue
                        if (
                            allowed_wings is not None
                            and str(metadata.get("wing") or "global_user") not in allowed_wings
                        ):
                            continue
                        h_text = str(h.get("text", "") or "")
                        if suppressed and h_text.strip().lower() in suppressed:
                            continue
                        hit_session = metadata.get("session_id")
                        # Never leak another session's turns into this one unless cross_session=True.
                        if (not cross_session) and hit_session and hit_session != session_id:
                            continue
                        seen_ids.add(mid)
                        # distance -> similarity (lower distance = higher relevance)
                        dist = h.get("distance", 0.0)
                        relevance = max(0.0, 1.0 - dist)
                        results.append(
                            MemoryItem(
                                id=str(mid),
                                tier="episodic",
                                content=h_text,
                                summary=h_text[:120],
                                timestamp=self._now(),
                                session_id=str(hit_session or session_id),
                                metadata=metadata,
                                relevance=relevance,
                            )
                        )
                        added += 1
                        if added >= limit:
                            break
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Episodic vector recall skipped: %s", exc)

            # Semantic facts
            if tier in {"all", "semantic"}:
                try:
                    for fact in self.semantic.get_facts():  # type: ignore[attr-defined]
                        if allowed_wings is not None and "global_user" not in allowed_wings:
                            continue
                        mid = f"fact:{fact['category']}:{fact['key']}"
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        fact_text = f"{fact['category']} {fact['key']} {fact['value']}".lower()
                        fact_rel = 0.0
                        if cross_session and query_tokens:
                            fact_rel = sum(1 for tok in query_tokens if tok in fact_text) / len(query_tokens)
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="semantic",
                                content=f"{fact['key']}: {fact['value']}",
                                summary=f"{fact['key']}: {fact['value']}"[:120] if cross_session else fact["value"][:120],
                                timestamp=str(fact.get("timestamp", self._now())),
                                session_id=session_id,
                                metadata={
                                    "category": fact["category"],
                                    "confidence": fact["confidence"],
                                    "wing": "global_user",
                                },
                                relevance=round(fact_rel, 4),
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Semantic recall failed: %s", exc)

            # Archival vectors (filtered by quarantined + MutableRAG/tombstone suppression to eliminate split-brain)
            if tier in {"all", "semantic"} and self.archival is not None:
                try:
                    hits = self.archival.retrieve_similar(  # type: ignore[attr-defined]
                        query=query, top_k=max(limit * 2, limit)
                    )
                    added_archival = 0
                    for h in hits:
                        mid = h.id
                        if mid in seen_ids:
                            continue
                        metadata = h.metadata or {}
                        if (
                            allowed_wings is not None
                            and str(metadata.get("wing") or "global_user") not in allowed_wings
                        ):
                            continue
                        if metadata.get("quarantined") in (True, "true", "True", 1, "1"):
                            continue
                        if metadata.get("superseded") in (True, "true", "True", 1, "1"):
                            continue
                        h_norm = str(h.content or "").strip().lower()
                        if suppressed and (h_norm in suppressed or any(s in h_norm for s in suppressed if len(s) >= 12)):
                            continue
                        hit_session = metadata.get("session_id")
                        if (not cross_session) and hit_session and hit_session != session_id:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=str(mid),
                                tier="semantic",
                                content=h.content,
                                summary=h.content[:120],
                                timestamp=h.timestamp or self._now(),
                                session_id=str(hit_session or session_id),
                                metadata=metadata,
                                relevance=h.relevance_score,
                            )
                        )
                        added_archival += 1
                        if added_archival >= limit:
                            break
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Archival recall skipped: %s", exc)

            # Graph + Biomimetic 1-2 hop typed traversal (causes, fixes, depends_on, contradicts)
            if tier in {"all", "graph", "biomimetic"} and cross_session and getattr(self, "biomimetic", None) is not None:
                try:
                    bio_hits = self.biomimetic.recall(
                        query,
                        top_k=limit,
                        session_id=session_id,
                        cross_session=cross_session,
                        wings=list(allowed_wings) if allowed_wings is not None else None,
                    )
                    for bh in bio_hits:
                        btxt = str(bh.get("content") or "").strip()
                        if not btxt:
                            continue
                        bmid = f"bio:{bh.get('id')}"
                        if bmid in seen_ids:
                            continue
                        seen_ids.add(bmid)
                        results.append(
                            MemoryItem(
                                id=bmid,
                                tier=f"bio:{bh.get('network', 'world')}",
                                content=btxt,
                                summary=btxt[:120],
                                timestamp=str(bh.get("valid_from") or self._now()),
                                session_id=str(bh.get("session_id") or session_id),
                                metadata={
                                    "wing": bh.get("wing", "global_user"),
                                    "entity": bh.get("entity", ""),
                                    "slot": bh.get("slot", ""),
                                    "hop_depth": bh.get("hop_depth", 0),
                                    "typed_graph_score": bh.get("typed_graph_score", 0.0),
                                    "neighbors": bh.get("neighbors", []),
                                },
                                relevance=float(bh.get("score") or 0.0),
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Biomimetic 2-hop recall skipped: %s", exc)

            # Graph
            if tier in {"all", "graph"} and self.graph is not None:
                try:
                    nodes = self.graph.search_entities(  # type: ignore[attr-defined]
                        query=query, limit=limit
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

            # Active Evolution Lessons (lessons.sqlite)
            if tier in {"all", "procedural", "lessons"} and cross_session:
                try:
                    from .evolution_loop import EvolutionLoop  # noqa: PLC0415

                    evo_lessons = EvolutionLoop().list_active_lessons(query, limit=min(3, limit))
                    for l_row in evo_lessons:
                        lmid = f"lesson:{l_row['id']}"
                        if lmid in seen_ids:
                            continue
                        seen_ids.add(lmid)
                        ltext = str(l_row.get("lesson") or "").strip()
                        if ltext:
                            results.append(
                                MemoryItem(
                                    id=lmid,
                                    tier="lesson",
                                    content=ltext,
                                    summary=ltext[:120],
                                    timestamp=str(l_row.get("created_at") or self._now()),
                                    session_id=session_id,
                                    metadata={"source": "lessons.sqlite"},
                                    relevance=0.82,
                                )
                            )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Lessons recall skipped: %s", exc)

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

            # Procedural & Reflexion rules
            if tier in {"all", "procedural"}:
                try:
                    for proc in self.recall_procedures(
                        query,
                        top_k=limit,
                        session_id=session_id,
                        cross_session=cross_session,
                    ):
                        mid = f"proc:{proc['name']}"
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="procedural",
                                content=f"{proc['name']} ({proc['trigger_goal']}): {proc['playbook']}",
                                summary=f"[playbook] {proc['name']}: {proc['playbook']}"[:120],
                                timestamp=str(proc.get("updated_at") or self._now()),
                                session_id=str(proc.get("session_id") or session_id),
                                metadata={"tool_chain": proc.get("tool_chain", []), "git_commit": proc.get("git_commit", "")},
                                relevance=float(proc.get("relevance", 0.75)),
                            )
                        )
                    for ref in self.recall_reflexions(
                        query,
                        top_k=limit,
                        session_id=session_id,
                        cross_session=cross_session,
                    ):
                        mid = f"reflexion:{ref['id']}"
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        results.append(
                            MemoryItem(
                                id=mid,
                                tier="procedural",
                                content=f"[lesson:{ref['tool']}] {ref['rule']}",
                                summary=f"[lesson] {ref['rule']}"[:120],
                                timestamp=str(ref.get("created_at") or self._now()),
                                session_id=str(ref.get("session_id") or session_id),
                                metadata={"run_id": ref.get("run_id"), "tool": ref.get("tool")},
                                relevance=float(ref.get("relevance", 0.72)),
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Procedural recall skipped: %s", exc)

        # Sort by relevance desc, then timestamp desc (dense order)
        results.sort(key=lambda m: (m.relevance, m.timestamp), reverse=True)
        return results

    # ── reranking (settings-gated, honest fallback) ────────────────────

    def _rerank_final_n(self, top_k: int) -> int:
        """Returned-count cap: ``top_k``, further capped by rerank_top_n."""
        if top_k <= 0:
            return 0
        if self._rerank_top_n is None:
            return top_k
        return min(top_k, self._rerank_top_n)

    def _rerank_candidate_limit(self, final_n: int, *, overfetch: bool) -> int:
        """Candidate-pool size: ``ceil(final_n * rerank_overfetch)`` if overfetching."""
        if final_n <= 0:
            return 0
        if not overfetch:
            return final_n
        return max(final_n, math.ceil(final_n * self._rerank_overfetch))

    def _load_rerank_plugin(self) -> tuple[Any, Optional[str]]:
        """Lazily import + construct the rerank plugin (cached on success).

        Returns ``(plugin, None)`` or ``(None, reason)``. Importing the
        plugin module does not load the CrossEncoder — the plugin loads
        weights lazily on first use. Caller holds ``_rerank_lock``.
        """
        if self._rerank_plugin is not None:
            return self._rerank_plugin, None
        try:
            from jarvis_one.plugins.memory_rerank.plugin import MemoryRerankPlugin

            plugin = MemoryRerankPlugin(model_path=self._rerank_model_path)
            plugin.allow_model_download = self._rerank_allow_download
            plugin.api_only = self._rerank_api_only
            if self._rerank_api_base:
                plugin.api_base = self._rerank_api_base
        except Exception as exc:  # noqa: BLE001 - honest reason, dense fallback
            return None, f"memory_rerank plugin unavailable: {exc or type(exc).__name__}"
        self._rerank_plugin = plugin
        return plugin, None

    @staticmethod
    def _mark_rerank_fallback(items: list[MemoryItem], reason: str) -> None:
        for item in items:
            item.rerank_score = None  # no real cross-encoder score exists
            item.metadata["rerank_applied"] = False
            item.metadata["rerank_reason"] = reason
            item.metadata["rerank_score"] = None
            item.metadata["bm25_score"] = item.bm25_score

    def _apply_rerank(
        self,
        query: str,
        dense_items: list[MemoryItem],
        final_n: int,
        *,
        attempt: bool,
        pool_limit: Optional[int] = None,
        min_candidates: int = 1,
    ) -> tuple[list[MemoryItem], dict[str, Any]]:
        """Order *dense_items* (dense order) by hybrid reranking, or fall back.

        When *attempt* is true, the pool (optionally capped to
        *pool_limit*, the over-fetched head of the dense order) is handed
        to the plugin's ``hybrid_sync`` as ``dense_results``: it fuses
        the dense ranking with a BM25 lexical ranking computed over the
        candidate texts (plugin ``bm25_scores``; also computed here for
        per-item metadata) via reciprocal-rank fusion, then reranks the
        fused pool with the real CrossEncoder. Any failure — plugin
        import, missing model, load error — falls back to dense order
        with ``rerank_applied: False`` and a ``reason``; rerank scores
        are left ``None``, never fabricated. ``relevance`` (the dense
        score) is preserved untouched on every path.
        """
        info: dict[str, Any] = {
            "rerank_enabled": self._rerank_enabled,
            "rerank_applied": False,
            "reason": None,
            "candidate_count": 0,
            "returned_count": 0,
            "top_n": final_n,
            "model_path": None,
            "bm25_applied": False,
        }
        if final_n <= 0:
            info["reason"] = "top_k must be positive; nothing returned"
            return [], info

        pool = list(dense_items[:pool_limit]) if pool_limit is not None else list(dense_items)
        info["candidate_count"] = len(pool)

        def _fallback(
            reason: str,
            *,
            model_path: Optional[str] = None,
            bm25_applied: bool = False,
        ) -> tuple[list[MemoryItem], dict[str, Any]]:
            info["reason"] = reason
            info["model_path"] = model_path
            info["bm25_applied"] = bm25_applied
            info["returned_count"] = min(final_n, len(dense_items))
            out = list(dense_items[:final_n])
            self._mark_rerank_fallback(out, reason)
            return out, info

        if not attempt:
            return _fallback("reranking disabled (memory.rerank_enabled=false)")
        if not str(query).strip():
            return _fallback("query is empty; reranking skipped")
        if not pool:
            return _fallback("no candidates to rerank")
        if min_candidates > 1 and len(pool) < min_candidates:
            return _fallback(f"fewer than {min_candidates} candidates ({len(pool)}); rerank skipped")

        with self._rerank_lock:
            plugin, import_reason = self._load_rerank_plugin()
            if plugin is None:
                return _fallback(import_reason or "memory_rerank plugin unavailable")

            # BM25 lexical scores over the candidate pool (real, computed
            # here via plugin bm25_scores; hybrid_sync fuses the same
            # ranking internally and reports per-item bm25 ranks).
            bm25_applied = False
            try:
                from jarvis_one.plugins.memory_rerank.plugin import bm25_scores

                for item, score in zip(pool, bm25_scores(query, [i.content for i in pool])):
                    item.bm25_score = float(score)
                bm25_applied = any((i.bm25_score or 0.0) > 0 for i in pool)
            except Exception as exc:  # noqa: BLE001 - BM25 is metadata here; rerank may still work
                logger.debug("BM25 scoring in MemoryAPI skipped: %s", exc)

            payload: Optional[dict[str, Any]] = None
            payload_error: Optional[str] = None
            try:
                payload = plugin.hybrid_sync(
                    query,
                    dense_results=[
                        {"id": i.id, "text": i.content, "score": i.relevance} for i in pool
                    ],
                    top_n=final_n,
                )
            except Exception as exc:  # noqa: BLE001 - honest fallback, never raise
                payload_error = f"reranking failed: {exc or type(exc).__name__}"
                logger.warning("Memory reranking failed, using dense order: %s", exc)

        if payload_error:
            return _fallback(payload_error, bm25_applied=bm25_applied)
        if not payload or not payload.get("available") or not payload.get("reranked"):
            reason = (payload or {}).get("reason") or "reranker unavailable"
            logger.info("Memory reranking unavailable, using dense order: %s", reason)
            return _fallback(
                f"reranker unavailable; fell back to dense order: {reason}",
                model_path=(payload or {}).get("model_path"),
                bm25_applied=bm25_applied,
            )

        by_id = {i.id: i for i in pool}
        dense_rank = {i.id: rank for rank, i in enumerate(pool, start=1)}
        ordered: list[MemoryItem] = []
        for result in payload.get("results", []):
            item = by_id.get(result.get("id"))
            if item is None:
                continue
            score = result.get("score")
            item.rerank_score = float(score) if score is not None else None
            if item.bm25_score is None and result.get("bm25_score") is not None:
                item.bm25_score = float(result["bm25_score"])
            item.metadata.update(
                {
                    "rerank_applied": True,
                    "rerank_reason": None,
                    "rerank_score": item.rerank_score,
                    "bm25_score": item.bm25_score,
                    "bm25_rank": result.get("bm25_rank"),
                    "dense_rank": dense_rank.get(item.id),
                    "fusion_rank": result.get("fusion_rank"),
                    "rrf_score": result.get("rrf_score"),
                }
            )
            ordered.append(item)
        if not ordered:
            return _fallback(
                "reranker returned no usable results; fell back to dense order",
                model_path=payload.get("model_path"),
                bm25_applied=bm25_applied,
            )
        info["rerank_applied"] = True
        info["reason"] = None
        info["model_path"] = payload.get("model_path")
        info["bm25_applied"] = bm25_applied
        info["returned_count"] = len(ordered)
        return ordered, info

    def _record_recall(self, info: dict[str, Any], *, attempted: bool) -> None:
        with self._lock:
            self._stats["recalled"] += 1
            if info.get("rerank_applied"):
                self._stats["reranked_recalls"] += 1
            elif attempted:
                self._stats["rerank_fallbacks"] += 1
            self.last_recall_result = dict(info)

    def recall(
        self,
        session_id: str,
        query: str,
        top_k: int = 5,
        tier: str = "all",
        cross_session: bool = False,
        rerank: Optional[bool] = None,
        rerank_min_candidates: int = 1,
    ) -> list[MemoryItem]:
        """Retrieve relevant memories for a query across tiers.

        Return shape is unchanged (``list[MemoryItem]``); reranking is
        additive only — ``MemoryItem.rerank_score``/``bm25_score`` fields
        and ``rerank_*``/``bm25_*`` metadata keys, plus
        ``last_recall_result`` / ``health()["last_recall"]``.

        When ``memory.rerank_enabled`` is true, recall over-fetches
        dense candidates from the tiers (pool = ``ceil(final_n *
        memory.rerank_overfetch)`` per bounded tier, then densely sorted
        and capped to that pool), fuses them with a BM25 lexical ranking
        (plugin ``hybrid_sync``), and reranks with the real local
        CrossEncoder, returning at most ``min(top_k,
        memory.rerank_top_n)`` items (``rerank_top_n`` unset -> ``top_k``).
        If the plugin/model is unavailable, the dense order is returned
        unchanged with ``rerank_applied: False`` + ``reason`` recorded —
        no scores are fabricated. When disabled (the default), behaviour
        is exactly the pre-rerank dense recall.
        """
        top_k_int = _cfg_int(top_k, 5)
        if top_k_int is None:
            top_k_int = 5
        enabled = self._rerank_enabled if rerank is None else bool(rerank)
        final_n = self._rerank_final_n(top_k_int) if enabled else max(0, top_k_int)
        if final_n <= 0:
            _, info = self._apply_rerank(query, [], 0, attempt=enabled)
            self._record_recall(info, attempted=False)
            return []
        candidate_n = self._rerank_candidate_limit(final_n, overfetch=True) if enabled else final_n
        with self._lock:
            dense = self._collect_candidates(
                session_id,
                query,
                tier,
                candidate_n,
                cross_session=cross_session,
            )
        items, info = self._apply_rerank(
            query,
            dense,
            final_n,
            attempt=enabled,
            pool_limit=candidate_n if enabled else None,
            min_candidates=max(1, int(rerank_min_candidates or 1)),
        )
        self._record_recall(info, attempted=enabled)
        return items

    def recent_turns(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent conversation turns for `session_id` in chronological order."""
        bounded = max(1, min(int(limit or 20), 200))
        with self._lock:
            try:
                conn = self._connect_wal(self.episodic_db)
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT memory_id, id, user_input, assistant_response, timestamp, metadata
                    FROM conversations
                    WHERE session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (session_id, bounded),
                ).fetchall()
                conn.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("recent_turns query failed: %s", exc)
                return []
        turns: list[dict[str, Any]] = []
        for r in reversed(rows):
            try:
                meta = json.loads(r["metadata"] or "{}")
            except Exception:  # noqa: BLE001
                meta = {}
            turns.append(
                {
                    "id": r["memory_id"] or str(r["id"]),
                    "user_input": str(r["user_input"] or ""),
                    "assistant_response": str(r["assistant_response"] or ""),
                    "timestamp": str(r["timestamp"] or ""),
                    "metadata": meta,
                }
            )
        return turns

    def recent_turns_by_source(
        self,
        sources: dict[str, Sequence[str]],
        *,
        limit_per_source: int = 3,
        scan_limit: int = 5000,
    ) -> dict[str, list[dict[str, str]]]:
        """Return recent persisted turns grouped by exact metadata source.

        This is intended for explicit owner requests to compare channel
        histories. It does not infer a turn's channel from its session ID,
        and malformed legacy metadata is ignored.
        """
        normalized = {
            str(label): {str(source).strip().lower() for source in values if str(source).strip()}
            for label, values in sources.items()
        }
        normalized = {label: values for label, values in normalized.items() if values}
        bounded_per_source = max(1, min(int(limit_per_source or 3), 10))
        bounded_scan = max(bounded_per_source, min(int(scan_limit or 5000), 20000))
        found: dict[str, list[dict[str, str]]] = {
            label: [] for label in normalized
        }
        if not found:
            return found

        with self._lock:
            conn = self._connect_wal(self.episodic_db)
            conn.row_factory = sqlite3.Row
            try:
                cursor = conn.execute(
                    """
                    SELECT user_input, assistant_response, timestamp, metadata
                    FROM conversations
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (bounded_scan,),
                )
                while any(len(turns) < bounded_per_source for turns in found.values()):
                    rows = cursor.fetchmany(200)
                    if not rows:
                        break
                    for row in rows:
                        try:
                            metadata = json.loads(row["metadata"] or "{}")
                        except (TypeError, ValueError):
                            continue
                        if not isinstance(metadata, dict):
                            continue
                        source = str(metadata.get("source") or "").strip().lower()
                        for label, accepted_sources in normalized.items():
                            if source in accepted_sources and len(found[label]) < bounded_per_source:
                                found[label].append(
                                    {
                                        "user_input": str(row["user_input"] or ""),
                                        "assistant_response": str(row["assistant_response"] or ""),
                                        "timestamp": str(row["timestamp"] or ""),
                                        "source": source,
                                    }
                                )
                                break
            finally:
                conn.close()

        return found

    def clear_session(
        self,
        session_id: Optional[str] = None,
        *,
        clear_all: bool = False,
        session_prefix: Optional[str] = None,
    ) -> dict[str, Any]:
        """Clear conversational/episodic history for one session, prefix, or all sessions.

        Preserves durable `semantic` facts, `core` persona, and `knowledge_graph` entities.
        """
        deleted_sqlite = 0
        deleted_working = 0
        deleted_vec = 0
        with self._lock:
            try:
                conn = self._connect_wal(self.episodic_db)
                if clear_all:
                    cur = conn.execute("DELETE FROM conversations")
                elif session_prefix:
                    cur = conn.execute(
                        "DELETE FROM conversations WHERE session_id LIKE ?",
                        (f"{session_prefix}%",),
                    )
                elif session_id:
                    cur = conn.execute(
                        "DELETE FROM conversations WHERE session_id = ?",
                        (session_id,),
                    )
                else:
                    cur = None
                if cur is not None:
                    deleted_sqlite = int(cur.rowcount or 0)
                    conn.commit()
                conn.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("clear_session episodic SQLite failed: %s", exc)

            try:
                items = getattr(self.working, "_items", None)
                if isinstance(items, dict):
                    keys_to_del = [
                        k for k, v in list(items.items())
                        if clear_all
                        or (session_prefix and str(getattr(v, "task_id", "") or "").startswith(session_prefix))
                        or (session_id and getattr(v, "task_id", None) == session_id)
                    ]
                    for k in keys_to_del:
                        items.pop(k, None)
                    deleted_working = len(keys_to_del)
            except Exception as exc:  # noqa: BLE001
                logger.debug("clear_session working skipped: %s", exc)

            # Purge matching Chroma episodic + archival documents without touching semantic facts
            for coll in (
                getattr(self.episodic_vec, "collection", None) if self.episodic_vec is not None else None,
                getattr(self.archival, "conversations", None) if self.archival is not None else None,
            ):
                if coll is None:
                    continue
                try:
                    if clear_all:
                        found = coll.get()
                        ids = list((found or {}).get("ids") or [])
                    elif session_prefix:
                        found = coll.get()
                        raw_ids = list((found or {}).get("ids") or [])
                        metas = list((found or {}).get("metadatas") or [])
                        ids = [
                            doc_id for doc_id, meta in zip(raw_ids, metas)
                            if isinstance(meta, dict) and str(meta.get("session_id") or "").startswith(session_prefix)
                        ]
                    elif session_id:
                        found = coll.get(where={"session_id": session_id})
                        ids = list((found or {}).get("ids") or [])
                    else:
                        ids = []
                    if ids:
                        coll.delete(ids=ids)
                        deleted_vec += len(ids)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("clear_session vector skipped: %s", exc)

        return {
            "ok": True,
            "deleted_sqlite": deleted_sqlite,
            "deleted_working": deleted_working,
            "deleted_vectors": deleted_vec,
        }

    def _items_from_dense_results(
        self, session_id: str, dense_results: Any
    ) -> list[MemoryItem]:
        """Normalise caller-supplied dense results to MemoryItems (dense order kept).

        Accepts ``MemoryItem`` instances (copied, stale rerank scores
        cleared, other sessions' items dropped), dicts
        ``{id, text|content, score|relevance, tier?, timestamp?,
        metadata?}``, ``(id, text)`` pairs, and objects with ``id`` +
        ``text``/``content`` attributes — mirroring the plugin's entry
        normalisation. Duplicate ids keep the first (best-ranked) entry.
        """
        out: list[MemoryItem] = []
        seen: set[str] = set()
        for idx, entry in enumerate(list(dense_results or [])):
            if isinstance(entry, MemoryItem):
                if entry.session_id and entry.session_id != session_id:
                    continue
                item = replace(
                    entry,
                    metadata=dict(entry.metadata or {}),
                    rerank_score=None,
                    bm25_score=None,
                )
            elif isinstance(entry, dict):
                doc_id = entry.get("id", entry.get("doc_id", entry.get("corpus_id")))
                if doc_id is None:
                    doc_id = f"dense:{idx}"
                text = str(entry.get("text", entry.get("content", entry.get("document", ""))))
                item = MemoryItem(
                    id=str(doc_id),
                    tier=str(entry.get("tier") or "episodic"),
                    content=text,
                    summary=text[:120],
                    timestamp=str(entry.get("timestamp") or self._now()),
                    session_id=session_id,
                    metadata=dict(entry.get("metadata") or {}),
                    relevance=_cfg_float(entry.get("score", entry.get("relevance", 0.0)), 0.0),
                )
            elif isinstance(entry, (list, tuple)) and len(entry) == 2:
                item = MemoryItem(
                    id=str(entry[0]),
                    tier="episodic",
                    content=str(entry[1]),
                    summary=str(entry[1])[:120],
                    timestamp=self._now(),
                    session_id=session_id,
                )
            else:
                doc_id = getattr(entry, "id", None)
                if doc_id is None:
                    doc_id = f"dense:{idx}"
                text = str(getattr(entry, "text", getattr(entry, "content", "")))
                item = MemoryItem(
                    id=str(doc_id),
                    tier="episodic",
                    content=text,
                    summary=text[:120],
                    timestamp=self._now(),
                    session_id=session_id,
                    relevance=_cfg_float(getattr(entry, "score", 0.0), 0.0),
                )
            if item.id in seen:
                continue
            seen.add(item.id)
            out.append(item)
        return out

    def hybrid_recall(
        self,
        session_id: str,
        query: str,
        dense_results: Any = None,
        top_k: int = 5,
        tier: str = "episodic",
    ) -> list[MemoryItem]:
        """Recall via BM25 fusion + cross-encoder reranking (explicit opt-in).

        Unlike :meth:`recall`, calling this method is itself the opt-in:
        it attempts the hybrid path even when ``memory.rerank_enabled``
        is false (the outcome is still recorded honestly in
        ``last_recall_result``). When *dense_results* are given (in dense
        rank order — MemoryItems, ``{id, text, score?}`` dicts, or
        ``(id, text)`` pairs), they are the candidate pool; otherwise
        dense candidates are collected from the tiers with over-fetch.
        A lexical BM25 ranking is computed over the candidate texts and
        fused with the dense ranking (RRF) before reranking. Returns at
        most ``min(top_k, memory.rerank_top_n)`` items; on any
        plugin/model failure returns the dense order unchanged with
        ``rerank_applied: False`` + ``reason``.
        """
        top_k_int = _cfg_int(top_k, 5)
        if top_k_int is None:
            top_k_int = 5
        final_n = self._rerank_final_n(max(0, top_k_int))
        if final_n <= 0:
            _, info = self._apply_rerank(query, [], 0, attempt=True)
            self._record_recall(info, attempted=False)
            return []
        if dense_results is not None:
            dense = self._items_from_dense_results(session_id, dense_results)
            pool_limit: Optional[int] = None
        else:
            candidate_n = self._rerank_candidate_limit(final_n, overfetch=True)
            with self._lock:
                dense = self._collect_candidates(session_id, query, tier, candidate_n)
            pool_limit = candidate_n
        items, info = self._apply_rerank(
            query, dense, final_n, attempt=True, pool_limit=pool_limit
        )
        self._record_recall(info, attempted=True)
        return items

    def search(
        self,
        session_id: str,
        query: str,
        top_k: int = 5,
        tier: str = "all",
        dense_results: Any = None,
    ) -> list[MemoryItem]:
        """Search alias: :meth:`hybrid_recall` when *dense_results* are
        given, otherwise plain (settings-gated) :meth:`recall`."""
        if dense_results is not None:
            return self.hybrid_recall(
                session_id, query, dense_results=dense_results, top_k=top_k, tier=tier
            )
        return self.recall(session_id, query, top_k=top_k, tier=tier)

    @staticmethod
    def _parse_fact_id(memory_id: str) -> Optional[tuple[str, str]]:
        """Parse a semantic-fact id of the form ``fact:<category>:<key>``.

        The key may itself contain ``:`` (everything after the first colon
        following the category is the key), mirroring how ``recall()``
        builds ids as ``f"fact:{category}:{key}"``. Returns
        ``(category, key)``, or ``None`` for anything malformed: not a
        ``fact:`` id, missing the category/key separator, or an empty /
        whitespace-only category or key (e.g. ``"fact:"``, ``"fact:cat"``,
        ``"fact::key"``, ``"fact:cat:"``). Never raises.
        """
        if not isinstance(memory_id, str) or not memory_id.startswith("fact:"):
            return None
        category, sep, key = memory_id[len("fact:"):].partition(":")
        if not sep or not category.strip() or not key.strip():
            return None
        return category, key

    def forget(self, session_id: str, memory_id: str) -> bool:
        """Delete a specific memory across tiers. Returns True if anything removed.

        Malformed ids (non-string, empty/whitespace-only) are rejected up
        front with ``False`` and no tier is touched. Malformed ``fact:``
        ids (see :meth:`_parse_fact_id`) skip only the semantic tier —
        they never unpack-crash and never call ``delete_fact`` with empty
        parts — while the episodic/working tiers are still attempted.
        """
        if not isinstance(memory_id, str) or not memory_id.strip():
            logger.debug("forget ignored malformed memory_id: %r", memory_id)
            return False
        memory_id = memory_id.strip()
        removed = False
        with self._lock:
            # Episodic SQLite
            try:
                conn = self._connect_wal(self.episodic_db)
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

            # Semantic fact (parse fact:category:key — hardened)
            try:
                if memory_id.startswith("fact:"):
                    parsed = self._parse_fact_id(memory_id)
                    if parsed is None:
                        logger.debug(
                            "forget ignored malformed fact id: %r", memory_id
                        )
                    else:
                        category, key = parsed
                        if self.semantic.delete_fact(category, key):  # type: ignore[attr-defined]
                            removed = True
            except Exception as exc:  # noqa: BLE001
                logger.debug("Semantic forget skipped: %s", exc)

            # Archival ChromaDB (delete turns tagged with metadata.id == memory_id)
            if self.archival is not None and getattr(self.archival, "conversations", None) is not None:
                try:
                    found = self.archival.conversations.get(where={"id": memory_id})  # type: ignore[attr-defined]
                    del_ids = list((found or {}).get("ids") or [])
                    if del_ids:
                        self.archival.conversations.delete(ids=del_ids)  # type: ignore[attr-defined]
                        removed = True
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Archival forget skipped: %s", exc)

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
            conn = None
            try:
                conn = self._connect_wal(self.episodic_db)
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
            except Exception as exc:  # noqa: BLE001
                summary["errors"].append(f"episodic read: {exc}")
                return summary
            finally:
                if conn is not None:
                    conn.close()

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
                # Surface the degradation instead of silently pretending
                # LLM extraction succeeded; heuristics below still run.
                summary["errors"].append(f"fact extraction fallback: {exc}")
                extracted = self._heuristic_facts(combined)

            # Persist extracted facts
            for fact in extracted:
                try:
                    result = self.semantic.add_fact(  # type: ignore[attr-defined]
                        category=fact.category,
                        key=fact.key,
                        value=fact.value,
                        confidence=fact.confidence,
                    )
                    if result is False:
                        # SemanticStore reports DB errors via False, not raise.
                        raise RuntimeError("semantic store rejected fact")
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

    @staticmethod
    def _rank_procedural_rows(
        rows: list[sqlite3.Row],
        text_fn: Any,
        query: str,
        top_k: int,
    ) -> list[dict[str, Any]]:
        tokens = [t for t in re.findall(r"[a-z0-9_]+", (query or "").lower()) if len(t) >= 3][:8]
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            item = dict(row)
            hay = text_fn(item).lower()
            if not tokens:
                scored.append((0.6, item))
                continue
            hits = sum(1 for tok in tokens if tok in hay)
            if hits > 0:
                rel = 0.55 + 0.4 * (hits / len(tokens))
                item["relevance"] = round(rel, 4)
                scored.append((rel, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[: max(1, int(top_k or 3))]]

    def record_procedure(
        self,
        name: str,
        trigger_goal: str,
        playbook: str,
        *,
        tool_chain: Sequence[str] = (),
        source_path: str = "",
        git_commit: str = "",
        session_id: str = "__global__",
    ) -> bool:
        """Persist or update a verified reusable procedure/playbook in the 4th memory tier."""
        clean_name = str(name or "").strip()
        if not clean_name:
            return False
        now_iso = self._now()
        with self._lock:
            conn = self._connect_wal(self.procedural_db)
            try:
                conn.execute(
                    """
                    INSERT INTO procedures (name, trigger_goal, playbook, tool_chain, source_path, git_commit, session_id, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        trigger_goal=excluded.trigger_goal,
                        playbook=excluded.playbook,
                        tool_chain=excluded.tool_chain,
                        source_path=excluded.source_path,
                        git_commit=excluded.git_commit,
                        session_id=excluded.session_id,
                        updated_at=excluded.updated_at
                    """,
                    (
                        clean_name,
                        str(trigger_goal or ""),
                        str(playbook or ""),
                        json.dumps(list(tool_chain or [])),
                        str(source_path or ""),
                        str(git_commit or ""),
                        str(session_id or "__global__"),
                        now_iso,
                    ),
                )
                conn.commit()
                return True
            finally:
                conn.close()

    def recall_procedures(
        self,
        query: str,
        *,
        top_k: int = 3,
        session_id: Optional[str] = None,
        cross_session: bool = True,
    ) -> list[dict[str, Any]]:
        """Retrieve relevant procedural playbooks (respecting session isolation when requested)."""
        with self._lock:
            conn = self._connect_wal(self.procedural_db)
            conn.row_factory = sqlite3.Row
            try:
                if cross_session or not session_id:
                    rows = conn.execute("SELECT * FROM procedures ORDER BY id DESC LIMIT 100").fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM procedures WHERE session_id = ? ORDER BY id DESC LIMIT 100",
                        (session_id,),
                    ).fetchall()
            finally:
                conn.close()
        ranked = self._rank_procedural_rows(
            rows,
            lambda r: f"{r.get('name', '')} {r.get('trigger_goal', '')} {r.get('playbook', '')}",
            query,
            top_k,
        )
        for item in ranked:
            try:
                item["tool_chain"] = json.loads(item.get("tool_chain") or "[]")
            except Exception:  # noqa: BLE001
                item["tool_chain"] = []
        return ranked

    def record_reflexion(
        self,
        run_id: str,
        goal: str,
        tool: str,
        error: str,
        rule: str,
        *,
        session_id: str = "__global__",
    ) -> bool:
        """Record a distilled failure/recovery rule, deduplicating repeated (tool, rule) pairs."""
        clean_rule = str(rule or "").strip()[:500]
        if not clean_rule:
            return False
        clean_tool = str(tool or "").strip()
        norm_rule = re.sub(r"\s+", " ", clean_rule.lower())
        now_iso = self._now()
        with self._lock:
            conn = self._connect_wal(self.procedural_db)
            try:
                existing = conn.execute(
                    "SELECT id, rule FROM reflexions WHERE tool = ? AND session_id = ? ORDER BY id DESC LIMIT 40",
                    (clean_tool, str(session_id or "__global__")),
                ).fetchall()
                for row_id, row_rule in existing:
                    if re.sub(r"\s+", " ", str(row_rule or "").strip().lower()) == norm_rule:
                        conn.execute(
                            "UPDATE reflexions SET run_id = ?, error = ?, created_at = ? WHERE id = ?",
                            (str(run_id or ""), str(error or "")[:300], now_iso, int(row_id)),
                        )
                        conn.commit()
                        return True
                conn.execute(
                    """
                    INSERT INTO reflexions (run_id, goal, tool, error, rule, session_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(run_id or ""),
                        str(goal or "")[:300],
                        clean_tool,
                        str(error or "")[:300],
                        clean_rule,
                        str(session_id or "__global__"),
                        now_iso,
                    ),
                )
                conn.commit()
                return True
            finally:
                conn.close()

    def recall_reflexions(
        self,
        query: str,
        *,
        top_k: int = 3,
        session_id: Optional[str] = None,
        cross_session: bool = True,
    ) -> list[dict[str, Any]]:
        """Retrieve relevant Reflexion failure rules matching `query`."""
        with self._lock:
            conn = self._connect_wal(self.procedural_db)
            conn.row_factory = sqlite3.Row
            try:
                if cross_session or not session_id:
                    rows = conn.execute("SELECT * FROM reflexions ORDER BY id DESC LIMIT 100").fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM reflexions WHERE session_id = ? ORDER BY id DESC LIMIT 100",
                        (session_id,),
                    ).fetchall()
            finally:
                conn.close()
        return self._rank_procedural_rows(
            rows,
            lambda r: f"{r.get('tool', '')} {r.get('goal', '')} {r.get('rule', '')}",
            query,
            top_k,
        )

    def tune_from_trajectories(self, *, max_hints: int = 6) -> dict[str, Any]:
        """Distill recurring Reflexion rules and failures into `learned_hints.json` for planner prompts."""
        hints_path = self.persist_dir / "learned_hints.json"
        seen: dict[str, int] = {}
        ordered_rules: list[str] = []
        with self._lock:
            conn = self._connect_wal(self.procedural_db)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT tool, rule FROM reflexions ORDER BY id DESC LIMIT 120"
                ).fetchall()
            finally:
                conn.close()
        for r in rows:
            rule = str(r["rule"] or "").strip()
            if not rule:
                continue
            seen[rule] = seen.get(rule, 0) + 1
            if rule not in ordered_rules:
                ordered_rules.append(rule)
        ordered_rules.sort(key=lambda rule: seen.get(rule, 1), reverse=True)
        top_hints = ordered_rules[: max(1, int(max_hints or 6))]
        payload = {"updated_at": self._now(), "hints": top_hints}
        try:
            hints_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:  # noqa: BLE001
            return {"ok": False, "hints": top_hints, "error": str(exc)}
        return {"ok": True, "hints_count": len(top_hints), "hints": top_hints}

    def get_learned_hints(self, limit: int = 4) -> list[str]:
        """Return distilled planner hints generated by `tune_from_trajectories()`."""
        hints_path = self.persist_dir / "learned_hints.json"
        if not hints_path.is_file():
            return []
        try:
            data = json.loads(hints_path.read_text(encoding="utf-8"))
            hints = data.get("hints") if isinstance(data, dict) else []
            return [str(h) for h in (hints or []) if str(h).strip()][: max(1, int(limit or 4))]
        except Exception:  # noqa: BLE001
            return []

    def consolidate_all(self, *, limit_sessions: int = 10) -> dict[str, Any]:
        """Consolidate recent active sessions and tune planner hints during idle maintenance."""
        sessions: list[str] = []
        with self._lock:
            try:
                conn = self._connect_wal(self.episodic_db)
                rows = conn.execute(
                    "SELECT session_id, MAX(id) AS last_id FROM conversations GROUP BY session_id ORDER BY last_id DESC LIMIT ?",
                    (max(1, int(limit_sessions or 10)),),
                ).fetchall()
                sessions = [str(r[0]) for r in rows if r and r[0]]
                conn.close()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "sessions": 0, "error": str(exc)}
        facts_total = 0
        for sid in sessions:
            res = self.consolidate(sid)
            facts_total += int(res.get("facts_extracted", 0))
        tuned = self.tune_from_trajectories()
        return {"ok": True, "sessions": len(sessions), "facts_extracted": facts_total, "hints_tuned": tuned.get("hints_count", 0)}

    def profile(self, user_id: str = "default_user") -> dict[str, Any]:
        """Return the user profile: core facts + preferences + graph entities.

        Best-effort per tier: a failing tier never raises out of here and
        never blanks the other tiers. Failures keep the legacy sentinel
        shapes (``core={"_error": ...}``, ``facts/entities=[{"_error":
        ...}]``) for backwards compatibility *and* are additionally
        recorded under the new top-level ``"errors": {tier: message}``
        key. A graph tier that is simply unavailable (``self.graph is
        None``, e.g. it failed to initialise) yields ``entities=[]`` plus
        ``errors["graph"]`` rather than a misleading AttributeError
        sentinel.
        """
        profile: dict[str, Any] = {
            "user_id": user_id,
            "core": {},
            "facts": [],
            "entities": [],
            "stats": dict(self._stats),
            "errors": {},
        }

        with self._lock:
            # Active Evolution Lessons (lessons.sqlite)
            if tier in {"all", "procedural", "lessons"} and cross_session:
                try:
                    from .evolution_loop import EvolutionLoop  # noqa: PLC0415

                    evo_lessons = EvolutionLoop().list_active_lessons(query, limit=min(3, limit))
                    for l_row in evo_lessons:
                        lmid = f"lesson:{l_row['id']}"
                        if lmid in seen_ids:
                            continue
                        seen_ids.add(lmid)
                        ltext = str(l_row.get("lesson") or "").strip()
                        if ltext:
                            results.append(
                                MemoryItem(
                                    id=lmid,
                                    tier="lesson",
                                    content=ltext,
                                    summary=ltext[:120],
                                    timestamp=str(l_row.get("created_at") or self._now()),
                                    session_id=session_id,
                                    metadata={"source": "lessons.sqlite"},
                                    relevance=0.82,
                                )
                            )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Lessons recall skipped: %s", exc)

            # Core memory
            try:
                core = getattr(self.core, "core_memory", {}) or {}
                profile["core"] = dict(core)
            except Exception as exc:  # noqa: BLE001
                profile["core"] = {"_error": str(exc)}
                profile["errors"]["core"] = str(exc)

            # Semantic facts
            try:
                profile["facts"] = self.semantic.get_facts()  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                profile["facts"] = [{"_error": str(exc)}]
                profile["errors"]["semantic"] = str(exc)

            # Graph entities
            if self.graph is None:
                profile["entities"] = []
                profile["errors"]["graph"] = "graph tier unavailable"
            else:
                try:
                    kg_entities = self.graph.query("", limit=50)  # type: ignore[attr-defined]
                    profile["entities"] = [asdict(e) for e in kg_entities]
                except Exception as exc:  # noqa: BLE001
                    profile["entities"] = [{"_error": str(exc)}]
                    profile["errors"]["graph"] = str(exc)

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

    def _rerank_status(self) -> dict[str, Any]:
        """Rerank config/availability for health(). Never loads the model."""
        status: dict[str, Any] = {
            "enabled": self._rerank_enabled,
            "top_n": self._rerank_top_n,
            "overfetch": self._rerank_overfetch,
            "configured_model_path": self._rerank_model_path,
            "available": False,
            "reason": "reranking disabled (memory.rerank_enabled=false)"
            if not self._rerank_enabled
            else None,
            "model_path": None,
            "model_loaded": False,
        }
        try:
            plugin = self._rerank_plugin
            if plugin is None:
                from jarvis_one.plugins.memory_rerank.plugin import MemoryRerankPlugin

                plugin = MemoryRerankPlugin(model_path=self._rerank_model_path)
                plugin.allow_model_download = self._rerank_allow_download
                plugin.api_only = self._rerank_api_only
                if self._rerank_api_base:
                    plugin.api_base = self._rerank_api_base
            plugin_status = plugin.model_status()
            status["available"] = bool(plugin_status.get("available"))
            status["reason"] = plugin_status.get("reason")
            status["model_path"] = plugin_status.get("model_path")
            status["model_loaded"] = bool(plugin_status.get("model_loaded"))
        except Exception as exc:  # noqa: BLE001 - health must never raise
            status["reason"] = f"memory_rerank plugin unavailable: {exc}"
        return status

    def health(self) -> dict[str, Any]:
        """Return per-tier health for diagnostics.

        Includes ``stats`` (with the honest ``stored`` /
        ``remember_failed`` counters) and ``last_remember`` — a snapshot
        copy of the most recent :meth:`remember` outcome, including its
        per-tier ``errors`` — so callers that only receive the plain
        ``str`` memory id can still surface a primary-tier failure.
        Also includes ``rerank`` (config + model availability, without
        loading the model) and ``last_recall`` — a snapshot copy of the
        most recent recall's rerank outcome (``rerank_applied`` +
        ``reason``), so a rerank fallback is visible to callers that
        only see the returned items.
        """
        last = getattr(self, "last_remember_result", {}) or {}
        last_snapshot = {
            **last,
            "tiers_succeeded": list(last.get("tiers_succeeded", [])),
            "errors": dict(last.get("errors", {})),
        }
        last_recall = dict(getattr(self, "last_recall_result", {}) or {})
        return {
            "working": "ok",
            "episodic_sqlite": Path(self.episodic_db).exists(),
            "episodic_vector": self.episodic_vec is not None,
            "semantic_sqlite": True,
            "procedural_sqlite": self.procedural_db.exists(),
            "archival_vector": self.archival is not None,
            "graph": self.graph is not None,
            "stats": dict(self._stats),
            "last_remember": last_snapshot,
            "rerank": self._rerank_status(),
            "last_recall": last_recall,
        }

    # ── L4-05 time-scoped foresight & L4-04 permission-filtered 2-hop graph ──

    def _scoped_store(self):
        store = getattr(self, "_time_scoped_store", None)
        if store is None:
            from .memory_extensions import TimeScopedFactStore

            db_path = Path(self.episodic_db).parent / "time_scoped_facts.sqlite"
            store = TimeScopedFactStore(db_path)
            self._time_scoped_store = store
        return store

    def remember_scoped(
        self,
        *,
        principal_id: str,
        key: str,
        value: str,
        effective_from: Optional[float] = None,
        valid_until: Optional[float] = None,
        timezone_name: str = "UTC",
        priority: int = 0,
        source: str = "user",
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Store a time-bounded foresight fact or temporary override (L4-05)."""
        return self._scoped_store().put(
            principal_id=principal_id,
            key=key,
            value=value,
            effective_from=effective_from,
            valid_until=valid_until,
            timezone_name=timezone_name,
            priority=priority,
            source=source,
            now=now,
        ).to_dict()

    def effective_fact(
        self,
        *,
        principal_id: str,
        key: str,
        at: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Resolve the active fact for ``(principal_id, key)`` at time ``at``."""
        fact = self._scoped_store().effective_fact(principal_id=principal_id, key=key, at=at)
        return fact.to_dict() if fact is not None else None

    def revoke_scoped_fact(self, fact_id: str, *, principal_id: str) -> bool:
        """Revoke a time-scoped fact immediately for the owning principal."""
        return self._scoped_store().revoke(fact_id, principal_id=principal_id)

    def traverse_graph(
        self,
        start_nodes: list[str],
        edges: list[Any],
        *,
        is_node_permitted: Any,
        edge_types: Optional[list[str]] = None,
        direction: str = "out",
        max_hops: int = 2,
        max_fanout: int = 20,
        min_confidence: float = 0.0,
    ) -> list[dict[str, Any]]:
        """Permission-filtered 1-hop / 2-hop typed graph traversal (L4-04)."""
        from .memory_extensions import traverse_typed_graph

        hits = traverse_typed_graph(
            start_nodes,
            edges,
            is_node_permitted=is_node_permitted,
            edge_types=edge_types,
            direction=direction,
            max_hops=max_hops,
            max_fanout=max_fanout,
            min_confidence=min_confidence,
        )
        return [h.to_dict() for h in hits]

    # ── Phase 1 Unified Shared Brain (HGP + Trust Rings + Split-Brain Fix) ──

    def _suppressed_contents(self, *, limit: int = 400) -> set[str]:
        bio = getattr(self, "biomimetic", None)
        if bio is None or not hasattr(bio, "suppressed_contents"):
            return set()
        try:
            return set(bio.suppressed_contents(limit=limit) or set())
        except Exception:  # noqa: BLE001
            return set()

    def brain_remember(
        self,
        content: str,
        *,
        entity: str = "",
        slot: str = "",
        category: str = "general",
        network: str = "world",
        wing: str = "global_user",
        room: str = "",
        agent_id: str = "jarvis",
        trust_ring: int = 0,
        valid_until: Optional[str] = None,
        subject: str = "",
        predicate: str = "",
        obj: str = "",
        confidence: float = 0.9,
        importance: float = 0.75,
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Single-owner write path enforcing Trust Rings, wings, MutableRAG superseding, and HGP triples."""
        from .biomimetic_memory import EXTERNAL_WING, TRUST_RING_EXTERNAL, _normalize_wing

        ring = max(0, min(TRUST_RING_EXTERNAL, int(trust_ring)))
        eff_wing = _normalize_wing(wing, ring)
        agent = str(agent_id or "jarvis").strip()[:80]
        bio = getattr(self, "biomimetic", None)
        text = str(content or "").strip()
        if not text and subject and predicate and obj:
            text = f"{subject} {predicate} {obj}"
        if not text:
            return {"ok": False, "reason": "content (or subject/predicate/obj) is required"}

        with self._lock:
            result: dict[str, Any] = {
                "ok": True,
                "wing": eff_wing,
                "room": str(room or ""),
                "trust_ring": ring,
                "source_agent": agent,
            }
            if bio is not None:
                bio_res = bio.retain(
                    text,
                    network=network,
                    entity=entity or (subject if subject else ""),
                    slot=slot or (predicate if predicate else ""),
                    confidence=confidence,
                    importance=importance,
                    session_id="__global__" if eff_wing != EXTERNAL_WING else "external",
                    metadata={**(metadata or {}), "category": category},
                    bypass_gate=True,
                    wing=eff_wing,
                    room=room,
                    trust_ring=ring,
                    source_agent=agent,
                    valid_until=valid_until,
                )
                result["node"] = bio_res
                if not bio_res.get("ok"):
                    return bio_res
                # Sync MutableRAG superseded texts to archival_chroma so stale vectors are suppressed/removed
                if bio_res.get("superseded_ids") and self.archival is not None:
                    try:
                        suppressed_texts = self._suppressed_contents(limit=100)
                        col = getattr(self.archival, "conversations", None)
                        if col is not None and suppressed_texts:
                            raw = col.get(include=["documents"])
                            del_ids = [
                                did
                                for did, doc in zip(raw.get("ids") or [], raw.get("documents") or [])
                                if str(doc or "").strip().lower() in suppressed_texts
                            ]
                            if del_ids:
                                col.delete(ids=del_ids)
                                result["archival_superseded_deleted"] = len(del_ids)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("archival superseded sync skipped: %s", exc)
                if subject and predicate and obj:
                    result["triple"] = bio.add_triple(
                        subject,
                        predicate,
                        obj,
                        wing=eff_wing,
                        room=room,
                        confidence=confidence,
                        valid_until=valid_until,
                        source_agent=agent,
                        trust_ring=ring,
                    )
                    if ring < TRUST_RING_EXTERNAL and self.graph is not None:
                        try:
                            from jarvis_one.memory.knowledge_graph import Entity, Relationship

                            self.graph.add_entity(
                                Entity(entity_type="concept", name=subject.strip(), source=agent, confidence=confidence)
                            )
                            self.graph.add_entity(
                                Entity(entity_type="concept", name=obj.strip(), source=agent, confidence=confidence)
                            )
                            self.graph.add_relationship(
                                Relationship(
                                    source=subject.strip(),
                                    target=obj.strip(),
                                    relationship_type=predicate.strip().upper().replace(" ", "_"),
                                )
                            )
                            result["graph_synced"] = True
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("knowledge_graph sync skipped: %s", exc)
            # Only Ring 0/1 structured owner slots update semantic.sqlite.
            if ring < TRUST_RING_EXTERNAL and eff_wing == "global_user" and (entity and slot) and not valid_until:
                try:
                    self.semantic.add_fact(
                        category=str(category or entity or "general"),
                        key=str(slot),
                        value=text,
                    )
                    result["semantic_updated"] = True
                except Exception as exc:  # noqa: BLE001
                    logger.debug("semantic sync skipped during brain_remember: %s", exc)
            # Optional vector write tagged with wing/room/trust_ring/source_agent/quarantined.
            if self.archival is not None and getattr(self.archival, "conversations", None) is not None:
                try:
                    meta_tag = {
                        "wing": eff_wing,
                        "room": str(room or ""),
                        "trust_ring": ring,
                        "source_agent": agent,
                        "entity": str(entity or ""),
                        "slot": str(slot or ""),
                        "quarantined": False,
                        "session_id": f"agent:{agent}",
                    }
                    if valid_until:
                        meta_tag["valid_until"] = str(valid_until)
                    if hasattr(self.archival, "store_memory"):
                        self.archival.store_memory(
                            content=text,
                            category="conversations",
                            metadata=meta_tag,
                        )
                    result["archival_indexed"] = True
                except Exception as exc:  # noqa: BLE001
                    logger.debug("archival write skipped during brain_remember: %s", exc)
        return result

    def brain_forget(
        self,
        query: str = "",
        *,
        memory_id: str = "",
        node_id: Optional[int] = None,
        entity: str = "",
        slot: str = "",
        category: str = "",
        wing: str = "global_user",
        agent_id: str = "jarvis",
        trust_ring: int = 0,
    ) -> dict[str, Any]:
        """Single-owner soft-delete + tombstone syncing biomimetic, semantic.sqlite, and archival_chroma."""
        from .biomimetic_memory import TRUST_RING_EXTERNAL, _normalize_wing

        ring = max(0, min(TRUST_RING_EXTERNAL, int(trust_ring)))
        eff_wing = _normalize_wing(wing, ring)
        with self._lock:
            out: dict[str, Any] = {"ok": True, "wing": eff_wing, "trust_ring": ring}
            if memory_id:
                out["legacy_forgotten"] = self.forget("default", memory_id)
            bio = getattr(self, "biomimetic", None)
            if bio is not None:
                out["biomimetic"] = bio.forget_matching(
                    query,
                    node_id=node_id,
                    entity=entity,
                    slot=slot,
                    wing=eff_wing,
                    trust_ring=ring,
                    source_agent=agent_id,
                )
            if ring < TRUST_RING_EXTERNAL and eff_wing == "global_user":
                sem_removed = 0
                try:
                    target_key = (slot or "").strip()
                    target_cats = [c.strip() for c in (category, entity, "general") if c and c.strip()]
                    if target_key:
                        for f in list(self.semantic.get_facts() or []):
                            f_cat = str(f.get("category") or "")
                            f_key = str(f.get("key") or "")
                            if f_key.lower() == target_key.lower() and (
                                not category or f_cat.lower() in {c.lower() for c in target_cats}
                            ):
                                if self.semantic.delete_fact(f_cat, f_key):
                                    sem_removed += 1
                    elif query.strip():
                        q_low = query.strip().lower()
                        for f in list(self.semantic.get_facts() or []):
                            f_cat = str(f.get("category") or "")
                            f_key = str(f.get("key") or "")
                            f_val = str(f.get("value") or "")
                            if q_low in f_key.lower() or q_low in f_val.lower():
                                if self.semantic.delete_fact(f_cat, f_key):
                                    sem_removed += 1
                except Exception:  # noqa: BLE001
                    sem_removed = 0
                out["semantic_deleted"] = sem_removed > 0
                out["semantic_deleted_count"] = sem_removed
            # Delete matching docs across ALL archival_chroma vectors (not just first 500) for Ring 0/1.
            if (
                ring < TRUST_RING_EXTERNAL
                and query.strip()
                and self.archival is not None
                and getattr(self.archival, "conversations", None) is not None
            ):
                try:
                    q_str = query.strip()
                    q_low = q_str.lower()
                    del_ids: list[str] = []
                    try:
                        found = self.archival.conversations.get(where_document={"$contains": q_str})  # type: ignore[attr-defined]
                        del_ids = list((found or {}).get("ids") or [])
                    except Exception:  # noqa: BLE001
                        found = self.archival.conversations.get(limit=5000)  # type: ignore[attr-defined]
                        del_ids = [
                            doc_id
                            for doc_id, doc_txt in zip(
                                (found or {}).get("ids") or [],
                                (found or {}).get("documents") or [],
                            )
                            if doc_txt and q_low in str(doc_txt).lower()
                        ]
                    if del_ids:
                        self.archival.conversations.delete(ids=del_ids)  # type: ignore[attr-defined]
                    out["archival_deleted"] = len(del_ids)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("archival delete skipped during brain_forget: %s", exc)
        return out

    def brain_recall(
        self,
        query: str,
        *,
        session_id: str = "default",
        wings: Optional[list[str]] = None,
        room: Optional[str] = None,
        max_trust_ring: Optional[int] = None,
        top_k: int = 8,
        cross_session: bool = True,
        rerank: bool = True,
    ) -> dict[str, Any]:
        """Merged recall across biomimetic 2-hop typed graph + HGP triples + archival_chroma + local reranker."""
        limit = max(1, min(int(top_k or 8), 30))
        bio = getattr(self, "biomimetic", None)
        suppressed = self._suppressed_contents()
        bio_hits: list[dict[str, Any]] = []
        triples: list[dict[str, Any]] = []
        if bio is not None:
            try:
                bio_hits = bio.recall(
                    query,
                    top_k=limit,
                    session_id=session_id,
                    cross_session=cross_session,
                    wings=wings,
                    room=room,
                    max_trust_ring=max_trust_ring,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("biomimetic recall skipped in brain_recall: %s", exc)
            try:
                triples = bio.query_triples(wings=wings, max_trust_ring=max_trust_ring, limit=12)
            except Exception as exc:  # noqa: BLE001
                logger.debug("triples query skipped in brain_recall: %s", exc)

        # Merge into MemoryItem candidates for optional local qwen3-reranker-0.6b-q8_0.gguf.
        merged: list[MemoryItem] = []
        seen_norm: set[str] = set()
        for h in bio_hits:
            h_meta = h.get("metadata") if isinstance(h.get("metadata"), dict) else {}
            h_wing = str(h.get("wing") or h_meta.get("wing") or "global_user")
            if wings is not None and h_wing not in set(wings):
                continue
            txt = str(h.get("content") or "").strip()
            norm = txt.lower()
            if not txt or norm in suppressed or norm in seen_norm:
                continue
            seen_norm.add(norm)
            item_meta = {
                **h_meta,
                "wing": h.get("wing", "global_user"),
                "room": h.get("room", ""),
                "entity": h.get("entity", ""),
                "slot": h.get("slot", ""),
                "trust_ring": h.get("trust_ring", 0),
                "source_agent": h.get("source_agent", "jarvis"),
                "valid_until": h.get("valid_until"),
                "hop_depth": h.get("hop_depth", 0),
                "typed_graph_score": h.get("typed_graph_score", 0.0),
                "neighbors": h.get("neighbors", []),
            }
            merged.append(
                MemoryItem(
                    id=f"bio:{h.get('id')}",
                    tier=f"bio:{h.get('network', 'world')}",
                    content=txt,
                    summary=txt[:160],
                    timestamp=str(h.get("valid_from") or self._now()),
                    session_id=str(h.get("session_id") or session_id),
                    metadata=item_meta,
                    relevance=float(h.get("score") or 0.0),
                )
            )

        # Include matching semantic/archival candidates; items without wing
        # metadata are treated as global_user and excluded from restricted recalls.
        allow_global = wings is None or "global_user" in wings
        with self._lock:
            mem_items = self._collect_candidates(
                session_id,
                query,
                "semantic",
                limit,
                cross_session=cross_session,
                wings=wings,
            )
        for item in mem_items:
            norm = str(item.content or "").strip().lower()
            if not norm or norm in suppressed or norm in seen_norm:
                continue
            if max_trust_ring is not None and int(item.metadata.get("trust_ring", 0) or 0) > int(max_trust_ring):
                continue
            if wings is not None and str(item.metadata.get("wing") or "global_user") not in wings:
                continue
            seen_norm.add(norm)
            merged.append(item)

        exact_tokens = [
            tok.lower()
            for tok in re.findall(
                r"\b\d{4}\.\d{4,5}\b|https?://\S+|[A-Za-z0-9_.-]+\.(?:py|md|yaml|json|sqlite)\b",
                query,
            )
        ]
        if exact_tokens:
            for item in merged:
                hay = f"{item.content} {item.metadata}".lower()
                if any(tok in hay for tok in exact_tokens):
                    item.relevance = float(item.relevance) + 0.75

        merged.sort(key=lambda m: (m.relevance, m.timestamp), reverse=True)
        rerank_info: dict[str, Any] = {"rerank_applied": False}
        if rerank and self._rerank_enabled and merged:
            merged, rerank_info = self._apply_rerank(query, merged, limit, attempt=True, pool_limit=max(limit * 2, limit))
        else:
            merged = merged[:limit]

        return {
            "ok": True,
            "query": query,
            "count": len(merged),
            "memories": [
                {
                    "id": m.id,
                    "tier": m.tier,
                    "content": m.content,
                    "score": round(float(m.rerank_score if m.rerank_score is not None else m.relevance), 4),
                    "timestamp": m.timestamp,
                    "metadata": m.metadata,
                }
                for m in merged
            ],
            "triples": triples,
            "active_overrides": bio.active_overrides(wing=(wings[0] if wings and len(wings) == 1 else "global_user"), limit=6)
            if (bio is not None and allow_global)
            else [],
            "rerank": rerank_info,
        }

    def brain_brief(self, *, wing: str = "global_user", limit: int = 8) -> dict[str, Any]:
        """Compact Core Context + ACTIVE OVERRIDES + latest working brief."""
        bio = getattr(self, "biomimetic", None)
        overrides = bio.active_overrides(wing=wing, limit=limit) if bio is not None else []
        triples = bio.query_triples(wings=[wing], max_trust_ring=1, limit=10) if bio is not None else []
        facts: list[dict[str, Any]] = []
        if wing == "global_user":
            try:
                facts = list(self.semantic.get_facts() or [])[:10]
            except Exception:  # noqa: BLE001
                facts = []
        return {
            "ok": True,
            "wing": wing,
            "facts": facts,
            "triples": triples,
            "active_overrides": overrides,
            "suppressed_count": len(self._suppressed_contents()),
        }

    def sync_knowledge_graph(self, *, wing: str = "global_user") -> dict[str, Any]:
        """Materialize active Ring-0/1 HGP triples and semantic facts into knowledge_graph.json."""
        if self.graph is None:
            return {"ok": False, "reason": "knowledge graph unavailable"}
        from jarvis_one.memory.knowledge_graph import Entity, Relationship

        entities_added = 0
        rels_added = 0
        with self._lock:
            bio = getattr(self, "biomimetic", None)
            if bio is not None:
                for t in bio.query_triples(wings=[wing], max_trust_ring=1, limit=200):
                    subj = str(t.get("subject") or "").strip()
                    pred = str(t.get("predicate") or "").strip().upper().replace(" ", "_")
                    obj = str(t.get("object") or "").strip()
                    if not (subj and pred and obj):
                        continue
                    if self.graph.add_entity(
                        Entity(entity_type="concept", name=subj, source=str(t.get("source_agent") or "biomimetic"), confidence=float(t.get("confidence") or 0.9))
                    ):
                        entities_added += 1
                    if self.graph.add_entity(
                        Entity(entity_type="concept", name=obj, source=str(t.get("source_agent") or "biomimetic"), confidence=float(t.get("confidence") or 0.9))
                    ):
                        entities_added += 1
                    if self.graph.add_relationship(Relationship(source=subj, target=obj, relationship_type=pred)):
                        rels_added += 1
            if wing == "global_user":
                try:
                    for fact in list(self.semantic.get_facts() or []):
                        key = str(fact.get("key") or "").strip()
                        val = str(fact.get("value") or "").strip()
                        cat = str(fact.get("category") or "general").strip()
                        if not (key and val):
                            continue
                        if self.graph.add_entity(
                            Entity(entity_type="person" if key in {"user_name", "name"} else "fact", name=val, properties={"category": cat, "key": key}, source="semantic")
                        ):
                            entities_added += 1
                        if "user" in self.graph.entities:
                            if self.graph.add_relationship(Relationship(source="user", target=val, relationship_type=key.upper().replace(" ", "_"))):
                                rels_added += 1
                        else:
                            if self.graph.add_entity(Entity(entity_type="slot", name=key, properties={"category": cat}, source="semantic")):
                                entities_added += 1
                            if self.graph.add_relationship(Relationship(source=key, target=val, relationship_type="VALUE")):
                                rels_added += 1
                except Exception as exc:  # noqa: BLE001
                    logger.debug("semantic -> knowledge_graph sync skipped: %s", exc)
            if hasattr(self.graph, "_save"):
                self.graph._save()
        return {
            "ok": True,
            "path": str(self.persist_dir / "knowledge_graph.json"),
            "entities_added": entities_added,
            "relationships_added": rels_added,
            "total_entities": len(getattr(self.graph, "entities", {})),
            "total_relationships": len(getattr(self.graph, "relationships", [])),
        }

    def brain_status(self) -> dict[str, Any]:
        bio = getattr(self, "biomimetic", None)
        base = self.health()
        base["biomimetic"] = bio.stats() if bio is not None else {"available": False}
        base["suppressed_count"] = len(self._suppressed_contents())
        return base
