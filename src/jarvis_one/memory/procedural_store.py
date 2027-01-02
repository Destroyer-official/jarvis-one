"""
Procedural Memory Store (v2.0 — IRONMAN+ Upgrade)
Stores successful code patterns, tool combinations, and skills (Voyager-style).
Uses local SQLite/ sqlite-vec to find similar past skills by semantic intent.

Upgrades:
  - Success/failure tracking with win rates per skill
  - Skill versioning: keeps history when a skill is improved
  - Skill dependency graph: tracks which skills need which tools
  - Anti-patterns: stores failed approaches to avoid repeating mistakes
"""
import os
import time
import json
import sqlite3

from jarvis_one.memory.embedding_compat import load_sentence_transformer
from jarvis_one.memory.sqlite_vec_store import PersistentVectorClient
from typing import List, Dict, Any, Optional


class ProceduralStore:
    def __init__(self, persist_dir: str = "jarvis_memory/chroma_procedural"):
        self.persist_dir = persist_dir
        os.makedirs(self.persist_dir, exist_ok=True)

        # Persistent vector store for semantic skill search.
        self.client = PersistentVectorClient(self.persist_dir)
        self.collection = self.client.get_or_create_collection(
            name="procedural_skills",
            metadata={"hnsw:space": "cosine"}
        )

        # SQLite for skill metadata, versioning, and anti-patterns
        self._db_path = os.path.join(os.path.dirname(self.persist_dir), "procedural_index.db")
        self._init_db()

        # Load local embedding model
        model_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "my_jarvis_models", "memory_embedder"
        )
        try:
            self.embedder = load_sentence_transformer(model_path)
        except Exception as e:
            print(f"Warning: Could not load local embedder from {model_path}. Error: {e}")
            self.embedder = None

    def _init_db(self):
        """Initialize skill metadata database."""
        conn = sqlite3.connect(self._db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute('''
            CREATE TABLE IF NOT EXISTS skills (
                skill_name TEXT PRIMARY KEY,
                description TEXT,
                code TEXT,
                version INTEGER DEFAULT 1,
                success_count INTEGER DEFAULT 0,
                failure_count INTEGER DEFAULT 0,
                last_used REAL,
                created_at REAL,
                dependencies TEXT DEFAULT '[]',
                tags TEXT DEFAULT '[]'
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS skill_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                skill_name TEXT,
                version INTEGER,
                code TEXT,
                description TEXT,
                timestamp REAL,
                change_reason TEXT
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS anti_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_description TEXT,
                failed_approach TEXT,
                failure_reason TEXT,
                timestamp REAL,
                tags TEXT DEFAULT '[]'
            )
        ''')
        conn.commit()
        conn.close()

    def _get_embedding(self, text: str, *, is_query: bool = False) -> List[float]:
        if not self.embedder:
            return []
        try:
            return self.embedder.encode(text, convert_to_numpy=True, is_query=is_query).tolist()
        except TypeError:
            return self.embedder.encode(text, convert_to_numpy=True).tolist()

    # ─────────────────────────────────────────────
    # STORE SKILLS
    # ─────────────────────────────────────────────

    def store_skill(self, skill_name: str, description: str, code: str,
                    dependencies: List[str] = None,
                    tags: List[str] = None) -> bool:
        """
        Store a successful skill/code snippet with versioning.
        If skill already exists, creates a new version.
        """
        embedding = self._get_embedding(description)
        if not embedding:
            return False

        now = time.time()
        deps = dependencies or []
        skill_tags = tags or []

        try:
            conn = sqlite3.connect(self._db_path)

            # Check if skill exists
            cursor = conn.execute(
                "SELECT version, code FROM skills WHERE skill_name = ?", (skill_name,)
            )
            existing = cursor.fetchone()

            if existing:
                old_version = existing[0]
                old_code = existing[1]
                new_version = old_version + 1

                # Save old version to history
                conn.execute(
                    "INSERT INTO skill_history (skill_name, version, code, description, timestamp, change_reason) VALUES (?,?,?,?,?,?)",
                    (skill_name, old_version, old_code, description, now, "Upgraded")
                )

                # Update to new version
                conn.execute(
                    "UPDATE skills SET code = ?, description = ?, version = ?, last_used = ?, dependencies = ?, tags = ? WHERE skill_name = ?",
                    (code, description, new_version, now, json.dumps(deps), json.dumps(skill_tags), skill_name)
                )

                # Update vector
                self.collection.update(
                    ids=[skill_name],
                    documents=[description],
                    embeddings=[embedding],
                    metadatas=[{"code": code[:500], "version": new_version}]
                )
            else:
                # New skill
                conn.execute(
                    "INSERT INTO skills (skill_name, description, code, version, created_at, last_used, dependencies, tags) VALUES (?,?,?,1,?,?,?,?)",
                    (skill_name, description, code, now, now, json.dumps(deps), json.dumps(skill_tags))
                )

                self.collection.add(
                    ids=[skill_name],
                    documents=[description],
                    embeddings=[embedding],
                    metadatas=[{"code": code[:500], "version": 1}]
                )

            conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"Error storing skill: {e}")
            return False

    # ─────────────────────────────────────────────
    # SEARCH SKILLS
    # ─────────────────────────────────────────────

    def search_skills(self, intent_description: str, limit: int = 3) -> List[Dict[str, Any]]:
        """Find relevant skills based on intent, sorted by relevance × success rate."""
        embedding = self._get_embedding(intent_description, is_query=True)
        if not embedding:
            return []

        try:
            results = self.collection.query(
                query_embeddings=[embedding],
                n_results=limit
            )

            skills = []
            if results["ids"] and results["ids"][0]:
                conn = sqlite3.connect(self._db_path)
                for i in range(len(results["ids"][0])):
                    skill_name = results["ids"][0][i]

                    # Get full metadata from SQLite
                    cursor = conn.execute(
                        "SELECT description, code, version, success_count, failure_count, dependencies, tags FROM skills WHERE skill_name = ?",
                        (skill_name,)
                    )
                    row = cursor.fetchone()

                    if row:
                        success = row[3]
                        failure = row[4]
                        win_rate = success / max(1, success + failure)
                        skills.append({
                            "name": skill_name,
                            "description": row[0],
                            "code": row[1],
                            "version": row[2],
                            "success_count": success,
                            "failure_count": failure,
                            "win_rate": round(win_rate, 2),
                            "dependencies": json.loads(row[5]) if row[5] else [],
                            "tags": json.loads(row[6]) if row[6] else [],
                            "distance": results["distances"][0][i] if results["distances"] else 0.0
                        })

                        # Update last_used
                        conn.execute(
                            "UPDATE skills SET last_used = ? WHERE skill_name = ?",
                            (time.time(), skill_name)
                        )

                conn.commit()
                conn.close()

            return skills
        except Exception as e:
            print(f"Error searching skills: {e}")
            return []

    # ─────────────────────────────────────────────
    # SUCCESS / FAILURE TRACKING
    # ─────────────────────────────────────────────

    def record_success(self, skill_name: str) -> bool:
        """Record a successful use of a skill."""
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute(
                "UPDATE skills SET success_count = success_count + 1, last_used = ? WHERE skill_name = ?",
                (time.time(), skill_name)
            )
            conn.commit()
            conn.close()
            return True
        except Exception:
            return False

    def record_failure(self, skill_name: str) -> bool:
        """Record a failed use of a skill."""
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute(
                "UPDATE skills SET failure_count = failure_count + 1, last_used = ? WHERE skill_name = ?",
                (time.time(), skill_name)
            )
            conn.commit()
            conn.close()
            return True
        except Exception:
            return False

    # ─────────────────────────────────────────────
    # ANTI-PATTERNS (Learning from Failures)
    # ─────────────────────────────────────────────

    def store_anti_pattern(self, task_description: str, failed_approach: str,
                           failure_reason: str, tags: List[str] = None) -> bool:
        """Store a failed approach to avoid repeating mistakes."""
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute(
                "INSERT INTO anti_patterns (task_description, failed_approach, failure_reason, timestamp, tags) VALUES (?,?,?,?,?)",
                (task_description, failed_approach, failure_reason, time.time(), json.dumps(tags or []))
            )
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"Error storing anti-pattern: {e}")
            return False

    def search_anti_patterns(self, task_description: str, limit: int = 3) -> List[Dict[str, Any]]:
        """Find anti-patterns relevant to a task to avoid known failures."""
        try:
            conn = sqlite3.connect(self._db_path)
            cursor = conn.execute(
                "SELECT task_description, failed_approach, failure_reason FROM anti_patterns "
                "WHERE task_description LIKE ? ORDER BY timestamp DESC LIMIT ?",
                (f"%{task_description[:50]}%", limit)
            )
            results = []
            for row in cursor.fetchall():
                results.append({
                    "task": row[0],
                    "failed_approach": row[1],
                    "failure_reason": row[2]
                })
            conn.close()
            return results
        except Exception:
            return []

    # ─────────────────────────────────────────────
    # SKILL VERSIONING
    # ─────────────────────────────────────────────

    def get_skill_history(self, skill_name: str) -> List[Dict[str, Any]]:
        """Get version history for a skill."""
        try:
            conn = sqlite3.connect(self._db_path)
            cursor = conn.execute(
                "SELECT version, code, description, timestamp, change_reason FROM skill_history "
                "WHERE skill_name = ? ORDER BY version DESC",
                (skill_name,)
            )
            history = []
            for row in cursor.fetchall():
                history.append({
                    "version": row[0], "code": row[1],
                    "description": row[2], "timestamp": row[3],
                    "change_reason": row[4]
                })
            conn.close()
            return history
        except Exception:
            return []

    # ─────────────────────────────────────────────
    # STATS
    # ─────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        """Get procedural memory statistics."""
        try:
            conn = sqlite3.connect(self._db_path)

            cursor = conn.execute("SELECT COUNT(*) FROM skills")
            total_skills = cursor.fetchone()[0]

            cursor = conn.execute("SELECT COUNT(*) FROM anti_patterns")
            total_anti = cursor.fetchone()[0]

            cursor = conn.execute(
                "SELECT skill_name, success_count, failure_count FROM skills ORDER BY (success_count + failure_count) DESC LIMIT 5"
            )
            top_skills = []
            for row in cursor.fetchall():
                total = row[1] + row[2]
                win_rate = row[1] / max(1, total)
                top_skills.append({
                    "name": row[0], "uses": total, "win_rate": round(win_rate, 2)
                })

            conn.close()
            return {
                "total_skills": total_skills,
                "total_anti_patterns": total_anti,
                "top_skills": top_skills
            }
        except Exception:
            return {"total_skills": 0, "total_anti_patterns": 0, "top_skills": []}
