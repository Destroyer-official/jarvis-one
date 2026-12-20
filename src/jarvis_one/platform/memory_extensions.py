"""Time-scoped foresight memory (L4-05) & permission-filtered 2-hop graph traversal (L4-04).

Extends the shared memory layer without breaking existing ``MemoryAPI`` contracts:
- ``TimeScopedFactStore`` (EverMemOS MemCell / Foresight pattern): stores temporary
  overrides and durable defaults with ``effective_from``, ``valid_until``, ``timezone``,
  ``priority``, ``principal_id``, and explicit ``revoked`` tombstones. Expired temporary
  facts stop overriding defaults automatically at query time.
- ``traverse_typed_graph``: bounded 1-hop / 2-hop BFS traversal with edge-type filtering,
  direction control, confidence threshold, exponential time decay, cycle deduplication,
  fan-out cap, and strict per-hop permission checks (a denied intermediate node reveals
  neither its name nor its neighbors!).
"""

from __future__ import annotations

import math
import sqlite3
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class TimeScopedFact:
    fact_id: str
    principal_id: str
    key: str
    value: str
    effective_from: float
    valid_until: Optional[float]
    timezone_name: str
    priority: int
    source: str
    revoked: bool
    created_at: float

    def is_active(self, at_ts: float) -> bool:
        if self.revoked:
            return False
        if at_ts < self.effective_from:
            return False
        if self.valid_until is not None and at_ts >= self.valid_until:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_id": self.fact_id,
            "principal_id": self.principal_id,
            "key": self.key,
            "value": self.value,
            "effective_from": self.effective_from,
            "valid_until": self.valid_until,
            "timezone": self.timezone_name,
            "priority": self.priority,
            "source": self.source,
            "revoked": self.revoked,
        }


def parse_local_boundary(iso_str: str, tz_name: str = "UTC") -> float:
    """Convert an ISO timestamp (naive or aware) using the supplied timezone into UTC epoch."""
    raw = str(iso_str or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz_name or "UTC"))
    return dt.astimezone(timezone.utc).timestamp()


class TimeScopedFactStore:
    """SQLite WAL store for durable defaults plus time-bounded temporary overrides."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = ":memory:" if self._is_memory else str(Path(db_path))
        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS time_scoped_facts (
                    fact_id TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    effective_from REAL NOT NULL,
                    valid_until REAL,
                    timezone_name TEXT NOT NULL DEFAULT 'UTC',
                    priority INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT '',
                    revoked INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tsf_lookup ON time_scoped_facts(principal_id, key, revoked)"
            )
            self._conn.commit()

    @staticmethod
    def _row_to_fact(row: sqlite3.Row) -> TimeScopedFact:
        return TimeScopedFact(
            fact_id=row["fact_id"],
            principal_id=row["principal_id"],
            key=row["key"],
            value=row["value"],
            effective_from=float(row["effective_from"]),
            valid_until=float(row["valid_until"]) if row["valid_until"] is not None else None,
            timezone_name=row["timezone_name"],
            priority=int(row["priority"]),
            source=row["source"],
            revoked=bool(row["revoked"]),
            created_at=float(row["created_at"]),
        )

    def put(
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
    ) -> TimeScopedFact:
        ts = time.time() if now is None else float(now)
        eff = ts if effective_from is None else float(effective_from)
        fid = f"tsf-{uuid.uuid4().hex[:14]}"
        norm_key = str(key or "").strip().casefold()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO time_scoped_facts (
                    fact_id, principal_id, key, value, effective_from, valid_until,
                    timezone_name, priority, source, revoked, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (fid, str(principal_id), norm_key, str(value), eff, valid_until, timezone_name, int(priority), str(source), ts),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM time_scoped_facts WHERE fact_id = ?", (fid,)).fetchone()
            return self._row_to_fact(row)

    def revoke(self, fact_id: str, *, principal_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE time_scoped_facts SET revoked = 1 WHERE fact_id = ? AND principal_id = ?",
                (fact_id, str(principal_id)),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def effective_fact(
        self,
        *,
        principal_id: str,
        key: str,
        at: Optional[float] = None,
    ) -> Optional[TimeScopedFact]:
        """Return the highest-priority active fact for ``(principal_id, key)`` at time ``at``."""
        ts = time.time() if at is None else float(at)
        norm_key = str(key or "").strip().casefold()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM time_scoped_facts
                WHERE principal_id = ? AND key = ? AND revoked = 0
                ORDER BY priority DESC, effective_from DESC, created_at DESC
                """,
                (str(principal_id), norm_key),
            ).fetchall()
        for row in rows:
            fact = self._row_to_fact(row)
            if fact.is_active(ts):
                return fact
        return None


# ── L4-04: Bounded, permission-filtered 1-hop / 2-hop typed graph traversal ──


@dataclass(frozen=True)
class GraphEdge:
    edge_id: str
    src: str
    dst: str
    edge_type: str
    confidence: float = 1.0
    updated_at: float = 0.0
    principal_id: str = "owner"


@dataclass(frozen=True)
class TraversalHit:
    node_id: str
    hop: int
    score: float
    edge_ids: tuple[str, ...]
    edge_types: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "hop": self.hop,
            "score": round(self.score, 4),
            "edge_ids": list(self.edge_ids),
            "edge_types": list(self.edge_types),
        }


def traverse_typed_graph(
    start_nodes: Sequence[str],
    edges: Sequence[GraphEdge],
    *,
    is_node_permitted: Callable[[str], bool],
    edge_types: Optional[Iterable[str]] = None,
    direction: str = "out",  # out | in | both
    max_hops: int = 2,
    max_fanout: int = 20,
    min_confidence: float = 0.0,
    half_life_days: float = 30.0,
    now: Optional[float] = None,
) -> list[TraversalHit]:
    """Bounded typed BFS traversal enforcing permission filters at *every* hop.

    A denied intermediate node is never entered, so neither its ID nor any of
    its neighbors are leaked into the returned hits.
    """
    ts = time.time() if now is None else float(now)
    allowed_types = {t.casefold() for t in edge_types} if edge_types is not None else None
    max_h = max(1, min(int(max_hops), 2))
    fanout = max(1, int(max_fanout))
    lam = math.log(2.0) / max(1.0, float(half_life_days) * 86400.0)

    adj: dict[str, list[tuple[str, GraphEdge]]] = {}
    for edge in edges:
        if edge.confidence < min_confidence:
            continue
        if allowed_types is not None and edge.edge_type.casefold() not in allowed_types:
            continue
        if direction in {"out", "both"}:
            adj.setdefault(edge.src, []).append((edge.dst, edge))
        if direction in {"in", "both"}:
            adj.setdefault(edge.dst, []).append((edge.src, edge))

    visited: set[str] = set()
    best: dict[str, TraversalHit] = {}
    queue: deque[tuple[str, int, float, tuple[str, ...], tuple[str, ...]]] = deque()

    for root in start_nodes:
        if not is_node_permitted(root):
            continue
        visited.add(root)
        queue.append((root, 0, 1.0, (), ()))

    while queue:
        node, hop, acc_score, eids, etypes = queue.popleft()
        if hop >= max_h:
            continue
        neighbors = sorted(adj.get(node, ()), key=lambda pair: -pair[1].confidence)[:fanout]
        for nxt, edge in neighbors:
            if not is_node_permitted(nxt):
                # Strict non-disclosure: skip denied node without recording or traversing through it.
                continue
            age = max(0.0, ts - float(edge.updated_at)) if edge.updated_at > 0 else 0.0
            decay = math.exp(-lam * age)
            hop_score = acc_score * max(0.0, min(1.0, edge.confidence)) * decay * (0.85 ** hop)
            new_eids = eids + (edge.edge_id,)
            new_etypes = etypes + (edge.edge_type,)
            if nxt not in visited:
                visited.add(nxt)
                hit = TraversalHit(
                    node_id=nxt,
                    hop=hop + 1,
                    score=hop_score,
                    edge_ids=new_eids,
                    edge_types=new_etypes,
                )
                best[nxt] = hit
                queue.append((nxt, hop + 1, hop_score, new_eids, new_etypes))
            elif nxt in best and hop_score > best[nxt].score:
                best[nxt] = TraversalHit(
                    node_id=nxt,
                    hop=best[nxt].hop,
                    score=hop_score,
                    edge_ids=new_eids,
                    edge_types=new_etypes,
                )

    return sorted(best.values(), key=lambda h: (-h.score, h.hop, h.node_id))
