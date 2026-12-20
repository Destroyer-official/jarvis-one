"""
Semantic Memory Store
Stores structured facts about the user and the world.
Uses local SQLite for 100% offline, low-end optimized storage.
"""
import os
import sqlite3
import json
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional

class SemanticStore:
    def __init__(self, db_path: str = "jarvis_memory/semantic_memory.db"):
        self.db_path = db_path
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_db()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _init_db(self):
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10.0)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.cursor = self.conn.cursor()
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT,
                key TEXT,
                value TEXT,
                confidence REAL DEFAULT 1.0,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                valid_from TEXT,
                superseded_at TEXT,
                UNIQUE(category, key)
            )
        ''')
        cols = {r[1] for r in self.cursor.execute("PRAGMA table_info(facts)").fetchall()}
        if "valid_from" not in cols:
            self.cursor.execute("ALTER TABLE facts ADD COLUMN valid_from TEXT")
        if "superseded_at" not in cols:
            self.cursor.execute("ALTER TABLE facts ADD COLUMN superseded_at TEXT")
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS fact_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT,
                key TEXT,
                value TEXT,
                confidence REAL DEFAULT 1.0,
                valid_from TEXT,
                superseded_at TEXT
            )
        ''')
        self.conn.commit()

    def add_fact(self, category: str, key: str, value: str, confidence: float = 1.0):
        """Add or update a fact, archiving any superseded prior value with timestamps."""
        now_iso = self._now_iso()
        new_val = str(value)
        try:
            existing = self.cursor.execute(
                "SELECT value, confidence, COALESCE(valid_from, timestamp) FROM facts WHERE category = ? AND key = ?",
                (category, key),
            ).fetchone()
            if existing is not None and str(existing[0]) != new_val:
                self.cursor.execute(
                    """
                    INSERT INTO fact_history (category, key, value, confidence, valid_from, superseded_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (category, key, str(existing[0]), float(existing[1] or 1.0), str(existing[2] or now_iso), now_iso),
                )
            self.cursor.execute('''
                INSERT INTO facts (category, key, value, confidence, valid_from, superseded_at)
                VALUES (?, ?, ?, ?, ?, NULL)
                ON CONFLICT(category, key) DO UPDATE SET
                    value=excluded.value,
                    confidence=excluded.confidence,
                    timestamp=CURRENT_TIMESTAMP,
                    valid_from=excluded.valid_from,
                    superseded_at=NULL
            ''', (category, key, new_val, confidence, now_iso))
            self.conn.commit()
            return True
        except Exception as e:
            print(f"Error adding fact: {e}")
            return False

    def get_facts(self, category: str = None) -> List[Dict[str, Any]]:
        """Retrieve active facts, optionally filtered by category."""
        try:
            if category:
                self.cursor.execute(
                    "SELECT category, key, value, confidence, valid_from, superseded_at FROM facts WHERE category = ?",
                    (category,),
                )
            else:
                self.cursor.execute(
                    "SELECT category, key, value, confidence, valid_from, superseded_at FROM facts"
                )
            
            rows = self.cursor.fetchall()
            return [
                {
                    "category": r[0],
                    "key": r[1],
                    "value": r[2],
                    "confidence": r[3],
                    "valid_from": r[4],
                    "superseded_at": r[5],
                }
                for r in rows
            ]
        except Exception as e:
            print(f"Error getting facts: {e}")
            return []

    def get_fact_history(self, category: Optional[str] = None, key: Optional[str] = None) -> List[Dict[str, Any]]:
        """Retrieve superseded historical values for temporal audit/recall."""
        try:
            sql = "SELECT category, key, value, confidence, valid_from, superseded_at FROM fact_history WHERE 1=1"
            params: list[Any] = []
            if category is not None:
                sql += " AND category = ?"
                params.append(category)
            if key is not None:
                sql += " AND key = ?"
                params.append(key)
            sql += " ORDER BY id DESC"
            rows = self.cursor.execute(sql, params).fetchall()
            return [
                {
                    "category": r[0],
                    "key": r[1],
                    "value": r[2],
                    "confidence": r[3],
                    "valid_from": r[4],
                    "superseded_at": r[5],
                }
                for r in rows
            ]
        except Exception:
            return []

    def delete_fact(self, category: str, key: str):
        """Delete a fact and any superseded history."""
        try:
            self.cursor.execute("DELETE FROM facts WHERE category = ? AND key = ?", (category, key))
            self.cursor.execute("DELETE FROM fact_history WHERE category = ? AND key = ?", (category, key))
            self.conn.commit()
            return True
        except Exception as e:
            print(f"Error deleting fact: {e}")
            return False
