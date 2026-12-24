"""Biomimetic 4-Network Graph Memory + SurprisalGate + MutableRAG Reconsolidation.

Implements verified 2026 memory engineering patterns on a single local SQLite WAL
database with zero extra model overhead:
  * **Four Epistemic Networks** (*Hindsight*, ACL 2026):
      - ``world``       : current factual ground truth (entity/slot, temporal valid_from/superseded_at)
      - ``experience``  : episodic tool runs, actions, and real verified outcomes
      - ``observation`` : consolidated evidence-backed beliefs synthesized from traces
      - ``opinion``     : confidence-weighted heuristics/lessons learned from failures
  * **SurprisalGate** (*Mnemos*, early 2026):
      - Blocks low-surprisal conversational filler ("ok", "thanks", "hi") and
        near-duplicate routine text from polluting long-term vector/graph memory.
  * **MutableRAG Reconsolidation** (*Mnemos*, early 2026):
      - When a new ``world`` or ``opinion`` node updates/contradicts an existing
        active ``(network, entity, slot)``, marks the old node ``superseded_at``
        and records an explicit ``contradicts`` causal edge.
  * **Typed Graph + Decay / Reinforcement**:
      - Edges carry typed relations (``entity``, ``temporal``, ``semantic``,
        ``causal``, ``fixes``, ``causes``, ``contradicts``, ``supports``).
      - Verified task wins call ``reinforce()``; idle maintenance calls ``apply_decay()``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from .paths import DATA_DIR

NETWORKS = frozenset({"world", "experience", "observation", "opinion"})
EDGE_TYPES = frozenset({"entity", "temporal", "semantic", "causal", "fixes", "causes", "depends_on", "contradicts", "supports"})
_HIGH_SIGNAL_EDGE_WEIGHTS: dict[str, float] = {
    "fixes": 1.25,
    "causes": 1.20,
    "depends_on": 1.15,
    "contradicts": 1.10,
    "causal": 1.05,
    "supports": 1.0,
    "semantic": 0.85,
    "temporal": 0.75,
    "entity": 0.70,
}

# Trust Rings (OWASP LLM01:2026 / Zero-Poisoning isolation):
#   Ring 0: owner HUD, CLI, VS Code, Antigravity IDE, OS telemetry
#   Ring 1: internal sub-workers, Reflexion lessons, candidate skills
#   Ring 3: webpages, PDFs, RSS/feeds, external WhatsApp contacts
TRUST_RING_OWNER = 0
TRUST_RING_WORKER = 1
TRUST_RING_EXTERNAL = 3
EXTERNAL_WING = "external_knowledge"
DEFAULT_WING = "global_user"


def _compute_content_hash(*parts: Any) -> str:
    payload = "|".join(str(p or "").strip().lower() for p in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalize_wing(wing: str, trust_ring: int) -> str:
    """Enforce Trust Ring wing isolation: Ring 3 can NEVER write into global_user or project:*."""
    raw = str(wing or "").strip()
    if trust_ring >= TRUST_RING_EXTERNAL:
        if raw.startswith("contact:") and len(raw) > len("contact:"):
            return raw[:120]
        return EXTERNAL_WING
    return (raw or DEFAULT_WING)[:120]


def _is_expired(valid_until: Optional[str], now_dt: datetime) -> bool:
    if not valid_until:
        return False
    try:
        dt = datetime.fromisoformat(str(valid_until).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return now_dt >= dt
    except ValueError:
        return False

_TOKEN_RE = re.compile(r"[a-z0-9_.:/-]+")
_FILLER_RE = re.compile(
    r"^\s*(?:ok(?:ay)?|k|hi+|hello+|hey+|thanks?|thank\s+you|thx|cool|nice|got\s+it|sure|yes|yep|no|nope|bye|good\s*(?:morning|night|evening))\s*[.!?]*\s*$",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(str(text or "").lower()) if len(t) >= 2}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / max(1, len(a | b))


class SurprisalGate:
    """Fast predictive-coding novelty filter preventing filler bloat in archival memory."""

    def __init__(self, *, threshold: float = 0.25, window: int = 12) -> None:
        self.threshold = max(0.05, min(float(threshold), 0.95))
        self.window = max(3, int(window))
        self._recent_tokens: list[set[str]] = []

    def evaluate(
        self,
        text: str,
        *,
        recent_context: Optional[Sequence[str]] = None,
        has_facts: bool = False,
    ) -> dict[str, Any]:
        raw = str(text or "").strip()
        if not raw:
            return {"novel": False, "surprisal": 0.0, "reason": "empty"}
        if has_facts:
            return {"novel": True, "surprisal": 1.0, "reason": "structured_facts"}
        if _FILLER_RE.match(raw):
            return {"novel": False, "surprisal": 0.05, "reason": "filler"}
        if len(raw) < 6 and not any(ch.isdigit() for ch in raw):
            return {"novel": False, "surprisal": 0.1, "reason": "too_short"}

        toks = _tokens(raw)
        if not toks:
            return {"novel": False, "surprisal": 0.05, "reason": "no_tokens"}

        pool = list(self._recent_tokens)
        if recent_context:
            for item in recent_context[-self.window :]:
                pool.append(_tokens(item))
        max_sim = max((_jaccard(toks, prev) for prev in pool), default=0.0)
        surprisal = round(max(0.0, min(1.0, 1.0 - max_sim)), 4)

        self._recent_tokens.append(toks)
        if len(self._recent_tokens) > self.window:
            self._recent_tokens = self._recent_tokens[-self.window :]

        novel = surprisal >= self.threshold
        return {
            "novel": novel,
            "surprisal": surprisal,
            "max_similarity": round(max_sim, 4),
            "reason": "novel" if novel else "low_surprisal_duplicate",
        }


class BiomimeticMemory:
    """SQLite WAL 4-network biomimetic graph memory with reconsolidation and decay."""

    def __init__(self, db_path: Optional[Path] = None, *, gate_threshold: float = 0.25) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "biomimetic.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.gate = SurprisalGate(threshold=gate_threshold)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS nodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    network TEXT NOT NULL,
                    entity TEXT DEFAULT '',
                    slot TEXT DEFAULT '',
                    content TEXT NOT NULL,
                    confidence REAL DEFAULT 0.8,
                    importance REAL DEFAULT 0.6,
                    reinforcements INTEGER DEFAULT 0,
                    session_id TEXT DEFAULT '__global__',
                    metadata_json TEXT DEFAULT '{}',
                    valid_from TEXT NOT NULL,
                    superseded_at TEXT,
                    last_accessed TEXT NOT NULL,
                    wing TEXT NOT NULL DEFAULT 'global_user',
                    room TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL DEFAULT '',
                    trust_ring INTEGER NOT NULL DEFAULT 0,
                    source_agent TEXT NOT NULL DEFAULT 'jarvis',
                    valid_until TEXT,
                    quarantined INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_bio_nodes_net ON nodes(network, superseded_at);
                CREATE INDEX IF NOT EXISTS idx_bio_nodes_slot ON nodes(network, entity, slot, superseded_at);
                CREATE TABLE IF NOT EXISTS edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    src_id INTEGER NOT NULL,
                    dst_id INTEGER NOT NULL,
                    edge_type TEXT NOT NULL,
                    weight REAL DEFAULT 1.0,
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bio_edges_src ON edges(src_id, edge_type);
                CREATE INDEX IF NOT EXISTS idx_bio_edges_dst ON edges(dst_id, edge_type);
                CREATE TABLE IF NOT EXISTS triples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subject TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    object TEXT NOT NULL,
                    wing TEXT NOT NULL DEFAULT 'global_user',
                    room TEXT NOT NULL DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 0.9,
                    valid_from TEXT NOT NULL,
                    valid_until TEXT,
                    superseded_at TEXT,
                    source_agent TEXT NOT NULL DEFAULT 'jarvis',
                    trust_ring INTEGER NOT NULL DEFAULT 0,
                    content_hash TEXT NOT NULL DEFAULT '',
                    last_accessed TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bio_triples_lookup ON triples(subject, predicate, wing, superseded_at);
                CREATE TABLE IF NOT EXISTS tombstones (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content_hash TEXT NOT NULL,
                    content_norm TEXT NOT NULL,
                    wing TEXT NOT NULL DEFAULT 'global_user',
                    reason TEXT NOT NULL DEFAULT 'forgotten',
                    source_agent TEXT NOT NULL DEFAULT 'jarvis',
                    trust_ring INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bio_tombstones_hash ON tombstones(content_hash);
                """
            )
            # Idempotent schema migrations for pre-existing biomimetic.sqlite databases.
            existing_cols = {
                str(r["name"]) for r in conn.execute("PRAGMA table_info(nodes)").fetchall()
            }
            migrations = [
                ("wing", "ALTER TABLE nodes ADD COLUMN wing TEXT NOT NULL DEFAULT 'global_user'"),
                ("room", "ALTER TABLE nodes ADD COLUMN room TEXT NOT NULL DEFAULT ''"),
                ("content_hash", "ALTER TABLE nodes ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''"),
                ("trust_ring", "ALTER TABLE nodes ADD COLUMN trust_ring INTEGER NOT NULL DEFAULT 0"),
                ("source_agent", "ALTER TABLE nodes ADD COLUMN source_agent TEXT NOT NULL DEFAULT 'jarvis'"),
                ("valid_until", "ALTER TABLE nodes ADD COLUMN valid_until TEXT"),
                ("quarantined", "ALTER TABLE nodes ADD COLUMN quarantined INTEGER NOT NULL DEFAULT 0"),
            ]
            for col, ddl in migrations:
                if col not in existing_cols:
                    conn.execute(ddl)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bio_nodes_wing ON nodes(wing, room, superseded_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bio_nodes_hash ON nodes(content_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bio_triples_wing ON triples(wing, superseded_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bio_triples_hash ON triples(content_hash)")

    def retain(
        self,
        content: str,
        *,
        network: str = "experience",
        entity: str = "",
        slot: str = "",
        confidence: float = 0.8,
        importance: float = 0.6,
        session_id: str = "__global__",
        metadata: Optional[dict[str, Any]] = None,
        bypass_gate: bool = False,
        wing: str = DEFAULT_WING,
        room: str = "",
        trust_ring: int = TRUST_RING_OWNER,
        source_agent: str = "jarvis",
        valid_until: Optional[str] = None,
        quarantined: bool = False,
        content_hash: Optional[str] = None,
    ) -> dict[str, Any]:
        """Retain a memory node with SurprisalGate, Trust Ring isolation, Foresight TTL, and MutableRAG reconsolidation."""
        net = str(network or "experience").strip().lower()
        if net not in NETWORKS:
            return {"ok": False, "stored": False, "reason": f"invalid network {net!r}"}
        text = str(content or "").strip()[:1200]
        if not text:
            return {"ok": False, "stored": False, "reason": "empty content"}

        ring = max(TRUST_RING_OWNER, min(TRUST_RING_EXTERNAL, int(trust_ring)))
        req_wing = str(wing or DEFAULT_WING).strip()
        eff_wing = _normalize_wing(wing, ring)
        isolated = eff_wing != req_wing
        eff_room = str(room or "").strip()[:120]
        agent = str(source_agent or "jarvis").strip()[:80]
        ent = str(entity or "").strip().lower()[:80]
        slt = str(slot or "").strip().lower()[:80]
        has_structured_slot = bool(ent and slt)
        chash = str(content_hash or "").strip() or _compute_content_hash(net, eff_wing, ent, slt, text)
        ttl_val = str(valid_until).strip() if valid_until else None
        meta_obj = dict(metadata or {})
        meta_obj.setdefault("wing", eff_wing)
        if eff_room:
            meta_obj.setdefault("room", eff_room)
        meta_obj.setdefault("trust_ring", ring)
        meta_obj.setdefault("source_agent", agent)
        if ttl_val:
            meta_obj.setdefault("valid_until", ttl_val)
        if quarantined:
            meta_obj["quarantined"] = True

        # Ring 3 cannot mutate Ring 0/1 world/opinion slots; isolate safely as external observation/experience.
        if ring >= TRUST_RING_EXTERNAL and net in {"world", "opinion"}:
            net = "observation"

        if not bypass_gate and not has_structured_slot and net == "experience":
            verdict = self.gate.evaluate(text)
            if not verdict["novel"]:
                return {"ok": True, "stored": False, "gated": True, **verdict}

        now = _now_iso()
        superseded_ids: list[int] = []
        with self._connect() as conn:
            # Idempotent content-hash deduplication for active nodes in the same wing & network.
            dup = conn.execute(
                "SELECT id, trust_ring FROM nodes WHERE content_hash = ? AND wing = ? AND network = ? AND superseded_at IS NULL LIMIT 1",
                (chash, eff_wing, net),
            ).fetchone()
            if dup is not None and not ttl_val:
                if int(dup["trust_ring"] or 0) >= ring:
                    conn.execute(
                        "UPDATE nodes SET confidence = MAX(confidence, ?), importance = MIN(1.0, importance + 0.05), "
                        "reinforcements = reinforcements + 1, last_accessed = ? WHERE id = ?",
                        (float(confidence), now, int(dup["id"])),
                    )
                return {
                    "ok": True,
                    "stored": True,
                    "deduplicated": True,
                    "reinforced_existing": True,
                    "node_id": int(dup["id"]),
                    "network": net,
                    "wing": eff_wing,
                    "trust_ring": ring,
                    "superseded_ids": [],
                }

            # MutableRAG reconsolidation on matching active (network, wing, entity, slot).
            if has_structured_slot and net in {"world", "opinion", "observation"}:
                existing = conn.execute(
                    "SELECT id, content, trust_ring, valid_until FROM nodes "
                    "WHERE network = ? AND wing = ? AND entity = ? AND slot = ? AND superseded_at IS NULL",
                    (net, eff_wing, ent, slt),
                ).fetchall()
                for row in existing:
                    old_ring = int(row["trust_ring"] or 0)
                    # Trust Ring rule: lower-privilege writes CANNOT supersede higher-privilege facts.
                    if ring > old_ring:
                        continue
                    # Temporary Foresight override (valid_until set) leaves durable default intact;
                    # at recall time active temporary rows rank ahead of durable rows and auto-expire cleanly.
                    if ttl_val and not row["valid_until"]:
                        continue
                    if str(row["content"]).strip() == text and (row["valid_until"] or None) == ttl_val:
                        conn.execute(
                            "UPDATE nodes SET confidence = MAX(confidence, ?), importance = MIN(1.0, importance + 0.08), "
                            "reinforcements = reinforcements + 1, last_accessed = ? WHERE id = ?",
                            (float(confidence), now, int(row["id"])),
                        )
                        return {
                            "ok": True,
                            "stored": True,
                            "node_id": int(row["id"]),
                            "reinforced_existing": True,
                            "wing": eff_wing,
                            "trust_ring": ring,
                            "superseded_ids": [],
                        }
                    old_norm = str(row["content"] or "").strip().lower()
                    conn.execute(
                        "UPDATE nodes SET superseded_at = ? WHERE id = ?",
                        (now, int(row["id"])),
                    )
                    superseded_ids.append(int(row["id"]))
                    if old_norm:
                        conn.execute(
                            "INSERT INTO tombstones (content_hash, content_norm, wing, reason, source_agent, trust_ring, created_at) "
                            "VALUES (?, ?, ?, 'superseded', ?, ?, ?)",
                            (_compute_content_hash(old_norm), old_norm, eff_wing, agent, ring, now),
                        )

            cur = conn.execute(
                """
                INSERT INTO nodes (
                    network, entity, slot, content, confidence, importance,
                    reinforcements, session_id, metadata_json, valid_from, superseded_at, last_accessed,
                    wing, room, content_hash, trust_ring, source_agent, valid_until, quarantined
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    net,
                    ent,
                    slt,
                    text,
                    max(0.0, min(1.0, float(confidence))),
                    max(0.05, min(1.0, float(importance))),
                    str(session_id or "__global__"),
                    json.dumps(meta_obj),
                    now,
                    now,
                    eff_wing,
                    eff_room,
                    chash,
                    ring,
                    agent,
                    ttl_val,
                    1 if quarantined else 0,
                ),
            )
            node_id = int(cur.lastrowid or 0)
            for old_id in superseded_ids:
                conn.execute(
                    "INSERT INTO edges (src_id, dst_id, edge_type, weight, note, created_at) VALUES (?, ?, 'contradicts', 1.0, 'reconsolidated', ?)",
                    (node_id, old_id, now),
                )
        return {
            "ok": True,
            "stored": True,
            "node_id": node_id,
            "network": net,
            "wing": eff_wing,
            "room": eff_room,
            "trust_ring": ring,
            "source_agent": agent,
            "valid_until": ttl_val,
            "content_hash": chash,
            "superseded_ids": superseded_ids,
            "reconsolidated": bool(superseded_ids),
        }

    # ── HGP Semantic Triples (subject, predicate, object) ───────────────────

    def add_triple(
        self,
        subject: str,
        predicate: str,
        obj: str,
        *,
        wing: str = DEFAULT_WING,
        room: str = "",
        confidence: float = 0.9,
        valid_until: Optional[str] = None,
        source_agent: str = "jarvis",
        trust_ring: int = TRUST_RING_OWNER,
    ) -> dict[str, Any]:
        """Store or supersede an HGP semantic triple with strict Trust Ring enforcement."""
        subj = str(subject or "").strip()[:120]
        pred = str(predicate or "").strip().upper().replace(" ", "_")[:80]
        val = str(obj or "").strip()[:300]
        if not (subj and pred and val):
            return {"ok": False, "reason": "subject, predicate, and object are required"}
        ring = max(TRUST_RING_OWNER, min(TRUST_RING_EXTERNAL, int(trust_ring)))
        req_wing = str(wing or DEFAULT_WING).strip()
        eff_wing = _normalize_wing(wing, ring)
        isolated = eff_wing != req_wing
        eff_room = str(room or "").strip()[:120]
        agent = str(source_agent or "jarvis").strip()[:80]
        ttl_val = str(valid_until).strip() if valid_until else None
        chash = _compute_content_hash("triple", eff_wing, subj, pred, val)
        now = _now_iso()
        superseded_ids: list[int] = []

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, object, trust_ring, valid_until FROM triples "
                "WHERE lower(subject) = lower(?) AND upper(predicate) = ? AND wing = ? AND superseded_at IS NULL",
                (subj, pred, eff_wing),
            ).fetchall()
            for row in existing:
                old_ring = int(row["trust_ring"] or 0)
                if ring > old_ring:
                    # Trust Ring violation blocked: Ring 3/1 cannot overwrite higher-ring triple.
                    return {
                        "ok": False,
                        "blocked": True,
                        "reason": f"trust_ring={ring} cannot overwrite trust_ring={old_ring} triple",
                        "wing": eff_wing,
                    }
                if ttl_val and not row["valid_until"]:
                    # Temporary override leaves durable default intact.
                    continue
                if str(row["object"]).strip() == val and (row["valid_until"] or None) == ttl_val:
                    conn.execute(
                        "UPDATE triples SET confidence = MAX(confidence, ?), last_accessed = ? WHERE id = ?",
                        (float(confidence), now, int(row["id"])),
                    )
                    return {
                        "ok": True,
                        "triple_id": int(row["id"]),
                        "deduplicated": True,
                        "wing": eff_wing,
                        "trust_ring": ring,
                        "superseded_ids": [],
                    }
                conn.execute(
                    "UPDATE triples SET superseded_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
                superseded_ids.append(int(row["id"]))

            cur = conn.execute(
                """
                INSERT INTO triples (
                    subject, predicate, object, wing, room, confidence,
                    valid_from, valid_until, superseded_at, source_agent, trust_ring, content_hash, last_accessed
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
                """,
                (subj, pred, val, eff_wing, eff_room, max(0.0, min(1.0, float(confidence))), now, ttl_val, agent, ring, chash, now),
            )
            tid = int(cur.lastrowid or 0)
        return {
            "ok": True,
            "triple_id": tid,
            "subject": subj,
            "predicate": pred,
            "object": val,
            "wing": eff_wing,
            "room": eff_room,
            "trust_ring": ring,
            "source_agent": agent,
            "valid_until": ttl_val,
            "isolated": isolated,
            "superseded_ids": superseded_ids,
        }

    def query_triples(
        self,
        *,
        subject: Optional[str] = None,
        predicate: Optional[str] = None,
        wings: Optional[Sequence[str]] = None,
        max_trust_ring: Optional[int] = None,
        include_superseded: bool = False,
        include_expired: bool = False,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Query HGP triples; active temporary valid_until triples take priority over durable defaults."""
        clauses = ["1=1"]
        params: list[Any] = []
        if not include_superseded:
            clauses.append("superseded_at IS NULL")
        if subject:
            clauses.append("lower(subject) = lower(?)")
            params.append(subject.strip())
        if predicate:
            clauses.append("upper(predicate) = upper(?)")
            params.append(predicate.strip().replace(" ", "_"))
        if wings:
            wlist = [str(w).strip() for w in wings if str(w).strip()]
            if wlist:
                clauses.append(f"wing IN ({','.join('?' for _ in wlist)})")
                params.extend(wlist)
        if max_trust_ring is not None:
            clauses.append("trust_ring <= ?")
            params.append(int(max_trust_ring))
        sql = f"SELECT * FROM triples WHERE {' AND '.join(clauses)} ORDER BY (CASE WHEN valid_until IS NOT NULL THEN 0 ELSE 1 END), id DESC LIMIT ?"
        params.append(max(1, min(int(limit or 20), 200)))
        now_dt = datetime.now(timezone.utc)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if not include_expired and _is_expired(r["valid_until"], now_dt):
                continue
            out.append(dict(r))
        return out

    def forget_matching(
        self,
        query: str = "",
        *,
        node_id: Optional[int] = None,
        entity: str = "",
        slot: str = "",
        wing: str = DEFAULT_WING,
        trust_ring: int = TRUST_RING_OWNER,
        source_agent: str = "jarvis",
    ) -> dict[str, Any]:
        """Soft-delete (supersede + tombstone) matching nodes/triples respecting Trust Rings."""
        ring = max(TRUST_RING_OWNER, min(TRUST_RING_EXTERNAL, int(trust_ring)))
        eff_wing = _normalize_wing(wing, ring)
        now = _now_iso()
        forgotten_nodes: list[int] = []
        tombstoned: list[str] = []
        with self._connect() as conn:
            if node_id is not None:
                rows = conn.execute(
                    "SELECT id, content, wing, trust_ring FROM nodes WHERE id = ? AND superseded_at IS NULL",
                    (int(node_id),),
                ).fetchall()
            elif entity and slot:
                rows = conn.execute(
                    "SELECT id, content, wing, trust_ring FROM nodes WHERE lower(entity) = lower(?) AND lower(slot) = lower(?) AND wing = ? AND superseded_at IS NULL",
                    (entity.strip(), slot.strip(), eff_wing),
                ).fetchall()
            elif query.strip():
                rows = conn.execute(
                    "SELECT id, content, wing, trust_ring FROM nodes WHERE wing = ? AND superseded_at IS NULL AND lower(content) LIKE ?",
                    (eff_wing, f"%{query.strip().lower()}%"),
                ).fetchall()
            else:
                return {"ok": False, "reason": "node_id, (entity, slot), or query required"}

            for r in rows:
                old_ring = int(r["trust_ring"] or 0)
                if ring > old_ring:
                    continue
                norm = str(r["content"] or "").strip().lower()
                conn.execute("UPDATE nodes SET superseded_at = ? WHERE id = ?", (now, int(r["id"])))
                forgotten_nodes.append(int(r["id"]))
                if norm:
                    tombstoned.append(norm)
                    conn.execute(
                        "INSERT INTO tombstones (content_hash, content_norm, wing, reason, source_agent, trust_ring, created_at) "
                        "VALUES (?, ?, ?, 'forgotten', ?, ?, ?)",
                        (_compute_content_hash(norm), norm, str(r["wing"] or eff_wing), source_agent, ring, now),
                    )
            if query.strip() and not forgotten_nodes and ring < TRUST_RING_EXTERNAL:
                # Record tombstone even if the fact lived only in archival_chroma.
                norm = query.strip().lower()
                tombstoned.append(norm)
                conn.execute(
                    "INSERT INTO tombstones (content_hash, content_norm, wing, reason, source_agent, trust_ring, created_at) "
                    "VALUES (?, ?, ?, 'forgotten', ?, ?, ?)",
                    (_compute_content_hash(norm), norm, eff_wing, source_agent, ring, now),
                )
            # Also soft-delete matching HGP triples respecting Trust Rings.
            forgotten_triples: list[int] = []
            if entity and slot:
                t_rows = conn.execute(
                    "SELECT id, trust_ring FROM triples WHERE wing = ? AND superseded_at IS NULL "
                    "AND ((lower(subject) = lower(?) AND upper(predicate) = upper(?)) OR upper(predicate) = upper(?))",
                    (eff_wing, entity.strip(), slot.strip(), slot.strip()),
                ).fetchall()
            elif query.strip():
                qlike = f"%{query.strip().lower()}%"
                t_rows = conn.execute(
                    "SELECT id, trust_ring FROM triples WHERE wing = ? AND superseded_at IS NULL "
                    "AND (lower(subject) LIKE ? OR lower(predicate) LIKE ? OR lower(object) LIKE ?)",
                    (eff_wing, qlike, qlike, qlike),
                ).fetchall()
            else:
                t_rows = []
            for tr in t_rows:
                if ring > int(tr["trust_ring"] or 0):
                    continue
                conn.execute("UPDATE triples SET superseded_at = ? WHERE id = ?", (now, int(tr["id"])))
                forgotten_triples.append(int(tr["id"]))
        return {
            "ok": True,
            "forgotten_node_ids": forgotten_nodes,
            "forgotten_nodes": forgotten_nodes,
            "forgotten_triple_ids": forgotten_triples,
            "forgotten_triples": forgotten_triples,
            "tombstoned_count": len(tombstoned),
        }

    def active_overrides(self, *, wing: Optional[str] = DEFAULT_WING, limit: int = 8) -> list[dict[str, Any]]:
        """Return recently superseded facts/triples and active valid_until Foresight entries."""
        now_dt = datetime.now(timezone.utc)
        items: list[dict[str, Any]] = []
        w_clause = "AND wing = ?" if wing else ""
        w_params: tuple[Any, ...] = (wing,) if wing else ()
        with self._connect() as conn:
            # 1. Active temporary Foresight entries (nodes & triples with future valid_until)
            for r in conn.execute(
                f"SELECT id, entity, slot, content, valid_from, valid_until, wing, source_agent FROM nodes "
                f"WHERE superseded_at IS NULL AND valid_until IS NOT NULL AND quarantined = 0 {w_clause} ORDER BY id DESC LIMIT ?",
                (*w_params, limit),
            ).fetchall():
                if not _is_expired(r["valid_until"], now_dt):
                    items.append({
                        "kind": "foresight_active",
                        "label": f"{r['entity']}.{r['slot']}" if r["entity"] and r["slot"] else "temp",
                        "value": str(r["content"])[:180],
                        "valid_until": r["valid_until"],
                        "timestamp": r["valid_from"],
                        "wing": r["wing"],
                        "source_agent": r["source_agent"],
                    })
            # 2. Recently superseded facts (so 4B models know old values are stale!)
            for r in conn.execute(
                f"SELECT id, entity, slot, content, superseded_at, wing, source_agent FROM nodes "
                f"WHERE superseded_at IS NOT NULL AND quarantined = 0 {w_clause} ORDER BY superseded_at DESC LIMIT ?",
                (*w_params, limit),
            ).fetchall():
                items.append({
                    "kind": "superseded",
                    "label": f"{r['entity']}.{r['slot']}" if r["entity"] and r["slot"] else "node",
                    "old_value": str(r["content"])[:140],
                    "timestamp": r["superseded_at"],
                    "wing": r["wing"],
                    "source_agent": r["source_agent"],
                })
            # 3. Recently superseded HGP triples
            for r in conn.execute(
                f"SELECT id, subject, predicate, object, superseded_at, valid_until, wing, source_agent FROM triples "
                f"WHERE (superseded_at IS NOT NULL OR valid_until IS NOT NULL) {w_clause} ORDER BY id DESC LIMIT ?",
                (*w_params, limit),
            ).fetchall():
                if r["superseded_at"] is None and _is_expired(r["valid_until"], now_dt):
                    continue
                items.append({
                    "kind": "triple_superseded" if r["superseded_at"] else "triple_foresight",
                    "label": f"({r['subject']}, {r['predicate']})",
                    "value": str(r["object"])[:140],
                    "valid_until": r["valid_until"],
                    "timestamp": r["superseded_at"] or "",
                    "wing": r["wing"],
                    "source_agent": r["source_agent"],
                })
        items.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)
        return items[: max(1, int(limit))]

    def link(
        self,
        src_id: int,
        dst_id: int,
        edge_type: str = "semantic",
        *,
        weight: float = 1.0,
        note: str = "",
    ) -> bool:
        etype = str(edge_type or "semantic").strip().lower()
        if etype not in EDGE_TYPES or src_id <= 0 or dst_id <= 0 or src_id == dst_id:
            return False
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO edges (src_id, dst_id, edge_type, weight, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (int(src_id), int(dst_id), etype, float(weight), str(note or "")[:200], _now_iso()),
            )
        return True

    def reinforce(self, node_id: int, *, boost: float = 0.12) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE nodes SET importance = MIN(1.0, importance + ?), reinforcements = reinforcements + 1, "
                "last_accessed = ? WHERE id = ?",
                (max(0.01, float(boost)), _now_iso(), int(node_id)),
            )
            return cur.rowcount > 0

    def recall(
        self,
        query: str,
        *,
        networks: Optional[Sequence[str]] = None,
        top_k: Optional[int] = None,
        include_superseded: bool = False,
        include_quarantined: bool = False,
        include_expired: bool = False,
        session_id: Optional[str] = None,
        cross_session: bool = False,
        wings: Optional[Sequence[str]] = None,
        room: Optional[str] = None,
        max_trust_ring: Optional[int] = None,
        weights: Optional[dict[str, float]] = None,
    ) -> list[dict[str, Any]]:
        """Score active nodes using HarnessEvolver weights × importance × confidence + real 1-hop/2-hop typed graph traversal."""
        w_vec = 0.55
        w_bm25 = 0.25
        w_graph = 0.20
        k = int(top_k or 8)
        if weights:
            w_vec = float(weights.get("vector_w", w_vec))
            w_bm25 = float(weights.get("bm25_w", w_bm25))
            w_graph = float(weights.get("graph_w", w_graph))
            if top_k is None and weights.get("top_k"):
                k = int(weights["top_k"])
        total_w = max(0.01, w_vec + w_bm25 + w_graph)
        w_lex = (w_vec + w_bm25) / total_w
        w_edge_boost = w_graph / total_w

        q_toks = _tokens(query)
        clauses = ["1=1"]
        params: list[Any] = []
        if not include_superseded:
            clauses.append("superseded_at IS NULL")
        if not include_quarantined:
            clauses.append("quarantined = 0")
        if networks:
            valid_nets = [n.lower() for n in networks if n.lower() in NETWORKS]
            if valid_nets:
                clauses.append(f"network IN ({','.join('?' for _ in valid_nets)})")
                params.extend(valid_nets)
        if wings:
            wlist = [str(w).strip() for w in wings if str(w).strip()]
            if wlist:
                clauses.append(f"wing IN ({','.join('?' for _ in wlist)})")
                params.extend(wlist)
        if room:
            clauses.append("room = ?")
            params.append(str(room).strip())
        if max_trust_ring is not None:
            clauses.append("trust_ring <= ?")
            params.append(int(max_trust_ring))
        if not cross_session and session_id:
            clauses.append("(session_id = ? OR session_id = '__global__')")
            params.append(session_id)

        sql = f"SELECT * FROM nodes WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT 400"
        now_dt = datetime.now(timezone.utc)
        with self._connect() as conn:
            raw_rows = conn.execute(sql, params).fetchall()
            rows = [r for r in raw_rows if include_expired or not _is_expired(r["valid_until"], now_dt)]
            node_by_id: dict[int, sqlite3.Row] = {int(r["id"]): r for r in rows}

            # Load adjacency for real 1-hop / 2-hop typed BFS traversal scoring.
            adj: dict[int, list[tuple[int, str, float]]] = {}
            for er in conn.execute("SELECT src_id, dst_id, edge_type, weight FROM edges LIMIT 2000").fetchall():
                s_id = int(er["src_id"])
                d_id = int(er["dst_id"])
                etype = str(er["edge_type"] or "semantic").lower()
                ew = max(0.1, float(er["weight"] or 1.0)) * _HIGH_SIGNAL_EDGE_WEIGHTS.get(etype, 0.8)
                adj.setdefault(s_id, []).append((d_id, etype, ew))
                adj.setdefault(d_id, []).append((s_id, etype, ew))

            # First pass: compute lexical relevance for every candidate node so graph traversal
            # boosts nodes connected (1-hop or 2-hop) to query-relevant seeds!
            lex_scores: dict[int, float] = {}
            for r in rows:
                nid = int(r["id"])
                c_toks = _tokens(
                    f"{r['entity']} {r['slot']} {r['source_agent']} "
                    f"{r['room']} {r['content']}"
                )
                lex = _jaccard(q_toks, c_toks) if q_toks else 0.25
                if q_toks and str(query).strip().lower() in str(r["content"]).lower():
                    lex = max(lex, 0.55)
                lex_scores[nid] = lex

            # Seed 2-hop typed BFS from top matching nodes (up to 16 seeds).
            seed_ids = [
                nid for nid, sc in sorted(lex_scores.items(), key=lambda p: p[1], reverse=True)
                if sc > 0.0
            ][:16]
            graph_scores: dict[int, float] = {}
            for seed in seed_ids:
                seed_lex = lex_scores[seed]
                visited = {seed}
                queue: deque[tuple[int, int, float]] = deque([(seed, 0, seed_lex)])
                while queue:
                    cur_id, hop, acc = queue.popleft()
                    if hop >= 2:
                        continue
                    hop_decay = 0.72 if hop == 0 else 0.42
                    for nxt_id, _etype, ew in adj.get(cur_id, ()):
                        if nxt_id in visited or nxt_id not in node_by_id:
                            continue
                        visited.add(nxt_id)
                        contrib = acc * min(1.25, ew) * hop_decay
                        if contrib > graph_scores.get(nxt_id, 0.0):
                            graph_scores[nxt_id] = contrib
                        queue.append((nxt_id, hop + 1, contrib))

            scored: list[tuple[float, dict[str, Any]]] = []
            for r in rows:
                nid = int(r["id"])
                lex = lex_scores[nid]
                g_sig = min(1.0, graph_scores.get(nid, 0.0))
                base_meta = 0.55 * float(r["importance"] or 0.5) + 0.45 * float(r["confidence"] or 0.5)
                # Active temporary Foresight override (valid_until set & not expired) boosts ahead of durable default.
                foresight_bonus = 0.12 if r["valid_until"] else 0.0
                score = w_lex * lex + w_edge_boost * (0.65 * g_sig + 0.35 * base_meta) + foresight_bonus
                if q_toks and lex <= 0.0 and g_sig <= 0.0:
                    score *= 0.12
                d = dict(r)
                d["score"] = round(score, 4)
                d["typed_graph_score"] = round(g_sig, 4)
                try:
                    d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
                except Exception:  # noqa: BLE001
                    d["metadata"] = {}
                scored.append((score, d))

            scored.sort(key=lambda item: item[0], reverse=True)
            top = [d for _, d in scored[: max(1, k)]]
            for item in top:
                nid = int(item["id"])
                erows = conn.execute(
                    "SELECT src_id, dst_id, edge_type, weight, note FROM edges WHERE src_id = ? OR dst_id = ? LIMIT 8",
                    (nid, nid),
                ).fetchall()
                item["edges"] = [dict(e) for e in erows]

                # Real 1-hop & 2-hop typed graph traversal neighbor summary.
                hop1_ids: set[int] = set()
                hop1_types: dict[int, str] = {}
                for e in erows:
                    other = int(e["dst_id"]) if int(e["src_id"]) == nid else int(e["src_id"])
                    if other != nid:
                        hop1_ids.add(other)
                        hop1_types.setdefault(other, str(e["edge_type"] or "semantic"))
                hop2_ids: set[int] = set()
                hop2_types: dict[int, str] = {}
                if hop1_ids:
                    ph = ",".join("?" for _ in hop1_ids)
                    h1_list = list(hop1_ids)
                    h2_edges = conn.execute(
                        f"SELECT src_id, dst_id, edge_type FROM edges WHERE src_id IN ({ph}) OR dst_id IN ({ph}) LIMIT 20",
                        (*h1_list, *h1_list),
                    ).fetchall()
                    for e2 in h2_edges:
                        for cand in (int(e2["src_id"]), int(e2["dst_id"])):
                            if cand != nid and cand not in hop1_ids:
                                hop2_ids.add(cand)
                                hop2_types.setdefault(cand, str(e2["edge_type"] or "semantic"))
                neighbors: list[dict[str, Any]] = []
                all_nids = [(i, 1, hop1_types.get(i, "")) for i in list(hop1_ids)[:6]] + [
                    (i, 2, hop2_types.get(i, "")) for i in list(hop2_ids)[:6]
                ]
                if all_nids:
                    nph = ",".join("?" for _ in all_nids)
                    nmap = {
                        int(nr["id"]): dict(nr)
                        for nr in conn.execute(
                            f"SELECT id, network, entity, slot, content, wing, trust_ring, superseded_at, quarantined FROM nodes WHERE id IN ({nph})",
                            [nid_pair[0] for nid_pair in all_nids],
                        ).fetchall()
                    }
                    for n_id, hop, etype in all_nids:
                        nr = nmap.get(n_id)
                        if nr is None:
                            continue
                        if not include_superseded and nr.get("superseded_at") is not None:
                            continue
                        if not include_quarantined and int(nr.get("quarantined") or 0) != 0:
                            continue
                        if wings and nr.get("wing") not in wings:
                            continue
                        if max_trust_ring is not None and int(nr.get("trust_ring") or 0) > int(max_trust_ring):
                            continue
                        neighbors.append(
                            {
                                "id": n_id,
                                "hop": hop,
                                "edge_type": etype,
                                "network": nr["network"],
                                "wing": nr["wing"],
                                "entity": nr["entity"],
                                "slot": nr["slot"],
                                "content": str(nr["content"] or "")[:200],
                            }
                        )
                item["neighbors"] = neighbors
                item["hop_depth"] = max((n["hop"] for n in neighbors), default=0)
        return top

    def suppressed_contents(self, *, limit: int = 400) -> set[str]:
        """Return normalized text of MutableRAG-superseded AND tombstoned/forgotten entries so vector stores never resurrect stale facts."""
        lim = max(1, min(int(limit or 400), 2000))
        out: set[str] = set()
        with self._connect() as conn:
            for r in conn.execute(
                "SELECT content FROM nodes WHERE superseded_at IS NOT NULL ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall():
                val = str(r["content"] or "").strip().lower()
                if val:
                    out.add(val)
            for r in conn.execute(
                "SELECT content_norm FROM tombstones ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall():
                val = str(r["content_norm"] or "").strip().lower()
                if val:
                    out.add(val)
        return out

    def apply_decay(self, *, half_life_days: float = 30.0, prune_below: float = 0.08) -> dict[str, Any]:
        """Apply gentle exponential importance decay to unused non-world nodes."""
        now = datetime.now(timezone.utc)
        hl = max(1.0, float(half_life_days))
        decayed = 0
        pruned = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, network, importance, reinforcements, last_accessed FROM nodes WHERE superseded_at IS NULL"
            ).fetchall()
            for r in rows:
                if r["network"] == "world" and int(r["reinforcements"] or 0) > 0:
                    continue
                try:
                    last = datetime.fromisoformat(str(r["last_accessed"]).replace("Z", "+00:00"))
                    age_days = max(0.0, (now - last).total_seconds() / 86400.0)
                except ValueError:
                    age_days = 0.0
                if age_days < 0.25:
                    continue
                factor = math.pow(0.5, age_days / hl)
                # Reinforced nodes decay more slowly.
                boost_shield = min(0.85, 0.08 * int(r["reinforcements"] or 0))
                new_imp = float(r["importance"] or 0.5) * (boost_shield + (1.0 - boost_shield) * factor)
                new_imp = max(0.05, min(1.0, new_imp))
                conn.execute("UPDATE nodes SET importance = ? WHERE id = ?", (round(new_imp, 4), int(r["id"])))
                decayed += 1
                if r["network"] == "experience" and new_imp < prune_below and int(r["reinforcements"] or 0) == 0:
                    conn.execute("UPDATE nodes SET superseded_at = ? WHERE id = ?", (_now_iso(), int(r["id"])))
                    pruned += 1
        return {"ok": True, "decayed": decayed, "pruned": pruned}

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            active_by_net = {
                r["network"]: int(r["c"])
                for r in conn.execute(
                    "SELECT network, COUNT(*) AS c FROM nodes WHERE superseded_at IS NULL AND quarantined = 0 GROUP BY network"
                ).fetchall()
            }
            wings = {
                str(r["wing"]): int(r["c"])
                for r in conn.execute(
                    "SELECT wing, COUNT(*) AS c FROM nodes WHERE superseded_at IS NULL AND quarantined = 0 GROUP BY wing"
                ).fetchall()
            }
            superseded_total = int(
                conn.execute("SELECT COUNT(*) FROM nodes WHERE superseded_at IS NOT NULL").fetchone()[0]
            )
            quarantined_total = int(
                conn.execute("SELECT COUNT(*) FROM nodes WHERE quarantined != 0").fetchone()[0]
            )
            edges_total = int(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
            triples_active = int(
                conn.execute("SELECT COUNT(*) FROM triples WHERE superseded_at IS NULL").fetchone()[0]
            )
            tombstones_total = int(conn.execute("SELECT COUNT(*) FROM tombstones").fetchone()[0])
        return {
            "available": True,
            "db_path": str(self.db_path),
            "active_by_network": {n: active_by_net.get(n, 0) for n in sorted(NETWORKS)},
            "active_total": sum(active_by_net.values()),
            "wings": wings,
            "superseded_total": superseded_total,
            "quarantined_total": quarantined_total,
            "edges_total": edges_total,
            "triples_active": triples_active,
            "tombstones_total": tombstones_total,
            "gate_threshold": self.gate.threshold,
        }

    def export_graph(self, *, max_nodes: int = 80, max_edges: int = 160) -> dict[str, Any]:
        """Return active (non-superseded, non-quarantined) graph slice for offline visualization."""
        node_cap = max(1, min(int(max_nodes or 80), 250))
        edge_cap = max(0, min(int(max_edges or 160), 600))
        with self._connect() as conn:
            node_rows = conn.execute(
                """
                SELECT id, network, entity, slot, content, wing, room, trust_ring,
                       confidence, importance, reinforcements, valid_until
                FROM nodes
                WHERE superseded_at IS NULL AND quarantined = 0
                ORDER BY importance DESC, reinforcements DESC, id DESC
                LIMIT ?
                """,
                (node_cap,),
            ).fetchall()
            nodes = [
                {
                    "id": int(r["id"]),
                    "network": str(r["network"]),
                    "entity": str(r["entity"] or ""),
                    "slot": str(r["slot"] or ""),
                    "label": (
                        f"{r['entity']}.{r['slot']}"
                        if (r["entity"] and r["slot"])
                        else str(r["content"] or "")[:36]
                    ),
                    "content": str(r["content"] or "")[:280],
                    "wing": str(r["wing"] or DEFAULT_WING),
                    "room": str(r["room"] or ""),
                    "trust_ring": int(r["trust_ring"] or 0),
                    "confidence": round(float(r["confidence"] or 0.0), 3),
                    "importance": round(float(r["importance"] or 0.0), 3),
                    "reinforcements": int(r["reinforcements"] or 0),
                    "valid_until": r["valid_until"],
                }
                for r in node_rows
            ]
            node_ids = [n["id"] for n in nodes]
            edges: list[dict[str, Any]] = []
            if node_ids and edge_cap > 0:
                placeholders = ",".join("?" for _ in node_ids)
                edge_rows = conn.execute(
                    f"""
                    SELECT id, src_id, dst_id, edge_type, weight
                    FROM edges
                    WHERE src_id IN ({placeholders}) AND dst_id IN ({placeholders})
                    ORDER BY weight DESC, id DESC
                    LIMIT ?
                    """,
                    (*node_ids, *node_ids, edge_cap),
                ).fetchall()
                edges = [
                    {
                        "id": int(r["id"]),
                        "src_id": int(r["src_id"]),
                        "dst_id": int(r["dst_id"]),
                        "edge_type": str(r["edge_type"] or "relates_to"),
                        "weight": round(float(r["weight"] or 1.0), 3),
                    }
                    for r in edge_rows
                ]
            triple_rows = conn.execute(
                """
                SELECT subject, predicate, object, wing, trust_ring, confidence
                FROM triples
                WHERE superseded_at IS NULL
                ORDER BY confidence DESC, id DESC
                LIMIT 30
                """
            ).fetchall()
            triples = [dict(r) for r in triple_rows]
        return {
            "ok": True,
            "nodes": nodes,
            "edges": edges,
            "triples": triples,
            "stats": self.stats(),
        }
