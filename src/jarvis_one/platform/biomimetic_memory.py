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

import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from .paths import DATA_DIR

NETWORKS = frozenset({"world", "experience", "observation", "opinion"})
EDGE_TYPES = frozenset({"entity", "temporal", "semantic", "causal", "fixes", "causes", "depends_on", "contradicts", "supports"})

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
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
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
                    last_accessed TEXT NOT NULL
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
                """
            )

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
    ) -> dict[str, Any]:
        """Retain a memory node with SurprisalGate filtering and MutableRAG reconsolidation."""
        net = str(network or "experience").strip().lower()
        if net not in NETWORKS:
            return {"ok": False, "stored": False, "reason": f"invalid network {net!r}"}
        text = str(content or "").strip()[:1200]
        if not text:
            return {"ok": False, "stored": False, "reason": "empty content"}

        ent = str(entity or "").strip().lower()[:80]
        slt = str(slot or "").strip().lower()[:80]
        has_structured_slot = bool(ent and slt)

        if not bypass_gate and not has_structured_slot and net == "experience":
            verdict = self.gate.evaluate(text)
            if not verdict["novel"]:
                return {"ok": True, "stored": False, "gated": True, **verdict}

        now = _now_iso()
        superseded_ids: list[int] = []
        with self._connect() as conn:
            # MutableRAG reconsolidation on matching active (network, entity, slot).
            if has_structured_slot and net in {"world", "opinion", "observation"}:
                existing = conn.execute(
                    "SELECT id, content FROM nodes WHERE network = ? AND entity = ? AND slot = ? AND superseded_at IS NULL",
                    (net, ent, slt),
                ).fetchall()
                for row in existing:
                    if str(row["content"]).strip() == text:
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
                            "superseded_ids": [],
                        }
                    conn.execute(
                        "UPDATE nodes SET superseded_at = ? WHERE id = ?",
                        (now, int(row["id"])),
                    )
                    superseded_ids.append(int(row["id"]))

            cur = conn.execute(
                """
                INSERT INTO nodes (
                    network, entity, slot, content, confidence, importance,
                    reinforcements, session_id, metadata_json, valid_from, superseded_at, last_accessed
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, NULL, ?)
                """,
                (
                    net,
                    ent,
                    slt,
                    text,
                    max(0.0, min(1.0, float(confidence))),
                    max(0.05, min(1.0, float(importance))),
                    str(session_id or "__global__"),
                    json.dumps(metadata or {}),
                    now,
                    now,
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
            "superseded_ids": superseded_ids,
            "reconsolidated": bool(superseded_ids),
        }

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
        session_id: Optional[str] = None,
        cross_session: bool = False,
        weights: Optional[dict[str, float]] = None,
    ) -> list[dict[str, Any]]:
        """Score active nodes using promoted HarnessEvolver weights × importance × confidence + 1-hop edges."""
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
        if networks:
            valid_nets = [n.lower() for n in networks if n.lower() in NETWORKS]
            if valid_nets:
                clauses.append(f"network IN ({','.join('?' for _ in valid_nets)})")
                params.extend(valid_nets)
        if not cross_session and session_id:
            clauses.append("(session_id = ? OR session_id = '__global__')")
            params.append(session_id)

        sql = f"SELECT * FROM nodes WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT 300"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            edge_counts = {
                int(r["nid"]): int(r["c"])
                for r in conn.execute(
                    "SELECT src_id AS nid, COUNT(*) AS c FROM edges GROUP BY src_id"
                ).fetchall()
            }
            scored: list[tuple[float, dict[str, Any]]] = []
            for r in rows:
                c_toks = _tokens(f"{r['entity']} {r['slot']} {r['content']}")
                lex = _jaccard(q_toks, c_toks) if q_toks else 0.25
                if q_toks and str(query).strip().lower() in str(r["content"]).lower():
                    lex = max(lex, 0.55)
                graph_sig = min(1.0, edge_counts.get(int(r["id"]), 0) / 4.0)
                base_meta = 0.55 * float(r["importance"] or 0.5) + 0.45 * float(r["confidence"] or 0.5)
                score = (w_lex * lex + w_edge_boost * (0.5 * graph_sig + 0.5 * base_meta))
                if q_toks and lex <= 0.0:
                    score *= 0.15
                d = dict(r)
                d["score"] = round(score, 4)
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

                # Real 1-hop & 2-hop typed graph traversal (causes/fixes/depends_on/contradicts/semantic/temporal)
                hop1_ids: set[int] = set()
                for e in erows:
                    other = int(e["dst_id"]) if int(e["src_id"]) == nid else int(e["src_id"])
                    if other != nid:
                        hop1_ids.add(other)
                hop2_ids: set[int] = set()
                if hop1_ids:
                    ph = ",".join("?" for _ in hop1_ids)
                    h1_list = list(hop1_ids)
                    h2_edges = conn.execute(
                        f"SELECT src_id, dst_id, edge_type FROM edges WHERE src_id IN ({ph}) OR dst_id IN ({ph}) LIMIT 16",
                        (*h1_list, *h1_list),
                    ).fetchall()
                    for e2 in h2_edges:
                        for cand in (int(e2["src_id"]), int(e2["dst_id"])):
                            if cand != nid and cand not in hop1_ids:
                                hop2_ids.add(cand)
                neighbors: list[dict[str, Any]] = []
                all_nids = [(i, 1) for i in list(hop1_ids)[:6]] + [(i, 2) for i in list(hop2_ids)[:6]]
                if all_nids:
                    nph = ",".join("?" for _ in all_nids)
                    nmap = {
                        int(nr["id"]): dict(nr)
                        for nr in conn.execute(
                            f"SELECT id, network, entity, slot, content, superseded_at FROM nodes WHERE id IN ({nph})",
                            [nid_pair[0] for nid_pair in all_nids],
                        ).fetchall()
                    }
                    for n_id, hop in all_nids:
                        nr = nmap.get(n_id)
                        if nr is None:
                            continue
                        if not include_superseded and nr.get("superseded_at") is not None:
                            continue
                        neighbors.append(
                            {
                                "id": n_id,
                                "hop": hop,
                                "network": nr["network"],
                                "entity": nr["entity"],
                                "slot": nr["slot"],
                                "content": str(nr["content"] or "")[:200],
                            }
                        )
                item["neighbors"] = neighbors
                item["hop_depth"] = max((n["hop"] for n in neighbors), default=0)
        return top

    def suppressed_contents(self, *, limit: int = 200) -> set[str]:
        """Return normalized text of MutableRAG-superseded nodes so vector stores drop contradictions."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT content FROM nodes WHERE superseded_at IS NOT NULL ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit or 200), 1000)),),
            ).fetchall()
        return {str(r["content"] or "").strip().lower() for r in rows if str(r["content"] or "").strip()}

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
                    "SELECT network, COUNT(*) AS c FROM nodes WHERE superseded_at IS NULL GROUP BY network"
                ).fetchall()
            }
            superseded_total = int(
                conn.execute("SELECT COUNT(*) FROM nodes WHERE superseded_at IS NOT NULL").fetchone()[0]
            )
            edges_total = int(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
        return {
            "available": True,
            "db_path": str(self.db_path),
            "active_by_network": {n: active_by_net.get(n, 0) for n in sorted(NETWORKS)},
            "active_total": sum(active_by_net.values()),
            "superseded_total": superseded_total,
            "edges_total": edges_total,
            "gate_threshold": self.gate.threshold,
        }
