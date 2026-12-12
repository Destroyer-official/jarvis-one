"""
Semantic Memory Store
Stores structured facts about the user and the world.
Uses local SQLite for 100% offline, low-end optimized storage.
"""
import os
import sqlite3
import json
from typing import Dict, List, Any

class SemanticStore:
    def __init__(self, db_path: str = "jarvis_memory/semantic_memory.db"):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _init_db(self):
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.cursor = self.conn.cursor()
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT,
                key TEXT,
                value TEXT,
                confidence REAL DEFAULT 1.0,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(category, key)
            )
        ''')
        self.conn.commit()

    def add_fact(self, category: str, key: str, value: str, confidence: float = 1.0):
        """Add or update a fact."""
        try:
            self.cursor.execute('''
                INSERT INTO facts (category, key, value, confidence)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(category, key) DO UPDATE SET
                    value=excluded.value,
                    confidence=excluded.confidence,
                    timestamp=CURRENT_TIMESTAMP
            ''', (category, key, str(value), confidence))
            self.conn.commit()
            return True
        except Exception as e:
            print(f"Error adding fact: {e}")
            return False

    def get_facts(self, category: str = None) -> List[Dict[str, Any]]:
        """Retrieve facts, optionally filtered by category."""
        try:
            if category:
                self.cursor.execute("SELECT category, key, value, confidence FROM facts WHERE category = ?", (category,))
            else:
                self.cursor.execute("SELECT category, key, value, confidence FROM facts")
            
            rows = self.cursor.fetchall()
            return [{"category": r[0], "key": r[1], "value": r[2], "confidence": r[3]} for r in rows]
        except Exception as e:
            print(f"Error getting facts: {e}")
            return []

    def delete_fact(self, category: str, key: str):
        """Delete a fact."""
        try:
            self.cursor.execute("DELETE FROM facts WHERE category = ? AND key = ?", (category, key))
            self.conn.commit()
            return True
        except Exception as e:
            print(f"Error deleting fact: {e}")
            return False
