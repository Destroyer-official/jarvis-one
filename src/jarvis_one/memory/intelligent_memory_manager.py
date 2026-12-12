"""
Intelligent Memory Manager v1.0 — Mem0-Style Memory Decision Engine.

IRONMAN+ Phase 2: Replaces passive store_conversation() with an intelligent
pipeline that uses LLM to extract structured facts and make
ADD / UPDATE / DELETE / NOOP decisions per memory entry.

Architecture:
  1. EXTRACTION: LLM extracts structured facts/preferences from raw conversation
  2. DECISION: For each extracted fact, decide: ADD / UPDATE / DELETE / NOOP
  3. STORAGE: Persist decisions to the appropriate memory tier
  4. DISTILLATION: Periodically compress episodic → semantic memories
"""

import json
import time
import threading
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, field
from enum import Enum

from jarvis_one.core.errors import get_logger, log_info, log_warning

logger = get_logger()


class MemoryDecision(Enum):
    ADD = "ADD"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    NOOP = "NOOP"


class MemoryScope(Enum):
    USER = "user"          # Facts about the user (preferences, habits, identity)
    SESSION = "session"    # Session-level context (current project, task in progress)
    AGENT = "agent"        # Agent-level learning (tool usage patterns, error recovery)
    SYSTEM = "system"      # System facts (file locations, configurations)


@dataclass
class ExtractedFact:
    """A single fact extracted from conversation."""
    key: str                    # Unique identifier for the fact
    value: str                  # The fact content
    scope: MemoryScope         # Which memory scope this belongs to
    confidence: float          # 0.0-1.0 extraction confidence
    source: str                # "conversation", "tool_result", "observation"
    decision: MemoryDecision = MemoryDecision.NOOP
    existing_value: str = ""   # If UPDATE, what the old value was


@dataclass
class MemoryTransaction:
    """A batch of memory operations from one conversation turn."""
    timestamp: float
    user_input: str
    response: str
    facts: List[ExtractedFact] = field(default_factory=list)
    decisions_made: int = 0
    facts_added: int = 0
    facts_updated: int = 0
    facts_deleted: int = 0


# ─────────────────────────────────────────────
# LLM PROMPTS
# ─────────────────────────────────────────────
EXTRACTION_PROMPT = """You are a memory extraction engine. Extract structured facts from this conversation.

USER said: {user_input}
ASSISTANT said: {response}

Extract facts as JSON array. For each fact, specify:
- "key": short unique identifier (snake_case)
- "value": the fact/preference/information
- "scope": "user" (about the user), "session" (about current task), "agent" (about tool usage), "system" (about files/config)
- "confidence": 0.0-1.0

Only extract meaningful, persistent facts. Skip greetings, filler, and temporary details.
If no meaningful facts exist, return an empty array: []

Respond with ONLY a JSON array:"""

DECISION_PROMPT = """You are a memory management engine. For each new fact, decide what to do with existing memory.

Existing memories:
{existing_memories}

New facts to evaluate:
{new_facts}

For each new fact, decide:
- ADD: New information not in existing memories
- UPDATE: Replaces or corrects an existing memory
- DELETE: Contradicts or invalidates an existing memory
- NOOP: Already exists unchanged in memory

Respond with ONLY a JSON array where each item has:
- "key": the fact key
- "decision": "ADD", "UPDATE", "DELETE", or "NOOP"
- "reason": brief explanation

JSON array:"""


class IntelligentMemoryManager:
    """
    Mem0-style intelligent memory management.
    
    Uses LLM to:
      1. Extract facts from conversations
      2. Decide whether to ADD/UPDATE/DELETE/NOOP each fact
      3. Maintain coherent, non-redundant long-term memory
      4. Periodically distill episodic memories into semantic facts
    """

    def __init__(self, unified_memory, llm_agent=None):
        """
        Args:
            unified_memory: UnifiedMemory instance for actual storage
            llm_agent: LLMAgent for intelligent extraction (optional, falls back to heuristic)
        """
        self.memory = unified_memory
        self.llm_agent = llm_agent
        self._transaction_log: List[MemoryTransaction] = []
        self._stats = {
            "total_transactions": 0,
            "total_facts_extracted": 0,
            "total_facts_added": 0,
            "total_facts_updated": 0,
            "total_facts_deleted": 0,
            "total_noop": 0,
        }
        self._lock = threading.Lock()

        # Distillation config
        self._distillation_interval = 300  # Every 5 minutes
        self._last_distillation = time.time()
        self._distillation_threshold = 20  # Distill after N transactions

    def process_conversation(self, user_input: str, response: str) -> MemoryTransaction:
        """
        Main entry point: Process a conversation turn through the intelligent pipeline.
        
        Steps:
          1. Store raw conversation in all memory tiers (recall, archival, KG)
          2. Extract structured facts using LLM
          3. Make ADD/UPDATE/DELETE/NOOP decisions
          4. Apply decisions to Core Memory
        
        Returns:
            MemoryTransaction with details of all operations performed
        """
        transaction = MemoryTransaction(
            timestamp=time.time(),
            user_input=user_input,
            response=response
        )

        with self._lock:
            # 1. Always store raw conversation (recall, archival, knowledge graph)
            try:
                self.memory.store_conversation(user_input, response)
            except Exception as e:
                log_warning(f"Raw conversation storage failed: {e}")

            # 2. Extract facts
            facts = self._extract_facts(user_input, response)
            transaction.facts = facts
            self._stats["total_facts_extracted"] += len(facts)

            if not facts:
                self._stats["total_transactions"] += 1
                self._transaction_log.append(transaction)
                return transaction

            # 3. Make decisions
            self._make_decisions(facts)

            # 4. Apply decisions
            for fact in facts:
                try:
                    if fact.decision == MemoryDecision.ADD:
                        self._apply_add(fact)
                        transaction.facts_added += 1
                        self._stats["total_facts_added"] += 1

                    elif fact.decision == MemoryDecision.UPDATE:
                        self._apply_update(fact)
                        transaction.facts_updated += 1
                        self._stats["total_facts_updated"] += 1

                    elif fact.decision == MemoryDecision.DELETE:
                        self._apply_delete(fact)
                        transaction.facts_deleted += 1
                        self._stats["total_facts_deleted"] += 1

                    else:
                        self._stats["total_noop"] += 1

                    transaction.decisions_made += 1
                except Exception as e:
                    log_warning(f"Failed to apply {fact.decision.value} for '{fact.key}': {e}")

            self._stats["total_transactions"] += 1
            self._transaction_log.append(transaction)

            # Keep transaction log bounded
            if len(self._transaction_log) > 200:
                self._transaction_log = self._transaction_log[-100:]

            # Check if distillation is needed
            if self._should_distill():
                self._distill_memories()

        if transaction.facts_added + transaction.facts_updated > 0:
            log_info(
                f"[Memory] Transaction: {transaction.facts_added} added, "
                f"{transaction.facts_updated} updated, {transaction.facts_deleted} deleted"
            )

        return transaction

    # ─────────────────────────────────────────────
    # FACT EXTRACTION
    # ─────────────────────────────────────────────
    def _extract_facts(self, user_input: str, response: str) -> List[ExtractedFact]:
        """Extract structured facts from conversation using LLM or heuristics."""

        # Try LLM-based extraction
        if self.llm_agent:
            try:
                return self._llm_extract_facts(user_input, response)
            except Exception as e:
                log_warning(f"LLM fact extraction failed: {e}. Using heuristic fallback.")

        # Heuristic fallback
        return self._heuristic_extract_facts(user_input, response)

    def _llm_extract_facts(self, user_input: str, response: str) -> List[ExtractedFact]:
        """Use LLM to extract structured facts."""
        prompt = EXTRACTION_PROMPT.format(user_input=user_input[:500], response=response[:500])

        if hasattr(self.llm_agent, 'generate_json'):
            result = self.llm_agent.generate_json(prompt)
        elif hasattr(self.llm_agent, 'chat_silent'):
            raw = self.llm_agent.chat_silent(
                history=[{"role": "user", "content": prompt}],
                use_smart_routing=True
            )
            result = self._parse_json_array(raw)
        else:
            return []

        if not result or not isinstance(result, list):
            return []

        facts = []
        for item in result:
            if not isinstance(item, dict):
                continue
            try:
                scope = MemoryScope(item.get("scope", "user"))
            except ValueError:
                scope = MemoryScope.USER

            facts.append(ExtractedFact(
                key=item.get("key", f"fact_{int(time.time())}"),
                value=str(item.get("value", "")),
                scope=scope,
                confidence=float(item.get("confidence", 0.7)),
                source="conversation"
            ))

        return facts

    def _heuristic_extract_facts(self, user_input: str, response: str) -> List[ExtractedFact]:
        """Heuristic-based fact extraction when LLM is unavailable."""
        facts = []
        input_lower = user_input.lower()

        # Extract user preferences
        preference_patterns = [
            ("i prefer", "user_preference"),
            ("i like", "user_preference"),
            ("i want", "user_preference"),
            ("i need", "user_need"),
            ("my name is", "user_name"),
            ("i am", "user_identity"),
            ("call me", "user_name"),
            ("i work", "user_work"),
            ("my project", "user_project"),
        ]

        for pattern, key_prefix in preference_patterns:
            if pattern in input_lower:
                # Extract the value after the pattern
                idx = input_lower.index(pattern) + len(pattern)
                value = user_input[idx:].strip()
                # Take first sentence
                for delim in ['.', '!', '?', ',', '\n']:
                    if delim in value:
                        value = value[:value.index(delim)]
                        break
                value = value.strip()

                if value and len(value) > 2:
                    facts.append(ExtractedFact(
                        key=f"{key_prefix}_{hash(value) % 10000}",
                        value=f"{pattern} {value}",
                        scope=MemoryScope.USER,
                        confidence=0.6,
                        source="heuristic"
                    ))

        return facts

    # ─────────────────────────────────────────────
    # DECISION ENGINE
    # ─────────────────────────────────────────────
    def _make_decisions(self, facts: List[ExtractedFact]):
        """Decide ADD/UPDATE/DELETE/NOOP for each extracted fact."""

        # Get existing learned facts from core memory
        existing = self.memory.core_memory.get("learned_facts", {})

        if not existing:
            # No existing memories — all facts are ADDs
            for fact in facts:
                fact.decision = MemoryDecision.ADD
            return

        # Try LLM-based decisions
        if self.llm_agent and len(facts) <= 5:
            try:
                self._llm_make_decisions(facts, existing)
                return
            except Exception as e:
                log_warning(f"LLM decision engine failed: {e}. Using heuristic.")

        # Heuristic decisions
        for fact in facts:
            if fact.key in existing:
                if existing[fact.key] != fact.value:
                    fact.decision = MemoryDecision.UPDATE
                    fact.existing_value = existing[fact.key]
                else:
                    fact.decision = MemoryDecision.NOOP
            else:
                # Check for semantic overlap (simple substring match)
                found_similar = False
                for ek, ev in existing.items():
                    if fact.value.lower() in str(ev).lower() or str(ev).lower() in fact.value.lower():
                        fact.decision = MemoryDecision.UPDATE
                        fact.key = ek  # Use existing key
                        fact.existing_value = ev
                        found_similar = True
                        break

                if not found_similar:
                    fact.decision = MemoryDecision.ADD

    def _llm_make_decisions(self, facts: List[ExtractedFact], existing: Dict[str, Any]):
        """Use LLM for intelligent memory decisions."""
        existing_str = json.dumps(existing, indent=2)[:1000]
        new_facts_str = json.dumps([{"key": f.key, "value": f.value} for f in facts], indent=2)

        prompt = DECISION_PROMPT.format(
            existing_memories=existing_str,
            new_facts=new_facts_str
        )

        if hasattr(self.llm_agent, 'generate_json'):
            result = self.llm_agent.generate_json(prompt)
        elif hasattr(self.llm_agent, 'chat_silent'):
            raw = self.llm_agent.chat_silent(
                history=[{"role": "user", "content": prompt}],
                use_smart_routing=True
            )
            result = self._parse_json_array(raw)
        else:
            return

        if not result or not isinstance(result, list):
            return

        # Map decisions back to facts
        decision_map = {}
        for item in result:
            if isinstance(item, dict):
                decision_map[item.get("key", "")] = item.get("decision", "NOOP")

        for fact in facts:
            decision_str = decision_map.get(fact.key, "ADD")
            try:
                fact.decision = MemoryDecision(decision_str.upper())
            except ValueError:
                fact.decision = MemoryDecision.ADD

    # ─────────────────────────────────────────────
    # APPLY DECISIONS
    # ─────────────────────────────────────────────
    def _apply_add(self, fact: ExtractedFact):
        """Add a new fact to memory."""
        self.memory.learn_user_fact(fact.key, fact.value)

    def _apply_update(self, fact: ExtractedFact):
        """Update an existing fact in memory."""
        self.memory.learn_user_fact(fact.key, fact.value)
        logger.debug(f"Updated memory: {fact.key}: '{fact.existing_value}' → '{fact.value}'")

    def _apply_delete(self, fact: ExtractedFact):
        """Delete a fact from memory."""
        learned = self.memory.core_memory.get("learned_facts", {})
        if fact.key in learned:
            del learned[fact.key]
            self.memory.update_core_memory({"learned_facts": learned})
            logger.debug(f"Deleted memory: {fact.key}")

    # ─────────────────────────────────────────────
    # DISTILLATION
    # ─────────────────────────────────────────────
    def _should_distill(self) -> bool:
        """Check if memory distillation should run."""
        elapsed = time.time() - self._last_distillation
        return (
            elapsed > self._distillation_interval and
            self._stats["total_transactions"] > 0 and
            self._stats["total_transactions"] % self._distillation_threshold == 0
        )

    def _distill_memories(self):
        """
        Distillation: Compress recent episodic memories into semantic facts.
        This prevents memory bloat while preserving important information.
        """
        self._last_distillation = time.time()

        # Get recent recall memory
        try:
            recent = self.memory.get_recall_memory(limit=30)
            if not recent or len(recent) < 100:
                return

            # Use LLM to distill if available
            if self.llm_agent:
                distillation_prompt = f"""Analyze these recent conversations and extract the most important 
persistent facts about the user, their preferences, and their current projects.

Recent conversations:
{recent[:2000]}

Return a JSON object where keys are fact identifiers and values are the facts.
Only include truly persistent, important facts. Skip temporary or trivial details.
JSON:"""

                if hasattr(self.llm_agent, 'generate_json'):
                    distilled = self.llm_agent.generate_json(distillation_prompt)
                    if distilled and isinstance(distilled, dict):
                        for key, value in distilled.items():
                            self.memory.learn_user_fact(key, str(value))
                        log_info(f"[Memory] Distilled {len(distilled)} facts from episodic memory")

        except Exception as e:
            log_warning(f"Memory distillation failed: {e}")

    # ─────────────────────────────────────────────
    # UTILITIES
    # ─────────────────────────────────────────────
    def _parse_json_array(self, raw: str) -> Optional[list]:
        """Parse a JSON array from raw text."""
        import re
        if not raw:
            return None
        raw = raw.strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
        match = re.search(r'\[.*\]', raw, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
        return None

    def get_stats(self) -> Dict[str, Any]:
        """Get memory manager statistics."""
        return dict(self._stats)
