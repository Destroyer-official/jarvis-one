"""
Reflexion Memory Engine (IRONMAN+ Phase 3)
Tracks failed tasks, execution errors, and critiques to learn from mistakes.
Prevents the agent from looping on the same error.
"""
import os
import sqlite3
import json
from typing import Dict, List, Any

class ReflexionMemory:
    def __init__(self, db_path: str = "jarvis_memory/reflexion_memory.db"):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _init_db(self):
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.cursor = self.conn.cursor()
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS reflexions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_description TEXT,
                failed_strategy TEXT,
                error_message TEXT,
                corrective_action TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        self.conn.commit()

    def log_failure(self, task: str, failed_strategy: str, error: str, corrective_action: str):
        """Log a failed approach so we don't try it again."""
        try:
            self.cursor.execute('''
                INSERT INTO reflexions (task_description, failed_strategy, error_message, corrective_action)
                VALUES (?, ?, ?, ?)
            ''', (task, failed_strategy, error, corrective_action))
            self.conn.commit()
            return True
        except Exception as e:
            print(f"Error logging reflexion: {e}")
            return False

    def get_past_failures(self, keyword: str = "") -> List[Dict[str, str]]:
        """Retrieve past failures to inject into the prompt and avoid repeating them."""
        try:
            query = "SELECT task_description, failed_strategy, error_message, corrective_action FROM reflexions"
            params = ()
            if keyword:
                query += " WHERE task_description LIKE ? OR failed_strategy LIKE ?"
                params = (f"%{keyword}%", f"%{keyword}%")
                
            query += " ORDER BY timestamp DESC LIMIT 5"
                
            self.cursor.execute(query, params)
            rows = self.cursor.fetchall()
            
            return [
                {
                    "task": r[0],
                    "failed_strategy": r[1],
                    "error": r[2],
                    "lesson": r[3]
                } for r in rows
            ]
        except Exception as e:
            print(f"Error getting reflexions: {e}")
            return []
