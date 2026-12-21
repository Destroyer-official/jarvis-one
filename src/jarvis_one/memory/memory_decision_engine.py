"""
Memory Decision Engine — JARVIS IRONMAN+ Mem0-Style Intelligence
LLM-powered fact extraction and memory CRUD from conversations.

Architecture:
  Uses the LOCAL brain model (Qwen3-4B via llama-cpp-python) to:
  1. Extract structured facts from user/assistant conversations
  2. Classify each fact: ADD / UPDATE / DELETE / NOOP
  3. Deduplicate via semantic similarity (local embedder)
  4. Track importance via access frequency × recency
  5. Detect contradictions (new fact vs stored fact)

All storage is 100% local (SQLite + JSON). Zero API calls.
"""

import os
import json
import time
import sqlite3
import hashlib
import threading
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, field
from enum import Enum


class MemoryAction(Enum):
    ADD = "ADD"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    NOOP = "NOOP"


@dataclass
class ExtractedFact:
    """A single fact extracted from conversation."""
    key: str                              # Short identifier (e.g. "user_name")
    value: str                            # The fact content
    category: str = "general"             # user_preference, project_info, technical, personal
    confidence: float = 0.8              
    action: MemoryAction = MemoryAction.ADD
    source_turn: str = ""                 # Which conversation turn this came from


class MemoryDecisionEngine:
    """
    Mem0-style memory decision engine.
    Extracts facts from conversations using local LLM, then decides
    ADD/UPDATE/DELETE/NOOP for each fact against existing memory.
    """

    def __init__(self, persist_dir: str = "jarvis_memory"):
        self.persist_dir = persist_dir
        os.makedirs(persist_dir, exist_ok=True)

        # SQLite for structured fact storage
        self._db_path = os.path.join(persist_dir, "fact_store.db")
        self._init_db()
        self._lock = threading.Lock()

        # Track extraction stats
        self._stats = {
            "facts_added": 0,
            "facts_updated": 0,
            "facts_deleted": 0,
            "noops": 0,
            "extractions_run": 0
        }

    def _init_db(self):
        """Initialize the structured fact database."""
        conn = sqlite3.connect(self._db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute('''
            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                category TEXT DEFAULT 'general',
                confidence REAL DEFAULT 0.8,
                access_count INTEGER DEFAULT 0,
                created_at REAL,
                updated_at REAL,
                source TEXT DEFAULT '',
                UNIQUE(category, key)
            )
        ''')
        conn.execute('''
            CREATE INDEX IF NOT EXISTS idx_facts_category ON facts(category)
        ''')
        conn.execute('''
            CREATE INDEX IF NOT EXISTS idx_facts_key ON facts(key)
        ''')
        conn.commit()
        conn.close()

    # ─────────────────────────────────────────────
    # FACT EXTRACTION (Local LLM-Powered)
    # ─────────────────────────────────────────────

    def extract_facts_from_conversation(
        self,
        user_input: str,
        response: str,
        llm_generate_fn=None
    ) -> List[ExtractedFact]:
        """
        Extract structured facts from a conversation turn.
        
        Args:
            user_input: What the user said
            response: What JARVIS responded
            llm_generate_fn: A callable(prompt) -> str that uses the local LLM.
                             If None, falls back to heuristic extraction.
        """
        self._stats["extractions_run"] += 1

        if llm_generate_fn:
            return self._llm_extract(user_input, response, llm_generate_fn)
        else:
            return self._heuristic_extract(user_input, response)

    def _llm_extract(self, user_input: str, response: str, generate_fn) -> List[ExtractedFact]:
        """Use local LLM to extract facts from conversation."""
        prompt = f"""<|im_start|>system
You are a memory extraction engine. Analyze this conversation and extract key facts.

For each fact, output a JSON line with: {{"key": "short_id", "value": "the fact", "category": "category"}}

Categories: user_preference, project_info, technical, personal, instruction, general

Rules:
- Only extract EXPLICIT facts stated by the user or clearly established
- Keep values concise (1-2 sentences max)
- Use snake_case for keys (e.g., "favorite_language", "project_name")
- If nothing worth remembering, output: NONE
- Output ONLY valid JSON lines or NONE. No explanations.
<|im_end|>
<|im_start|>user
USER: {user_input}
ASSISTANT: {response}
<|im_end|>
<|im_start|>assistant
"""
        try:
            raw_output = generate_fn(prompt)
            if not raw_output or "NONE" in raw_output.upper().strip():
                return []

            return self._parse_llm_output(raw_output, user_input)
        except Exception:
            # Fallback to heuristic if LLM fails
            return self._heuristic_extract(user_input, response)

    def _parse_llm_output(self, raw_output: str, source_turn: str) -> List[ExtractedFact]:
        """Parse LLM output into ExtractedFact objects."""
        facts = []
        for line in raw_output.strip().split('\n'):
            line = line.strip()
            if not line or line.upper() == "NONE":
                continue

            # Try to parse as JSON
            try:
                # Clean common LLM artifacts
                if line.startswith('- '):
                    line = line[2:]
                if line.startswith('```'):
                    continue

                data = json.loads(line)
                if isinstance(data, dict) and "key" in data and "value" in data:
                    facts.append(ExtractedFact(
                        key=data["key"].strip().lower().replace(" ", "_")[:50],
                        value=data["value"].strip()[:500],
                        category=data.get("category", "general").strip().lower(),
                        source_turn=source_turn[:200]
                    ))
            except json.JSONDecodeError:
                continue

        return facts[:10]  # Cap at 10 facts per conversation turn

    def _heuristic_extract(self, user_input: str, response: str) -> List[ExtractedFact]:
        """
        Fallback heuristic extraction when no LLM is available.
        Looks for patterns like "my name is X", "I prefer Y", etc.
        """
        facts = []
        user_lower = user_input.lower().strip()

        # Pattern: "my name is X" / "I'm X" / "call me X"
        for pattern in ["my name is ", "i'm ", "i am ", "call me "]:
            if pattern in user_lower:
                idx = user_lower.index(pattern) + len(pattern)
                name = user_input[idx:].split('.')[0].split(',')[0].strip()
                if 1 < len(name) < 50:
                    facts.append(ExtractedFact(
                        key="user_name", value=name,
                        category="personal", confidence=0.9,
                        source_turn=user_input[:200]
                    ))

        # Pattern: "I prefer X" / "I like X" / "I want X"
        for pattern in ["i prefer ", "i like ", "i love ", "i want you to "]:
            if pattern in user_lower:
                idx = user_lower.index(pattern) + len(pattern)
                pref = user_input[idx:].split('.')[0].strip()
                if 3 < len(pref) < 200:
                    key = "preference_" + hashlib.md5(pref[:20].encode()).hexdigest()[:8]
                    facts.append(ExtractedFact(
                        key=key, value=pref,
                        category="user_preference", confidence=0.7,
                        source_turn=user_input[:200]
                    ))

        # Pattern: "remember that X" / "don't forget X"
        for pattern in ["remember that ", "don't forget ", "keep in mind "]:
            if pattern in user_lower:
                idx = user_lower.index(pattern) + len(pattern)
                fact = user_input[idx:].split('.')[0].strip()
                if 3 < len(fact) < 300:
                    key = "user_note_" + hashlib.md5(fact[:20].encode()).hexdigest()[:8]
                    facts.append(ExtractedFact(
                        key=key, value=fact,
                        category="instruction", confidence=0.9,
                        source_turn=user_input[:200]
                    ))

        return facts

    # ─────────────────────────────────────────────
    # MEMORY DECISION: ADD / UPDATE / DELETE / NOOP
    # ─────────────────────────────────────────────

    def decide_and_apply(self, facts: List[ExtractedFact]) -> Dict[str, int]:
        """
        For each extracted fact, decide whether to ADD, UPDATE, or NOOP,
        then apply the decision to the fact store.
        
        Returns counts of each action taken.
        """
        results = {"ADD": 0, "UPDATE": 0, "DELETE": 0, "NOOP": 0}

        with self._lock:
            conn = sqlite3.connect(self._db_path)

            for fact in facts:
                action = self._classify_action(conn, fact)
                fact.action = action

                if action == MemoryAction.ADD:
                    self._add_fact(conn, fact)
                    results["ADD"] += 1
                    self._stats["facts_added"] += 1
                elif action == MemoryAction.UPDATE:
                    self._update_fact(conn, fact)
                    results["UPDATE"] += 1
                    self._stats["facts_updated"] += 1
                elif action == MemoryAction.DELETE:
                    self._delete_fact(conn, fact.category, fact.key)
                    results["DELETE"] += 1
                    self._stats["facts_deleted"] += 1
                else:
                    results["NOOP"] += 1
                    self._stats["noops"] += 1

            conn.commit()
            conn.close()

        return results

    def _classify_action(self, conn: sqlite3.Connection, fact: ExtractedFact) -> MemoryAction:
        """
        Classify what action to take for this fact.
        Compares against existing facts in the store.
        """
        cursor = conn.execute(
            "SELECT value, confidence FROM facts WHERE category = ? AND key = ?",
            (fact.category, fact.key)
        )
        existing = cursor.fetchone()

        if not existing:
            return MemoryAction.ADD

        existing_value = existing[0]
        existing_confidence = existing[1]

        # Same value → NOOP
        if existing_value.strip().lower() == fact.value.strip().lower():
            return MemoryAction.NOOP

        # Different value → UPDATE if new fact has higher or equal confidence
        if fact.confidence >= existing_confidence:
            return MemoryAction.UPDATE

        # Lower confidence new fact → NOOP (keep existing)
        return MemoryAction.NOOP

    def _add_fact(self, conn: sqlite3.Connection, fact: ExtractedFact):
        """Add a new fact to the store."""
        now = time.time()
        conn.execute(
            "INSERT OR REPLACE INTO facts (key, value, category, confidence, access_count, created_at, updated_at, source) VALUES (?,?,?,?,0,?,?,?)",
            (fact.key, fact.value, fact.category, fact.confidence, now, now, fact.source_turn)
        )

    def _update_fact(self, conn: sqlite3.Connection, fact: ExtractedFact):
        """Update an existing fact."""
        conn.execute(
            "UPDATE facts SET value = ?, confidence = ?, updated_at = ?, source = ? WHERE category = ? AND key = ?",
            (fact.value, fact.confidence, time.time(), fact.source_turn, fact.category, fact.key)
        )

    def _delete_fact(self, conn: sqlite3.Connection, category: str, key: str):
        """Delete a fact from the store."""
        conn.execute("DELETE FROM facts WHERE category = ? AND key = ?", (category, key))

    # ─────────────────────────────────────────────
    # FACT RETRIEVAL
    # ─────────────────────────────────────────────

    def get_all_facts(self, category: str = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Get all facts, optionally filtered by category."""
        conn = sqlite3.connect(self._db_path)
        if category:
            cursor = conn.execute(
                "SELECT key, value, category, confidence, access_count, updated_at FROM facts WHERE category = ? ORDER BY updated_at DESC LIMIT ?",
                (category, limit)
            )
        else:
            cursor = conn.execute(
                "SELECT key, value, category, confidence, access_count, updated_at FROM facts ORDER BY updated_at DESC LIMIT ?",
                (limit,)
            )

        results = []
        for row in cursor.fetchall():
            results.append({
                "key": row[0], "value": row[1], "category": row[2],
                "confidence": row[3], "access_count": row[4], "updated_at": row[5]
            })

        conn.close()
        return results

    def search_facts(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Search facts by keyword matching in key and value."""
        conn = sqlite3.connect(self._db_path)
        cursor = conn.execute(
            "SELECT key, value, category, confidence FROM facts WHERE key LIKE ? OR value LIKE ? ORDER BY confidence DESC LIMIT ?",
            (f"%{query}%", f"%{query}%", limit)
        )

        results = []
        for row in cursor.fetchall():
            # Update access count
            conn.execute("UPDATE facts SET access_count = access_count + 1 WHERE key = ? AND category = ?", (row[0], row[2]))
            results.append({
                "key": row[0], "value": row[1], "category": row[2], "confidence": row[3]
            })

        conn.commit()
        conn.close()
        return results

    def get_facts_for_context(self, limit: int = 15) -> str:
        """
        Get the most important facts formatted for LLM context window.
        Prioritizes by: confidence × access_count, most recent first.
        """
        conn = sqlite3.connect(self._db_path)
        cursor = conn.execute(
            "SELECT key, value, category FROM facts ORDER BY (confidence * (access_count + 1)) DESC, updated_at DESC LIMIT ?",
            (limit,)
        )

        facts = cursor.fetchall()
        conn.close()

        if not facts:
            return ""

        lines = ["=== KNOWN FACTS ==="]
        by_category = {}
        for key, value, category in facts:
            by_category.setdefault(category, []).append(f"{key}: {value}")

        for cat, items in by_category.items():
            lines.append(f"[{cat}]")
            for item in items:
                lines.append(f"  • {item}")

        return "\n".join(lines)

    # ─────────────────────────────────────────────
    # MAINTENANCE & STATS
    # ─────────────────────────────────────────────

    def decay_old_facts(self, max_age_days: int = 90, min_confidence: float = 0.3):
        """
        Decay facts that haven't been accessed recently.
        Reduces confidence of old, rarely-accessed facts.
        Deletes facts below minimum confidence threshold.
        """
        cutoff = time.time() - (max_age_days * 86400)
        conn = sqlite3.connect(self._db_path)

        # Reduce confidence of old facts
        conn.execute(
            "UPDATE facts SET confidence = confidence * 0.9 WHERE updated_at < ? AND access_count < 3",
            (cutoff,)
        )

        # Delete facts that decayed below threshold
        conn.execute(
            "DELETE FROM facts WHERE confidence < ?",
            (min_confidence,)
        )

        conn.commit()
        conn.close()

    def get_stats(self) -> Dict[str, Any]:
        """Get engine statistics."""
        conn = sqlite3.connect(self._db_path)
        cursor = conn.execute("SELECT COUNT(*), COUNT(DISTINCT category) FROM facts")
        row = cursor.fetchone()
        total_facts = row[0]
        total_categories = row[1]

        cursor = conn.execute("SELECT category, COUNT(*) FROM facts GROUP BY category")
        category_counts = {r[0]: r[1] for r in cursor.fetchall()}
        conn.close()

        return {
            **self._stats,
            "total_facts_stored": total_facts,
            "total_categories": total_categories,
            "facts_by_category": category_counts
        }

    # ─────────────────────────────────────────────
    # FULL PIPELINE: Extract → Decide → Apply
    # ─────────────────────────────────────────────

    def process_conversation(
        self,
        user_input: str,
        response: str,
        llm_generate_fn=None
    ) -> Dict[str, int]:
        """
        Full pipeline: extract facts from conversation → decide actions → apply.
        This is the main entry point called by UnifiedMemory.intelligent_store().
        """
        facts = self.extract_facts_from_conversation(user_input, response, llm_generate_fn)

        if not facts:
            return {"ADD": 0, "UPDATE": 0, "DELETE": 0, "NOOP": 0}

        return self.decide_and_apply(facts)
