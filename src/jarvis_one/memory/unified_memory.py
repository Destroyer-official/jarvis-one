"""
Unified Memory System (v3.0 — IRONMAN+ Full Autonomy).
6-Tier Memory Architecture:
  1. Core Memory    — Permanent identity, directives, user preferences (JSON)
  2. Working Memory — In-session scratchpad with TTL and attention scoring
  3. Recall Memory  — Recent conversation turns (SQLite)
  4. Fact Store     — Structured facts with LLM-powered ADD/UPDATE/DELETE (SQLite)
  5. Archival Memory — Long-term semantic vector search (ChromaDB)
  6. Knowledge Graph — Entity-relationship store with GraphRAG retrieval (JSON)

All storage is 100% local. Zero API calls. Zero cloud dependencies.
"""

import os
import json
import sqlite3
import threading
from typing import Dict, List, Any, Optional, Callable
from jarvis_one.core.errors import get_logger
from jarvis_one.memory.working_memory import WorkingMemory
from jarvis_one.memory.memory_decision_engine import MemoryDecisionEngine

logger = get_logger()


class UnifiedMemory:
    def __init__(self, persist_dir="jarvis_memory"):
        self.persist_dir = persist_dir
        os.makedirs(self.persist_dir, exist_ok=True)
        self._lock = threading.Lock()

        # 1. Core Memory (Persona, Identity, Preferences)
        self.core_memory_path = os.path.join(self.persist_dir, "core_memory.json")
        self.core_memory = self._load_core_memory()

        # 2. Recall Memory (SQLite for recent conversations)
        self.recall_db_path = os.path.join(self.persist_dir, "recall_memory.db")
        self._init_recall_db()

        # 3. Archival Memory (ChromaDB + semantic search via MemoryModule)
        self.archival = None
        self.archival_error: Optional[str] = None
        try:
            from jarvis_one.memory.memory_module import MemoryModule
            from jarvis_one.platform.paths import MEMORY_EMBEDDER_DIR, local_model_dir

            model_path = local_model_dir(MEMORY_EMBEDDER_DIR)
            if model_path is None:
                self.archival_error = (
                    f"no local embedding model at {MEMORY_EMBEDDER_DIR}"
                )
                logger.warning(
                    "Archival memory disabled: no local embedding model at %s",
                    MEMORY_EMBEDDER_DIR,
                )
            else:
                self.archival = MemoryModule(
                    persist_directory=os.path.join(self.persist_dir, "chroma"),
                    embedding_model_path=str(model_path),
                )
        except Exception as e:
            self.archival_error = str(e)
            logger.warning(f"Could not initialize Archival Memory: {e}")

        # 4. Knowledge Graph (Entity-Relationship Store) — NOW WIRED
        self.knowledge_graph = None
        try:
            from jarvis_one.memory.knowledge_graph import KnowledgeGraph
            self.knowledge_graph = KnowledgeGraph(
                persist_path=os.path.join(self.persist_dir, "knowledge_graph.json")
            )
            kg_stats = self.knowledge_graph.get_stats()
            logger.info(
                f"Knowledge Graph online: {kg_stats['total_entities']} entities, "
                f"{kg_stats['total_relationships']} relationships"
            )
        except Exception as e:
            logger.warning(f"Could not initialize Knowledge Graph: {e}")

        # 5. Working Memory (In-session scratchpad with TTL)
        self.working_memory = WorkingMemory(persist_dir=self.persist_dir)
        logger.info("Working Memory online")

        # 6. Memory Decision Engine (Mem0-style fact extraction)
        self.decision_engine = MemoryDecisionEngine(persist_dir=self.persist_dir)
        logger.info("Memory Decision Engine online")

        # Stats
        self._memory_stats = {
            "conversations_stored": 0,
            "entities_extracted": 0,
            "relationships_inferred": 0,
            "context_retrievals": 0,
            "facts_extracted": 0,
        }

    @property
    def embedding_model(self):
        """Pass-through property for systems like DynamicFileIndexer expecting the old memory signature."""
        if self.archival:
            return self.archival.embedding_model
        return None

    # ─────────────────────────────────────────────
    # CORE MEMORY
    # ─────────────────────────────────────────────
    def _load_core_memory(self) -> Dict[str, Any]:
        """Loads or creates the Core Memory file."""
        if os.path.exists(self.core_memory_path):
            try:
                with open(self.core_memory_path, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except:
                pass

        # Default Core Memory Persona
        default_core = {
            "identity": "I am JARVIS, an advanced autonomous AI system capable of multi-step reasoning, tool execution, and self-evolution.",
            "user_preferences": "The user expects concise, highly accurate, and directly actionable responses.",
            "active_directives": ["Ensure code is verified before executing", "Maintain system stability"],
            "learned_facts": {},
        }
        self.update_core_memory(default_core)
        return default_core

    def update_core_memory(self, new_data: Dict[str, Any]):
        """Agent can autonomously self-edit its Core Memory."""
        if not hasattr(self, 'core_memory') or self.core_memory is None:
            self.core_memory = {}
        self.core_memory.update(new_data)
        with open(self.core_memory_path, 'w', encoding='utf-8') as f:
            json.dump(self.core_memory, f, indent=4)
        logger.info("Core memory updated and saved.")

    # ─────────────────────────────────────────────
    # RECALL MEMORY (SQLite)
    # ─────────────────────────────────────────────
    def _init_recall_db(self):
        """Initializes SQLite database keeping track of the last N conversation turns."""
        self.conn = sqlite3.connect(self.recall_db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.cursor = self.conn.cursor()
        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS recent_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                role TEXT,
                content TEXT
            )
        ''')
        self.conn.commit()

    # ─────────────────────────────────────────────
    # STORE CONVERSATION (Unified Pipeline)
    # ─────────────────────────────────────────────
    def store_conversation(self, user_input: str, response: str):
        """
        Stores conversation into ALL memory tiers:
          1. Recall (SQLite) — for recent turn history
          2. Archival (ChromaDB) — for semantic vector search
          3. Knowledge Graph — auto-extract entities & relationships
        """
        with self._lock:
            # 1. Store in Recall (SQLite)
            try:
                self.cursor.execute("INSERT INTO recent_turns (role, content) VALUES ('user', ?)", (user_input,))
                self.cursor.execute("INSERT INTO recent_turns (role, content) VALUES ('assistant', ?)", (response,))
                self.conn.commit()
            except Exception as e:
                logger.error(f"Failed to store in Recall memory: {e}")

            # 2. Store in Archival (ChromaDB Vector Store)
            if self.archival:
                try:
                    self.archival.store_conversation(user_input, response)
                except Exception as e:
                    logger.warning(f"Failed to store in Archival memory: {e}")

            # 3. Extract and store in Knowledge Graph
            if self.knowledge_graph:
                try:
                    self._extract_and_store_knowledge(user_input, response)
                except Exception as e:
                    logger.warning(f"Knowledge Graph extraction failed: {e}")

            self._memory_stats["conversations_stored"] += 1

    def _extract_and_store_knowledge(self, user_input: str, response: str):
        """
        Auto-extract entities and relationships from conversation and
        store them in the Knowledge Graph. This is the GraphRAG integration point.
        """
        combined_text = f"{user_input}\n{response}"

        # Extract entities from conversation text
        entities = self.knowledge_graph.extract_entities_from_text(combined_text)

        if not entities:
            return

        # Add extracted entities to the graph
        added_count = 0
        for entity in entities:
            try:
                self.knowledge_graph.add_entity(entity)
                added_count += 1
            except Exception as e:
                logger.debug(f"Failed to add entity {entity.name}: {e}")

        self._memory_stats["entities_extracted"] += added_count

        # Infer relationships between co-occurring entities
        if len(entities) >= 2:
            relationships = self.knowledge_graph.infer_relationships(combined_text, entities)
            rel_count = 0
            for rel in relationships:
                try:
                    if self.knowledge_graph.add_relationship(rel):
                        rel_count += 1
                except Exception as e:
                    logger.debug(f"Failed to add relationship: {e}")

            self._memory_stats["relationships_inferred"] += rel_count

        if added_count > 0:
            logger.info(f"KG: Extracted {added_count} entities, {self._memory_stats['relationships_inferred']} relationships from conversation")

    # ─────────────────────────────────────────────
    # RECALL RETRIEVAL
    # ─────────────────────────────────────────────
    def get_recall_memory(self, limit: int = 10) -> str:
        """Retrieves recent conversation history."""
        self.cursor.execute("SELECT role, content FROM recent_turns ORDER BY id DESC LIMIT ?", (limit,))
        rows = self.cursor.fetchall()

        if not rows:
            return ""

        history = "\n".join([f"{row[0].upper()}: {row[1]}" for row in reversed(rows)])
        return history

    # ─────────────────────────────────────────────
    # HYBRID CONTEXT WINDOW (Vector + Graph + Core)
    # ─────────────────────────────────────────────
    def get_context_window(self, query: str) -> str:
        """
        Builds the context window for the LLM using 6-TIER HYBRID retrieval:
          1. Core Memory     → Always present (identity, directives)
          2. Working Memory   → Active session scratchpad (highest attention items)
          3. Known Facts      → Structured facts from decision engine
          4. Recall Memory    → Recent conversation turns
          5. Archival Memory  → ChromaDB semantic vector search
          6. Knowledge Graph  → Entity neighborhood + relationship context (GraphRAG)
        """
        self._memory_stats["context_retrievals"] += 1
        context_parts = []

        # 1. Core Memory (Always present)
        context_parts.append("=== SYSTEM CORE DIRECTIVES ===")
        context_parts.append(f"Identity: {self.core_memory.get('identity', '')}")
        context_parts.append(f"User Preferences: {self.core_memory.get('user_preferences', '')}")
        context_parts.append(f"Active Directives: {', '.join(self.core_memory.get('active_directives', []))}")

        # Legacy learned facts from core memory
        learned = self.core_memory.get("learned_facts", {})
        if learned:
            facts_str = "; ".join([f"{k}: {v}" for k, v in list(learned.items())[:10]])
            context_parts.append(f"Learned Facts: {facts_str}")

        # 2. Working Memory (Active session context)
        working_ctx = self.working_memory.get_context_string(max_items=5)
        if working_ctx:
            context_parts.append(f"\n{working_ctx}")

        # 3. Known Facts from Decision Engine
        facts_ctx = self.decision_engine.get_facts_for_context(limit=10)
        if facts_ctx:
            context_parts.append(f"\n{facts_ctx}")

        # 4. Recent Recall (Last 5 turns)
        recall = self.get_recall_memory(limit=5)
        if recall:
            context_parts.append("\n=== RECENT CONVERSATION ===")
            context_parts.append(recall)

        # 5. Archival Memory (Relevant semantic search)
        if self.archival:
            try:
                archival_results = self.archival.get_context_window(query)
                if archival_results and archival_results.strip():
                    context_parts.append("\n=== RELEVANT LONG-TERM MEMORY ===")
                    context_parts.append(archival_results)
            except Exception as e:
                logger.error(f"Error fetching archival memory: {e}")

        # 6. Knowledge Graph Context (GraphRAG hybrid retrieval)
        if self.knowledge_graph:
            try:
                graph_context = self._get_graph_context(query)
                if graph_context:
                    context_parts.append("\n=== KNOWLEDGE GRAPH CONTEXT ===")
                    context_parts.append(graph_context)
            except Exception as e:
                logger.warning(f"Error fetching Knowledge Graph context: {e}")

        return "\n".join(context_parts)

    def _get_graph_context(self, query: str) -> str:
        """
        GraphRAG-style retrieval: search the knowledge graph for entities
        relevant to the query and return their neighborhood context.
        """
        if not self.knowledge_graph:
            return ""

        # Search for matching entities
        matching_entities = self.knowledge_graph.search(query, limit=5)

        if not matching_entities:
            return ""

        context_lines = []

        for entity in matching_entities[:3]:  # Top 3 most relevant entities
            # Entity info
            props = ", ".join([f"{k}={v}" for k, v in list(entity.properties.items())[:3]])
            context_lines.append(f"• {entity.name} ({entity.entity_type}){': ' + props if props else ''}")

            # Get relationships for this entity
            relationships = self.knowledge_graph.get_relationships(entity.name)
            for rel in relationships[:5]:  # Limit relationships per entity
                direction = "→" if rel.source == entity.name else "←"
                other = rel.target if rel.source == entity.name else rel.source
                context_lines.append(f"  {direction} {rel.relationship_type} → {other}")

            # Get neighbors (1-hop graph walk)
            neighbors = self.knowledge_graph.get_neighbors(entity.name)
            if neighbors:
                neighbor_names = [n.name for n in neighbors[:5]]
                context_lines.append(f"  Connected to: {', '.join(neighbor_names)}")

        return "\n".join(context_lines) if context_lines else ""

    # ─────────────────────────────────────────────
    # KNOWLEDGE GRAPH DIRECT ACCESS
    # ─────────────────────────────────────────────
    def search_knowledge(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Search the knowledge graph directly."""
        if not self.knowledge_graph:
            return []

        entities = self.knowledge_graph.search(query, limit=limit)
        return [
            {
                "name": e.name,
                "type": e.entity_type,
                "properties": e.properties,
                "mentions": e.mentions
            }
            for e in entities
        ]

    def get_memory_stats(self) -> Dict[str, Any]:
        """Get comprehensive memory system statistics."""
        stats = dict(self._memory_stats)

        # Add recall stats
        try:
            self.cursor.execute("SELECT COUNT(*) FROM recent_turns")
            stats["recall_total_turns"] = self.cursor.fetchone()[0]
        except:
            stats["recall_total_turns"] = 0

        # Add knowledge graph stats
        if self.knowledge_graph:
            kg_stats = self.knowledge_graph.get_stats()
            stats["kg_entities"] = kg_stats.get("total_entities", 0)
            stats["kg_relationships"] = kg_stats.get("total_relationships", 0)
            stats["kg_entity_types"] = kg_stats.get("entity_types", {})
        else:
            stats["kg_entities"] = 0
            stats["kg_relationships"] = 0

        return stats

    # ─────────────────────────────────────────────
    # MEM0-STYLE INTELLIGENT STORAGE (PRODUCTION)
    # ─────────────────────────────────────────────
    def intelligent_store(self, user_input: str, response: str,
                          llm_generate_fn: Callable = None):
        """
        Mem0-style intelligent memory storage.
        Uses local LLM to extract structured facts and decide ADD/UPDATE/DELETE/NOOP.
        Also stores in all standard tiers (recall, archival, KG).

        Args:
            user_input: What the user said
            response: What JARVIS responded
            llm_generate_fn: A callable(prompt) -> str for the local LLM.
                             If None, uses heuristic extraction.
        """
        # 1. Standard pipeline (recall + archival + KG)
        self.store_conversation(user_input, response)

        # 2. Intelligent fact extraction + decision engine
        try:
            results = self.decision_engine.process_conversation(
                user_input, response, llm_generate_fn
            )
            total_actions = results.get("ADD", 0) + results.get("UPDATE", 0)
            if total_actions > 0:
                logger.info(f"Memory Decision Engine: {results}")
                self._memory_stats["facts_extracted"] += total_actions
        except Exception as e:
            logger.warning(f"Memory Decision Engine failed: {e}")

    def learn_user_fact(self, key: str, value: str):
        """Explicitly store a learned fact about the user in Core Memory AND Fact Store."""
        # Store in legacy core memory
        learned = self.core_memory.get("learned_facts", {})
        learned[key] = value
        self.update_core_memory({"learned_facts": learned})

        # Also store in the new decision engine fact store
        from jarvis_one.memory.memory_decision_engine import ExtractedFact, MemoryAction
        fact = ExtractedFact(
            key=key, value=value, category="personal",
            confidence=1.0, action=MemoryAction.ADD
        )
        self.decision_engine.decide_and_apply([fact])
        logger.info(f"Learned user fact: {key} = {value}")

    # ─────────────────────────────────────────────
    # WORKING MEMORY PASS-THROUGH
    # ─────────────────────────────────────────────
    def store_working(self, key: str, content: str, **kwargs):
        """Store an item in working memory."""
        return self.working_memory.store(key, content, **kwargs)

    def recall_working(self, key: str) -> Optional[str]:
        """Recall a specific item from working memory."""
        return self.working_memory.recall(key)

    def get_working_context(self) -> str:
        """Get working memory context string for LLM."""
        return self.working_memory.get_context_string()

    def persist_all(self):
        """Persist all volatile memory to disk."""
        self.working_memory.persist()
        logger.info("All volatile memory persisted to disk.")
