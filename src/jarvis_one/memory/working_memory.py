"""
Working Memory — JARVIS IRONMAN+ Memory Tier
In-session scratchpad with TTL-based expiry for active task context.

Architecture:
  - In-memory dict for speed (no disk I/O during active reasoning)
  - Automatic TTL expiry (default 30 min per item)
  - Task context accumulator: as JARVIS works multi-step tasks, relevant info accumulates
  - Attention scoring: prioritizes most relevant items for current context
  - Persisted to SQLite on session end for crash recovery

This sits BETWEEN recall (recent turns) and core (permanent facts):
  Core → permanent identity/facts
  Working → active session scratchpad (this file)
  Recall → recent conversation turns
  Archival → long-term vector store
"""

import os
import time
import json
import sqlite3
import threading
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field, asdict


@dataclass
class WorkingMemoryItem:
    """A single item in working memory."""
    key: str
    content: str
    category: str = "general"          # task_context, fact, hypothesis, observation
    importance: float = 0.5            # 0.0-1.0 scale
    created_at: float = field(default_factory=time.time)
    last_accessed: float = field(default_factory=time.time)
    access_count: int = 0
    ttl_seconds: float = 1800.0        # Default 30 min TTL
    task_id: Optional[str] = None      # Links item to a specific task

    @property
    def is_expired(self) -> bool:
        return (time.time() - self.last_accessed) > self.ttl_seconds

    @property
    def attention_score(self) -> float:
        """
        Attention score combines importance, recency, and access frequency.
        Higher = more relevant for current context window.
        """
        recency = max(0, 1.0 - (time.time() - self.last_accessed) / self.ttl_seconds)
        frequency = min(1.0, self.access_count / 10.0)
        return (self.importance * 0.5) + (recency * 0.3) + (frequency * 0.2)


class WorkingMemory:
    """
    In-session working memory with TTL-based expiry.
    Fast in-memory storage for active reasoning context.
    """

    def __init__(self, persist_dir: str = "jarvis_memory", default_ttl: float = 1800.0):
        self.persist_dir = persist_dir
        self.default_ttl = default_ttl
        self._items: Dict[str, WorkingMemoryItem] = {}
        self._lock = threading.Lock()
        self._active_task_id: Optional[str] = None

        # SQLite for crash recovery persistence
        self._db_path = os.path.join(persist_dir, "working_memory.db")
        os.makedirs(persist_dir, exist_ok=True)
        self._init_db()
        self._restore_from_db()

    def _init_db(self):
        """Initialize SQLite for persistence."""
        conn = sqlite3.connect(self._db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute('''
            CREATE TABLE IF NOT EXISTS working_items (
                key TEXT PRIMARY KEY,
                content TEXT,
                category TEXT,
                importance REAL,
                created_at REAL,
                last_accessed REAL,
                access_count INTEGER,
                ttl_seconds REAL,
                task_id TEXT
            )
        ''')
        conn.commit()
        conn.close()

    def _restore_from_db(self):
        """Restore non-expired items from last session."""
        try:
            conn = sqlite3.connect(self._db_path)
            cursor = conn.execute("SELECT * FROM working_items")
            for row in cursor.fetchall():
                item = WorkingMemoryItem(
                    key=row[0], content=row[1], category=row[2],
                    importance=row[3], created_at=row[4], last_accessed=row[5],
                    access_count=row[6], ttl_seconds=row[7], task_id=row[8]
                )
                if not item.is_expired:
                    self._items[item.key] = item
            conn.close()
        except Exception:
            pass  # Fresh start if DB is corrupted

    # ─────────────────────────────────────────────
    # CORE OPERATIONS
    # ─────────────────────────────────────────────

    def store(self, key: str, content: str, category: str = "general",
              importance: float = 0.5, ttl_seconds: float = None,
              task_id: str = None) -> bool:
        """
        Store an item in working memory.
        
        Args:
            key: Unique identifier for this memory item
            content: The actual content to remember
            category: One of: task_context, fact, hypothesis, observation, general
            importance: 0.0-1.0 how important this is
            ttl_seconds: Custom TTL (default 30 min)
            task_id: Link to specific task for context accumulation
        """
        with self._lock:
            ttl = ttl_seconds or self.default_ttl
            task = task_id or self._active_task_id

            if key in self._items:
                # Update existing item
                item = self._items[key]
                item.content = content
                item.importance = max(item.importance, importance)
                item.last_accessed = time.time()
                item.access_count += 1
                if task:
                    item.task_id = task
            else:
                # Create new item
                self._items[key] = WorkingMemoryItem(
                    key=key, content=content, category=category,
                    importance=importance, ttl_seconds=ttl, task_id=task
                )

            self._evict_expired()
            return True

    def recall(self, key: str) -> Optional[str]:
        """Recall a specific item by key. Updates access metadata."""
        with self._lock:
            item = self._items.get(key)
            if item and not item.is_expired:
                item.last_accessed = time.time()
                item.access_count += 1
                return item.content
            elif item:
                # Expired — remove it
                del self._items[key]
            return None

    def search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """
        Search working memory by keyword matching.
        Returns items sorted by attention score (most relevant first).
        """
        with self._lock:
            self._evict_expired()
            query_lower = query.lower()

            matches = []
            for item in self._items.values():
                # Simple keyword relevance: check if query terms appear in content or key
                score = 0.0
                for term in query_lower.split():
                    if term in item.content.lower():
                        score += 0.3
                    if term in item.key.lower():
                        score += 0.5
                    if term in item.category.lower():
                        score += 0.2

                if score > 0:
                    item.last_accessed = time.time()
                    item.access_count += 1
                    matches.append({
                        "key": item.key,
                        "content": item.content,
                        "category": item.category,
                        "relevance": score,
                        "attention_score": item.attention_score,
                        "task_id": item.task_id
                    })

            # Sort by combined relevance + attention score
            matches.sort(key=lambda x: x["relevance"] + x["attention_score"], reverse=True)
            return matches[:limit]

    def forget(self, key: str) -> bool:
        """Explicitly remove an item from working memory."""
        with self._lock:
            if key in self._items:
                del self._items[key]
                return True
            return False

    # ─────────────────────────────────────────────
    # TASK CONTEXT ACCUMULATION
    # ─────────────────────────────────────────────

    def set_active_task(self, task_id: str):
        """Set the currently active task. All new items auto-link to this task."""
        self._active_task_id = task_id

    def clear_active_task(self):
        """Clear the active task."""
        self._active_task_id = None

    def get_task_context(self, task_id: str = None) -> List[Dict[str, Any]]:
        """
        Get all working memory items for a specific task, sorted by attention score.
        If no task_id is provided, uses the active task.
        """
        tid = task_id or self._active_task_id
        if not tid:
            return []

        with self._lock:
            self._evict_expired()
            items = [
                {
                    "key": item.key,
                    "content": item.content,
                    "category": item.category,
                    "attention_score": item.attention_score
                }
                for item in self._items.values()
                if item.task_id == tid and not item.is_expired
            ]
            items.sort(key=lambda x: x["attention_score"], reverse=True)
            return items

    def get_task_context_string(self, task_id: str = None, max_items: int = 10) -> str:
        """Get task context formatted as a string for LLM consumption."""
        items = self.get_task_context(task_id)[:max_items]
        if not items:
            return ""

        lines = ["=== ACTIVE TASK CONTEXT ==="]
        for item in items:
            lines.append(f"[{item['category']}] {item['key']}: {item['content']}")
        return "\n".join(lines)

    # ─────────────────────────────────────────────
    # ATTENTION-BASED RETRIEVAL
    # ─────────────────────────────────────────────

    def get_top_attention(self, limit: int = 5) -> List[Dict[str, Any]]:
        """Get items with highest attention scores (most relevant right now)."""
        with self._lock:
            self._evict_expired()
            items = sorted(
                self._items.values(),
                key=lambda x: x.attention_score,
                reverse=True
            )
            return [
                {
                    "key": item.key,
                    "content": item.content,
                    "category": item.category,
                    "attention_score": item.attention_score,
                    "task_id": item.task_id
                }
                for item in items[:limit]
            ]

    def get_context_string(self, max_items: int = 5) -> str:
        """Get top-attention working memory formatted for LLM context window."""
        items = self.get_top_attention(max_items)
        if not items:
            return ""

        lines = ["=== WORKING MEMORY ==="]
        for item in items:
            lines.append(f"• [{item['category']}] {item['key']}: {item['content']}")
        return "\n".join(lines)

    # ─────────────────────────────────────────────
    # MAINTENANCE
    # ─────────────────────────────────────────────

    def _evict_expired(self):
        """Remove expired items from memory."""
        expired_keys = [k for k, v in self._items.items() if v.is_expired]
        for key in expired_keys:
            del self._items[key]

    def persist(self):
        """Save all current items to SQLite for crash recovery."""
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute("DELETE FROM working_items")
            for item in self._items.values():
                if not item.is_expired:
                    conn.execute(
                        "INSERT INTO working_items VALUES (?,?,?,?,?,?,?,?,?)",
                        (item.key, item.content, item.category, item.importance,
                         item.created_at, item.last_accessed, item.access_count,
                         item.ttl_seconds, item.task_id)
                    )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def clear(self):
        """Clear all working memory."""
        with self._lock:
            self._items.clear()

    def get_stats(self) -> Dict[str, Any]:
        """Get working memory statistics."""
        with self._lock:
            self._evict_expired()
            categories = {}
            for item in self._items.values():
                categories[item.category] = categories.get(item.category, 0) + 1

            return {
                "total_items": len(self._items),
                "categories": categories,
                "active_task": self._active_task_id,
                "avg_attention_score": (
                    sum(i.attention_score for i in self._items.values()) / len(self._items)
                    if self._items else 0.0
                )
            }

    def __del__(self):
        """Persist on garbage collection."""
        try:
            self.persist()
        except Exception:
            pass
