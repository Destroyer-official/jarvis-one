"""
Memory Consolidator
Runs periodic background tasks to summarize recent conversations,
extract user preferences, and update Core/Archival memory.
"""

import time
import threading
from typing import List, Dict
from jarvis_one.memory.unified_memory import UnifiedMemory
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.core.errors import get_logger

logger = get_logger()

class MemoryConsolidator:
    def __init__(self, memory: UnifiedMemory, llm_agent: LLMAgent, interval_seconds: int = 300):
        self.memory = memory
        self.llm_agent = llm_agent
        self.interval = interval_seconds
        self.running = False
        self._thread = None
        
        # Keep track of the last processed ID in SQLite so we don't re-summarize
        self.last_processed_id = 0

    def start(self):
        """Starts the background consolidation loop."""
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._consolidation_loop, daemon=True)
        self._thread.start()
        logger.info("Memory Consolidator started.")

    def stop(self):
        """Stops the background consolidation loop."""
        self.running = False
        if self._thread:
            self._thread.join(timeout=2.0)
            logger.info("Memory Consolidator stopped.")

    def _consolidation_loop(self):
        while self.running:
            time.sleep(self.interval)
            try:
                self.consolidate_memories()
            except Exception as e:
                logger.error(f"Error in memory consolidation loop: {e}")

    def consolidate_memories(self):
        """
        Reads recent unstructured turns, extracts core directives or preferences,
        and updates Core Memory or Long-Term Archival.
        """
        if not self.memory.conn:
            return
            
        cursor = self.memory.conn.cursor()
        
        # Fetch unprocessed turns
        cursor.execute("SELECT id, role, content FROM recent_turns WHERE id > ? ORDER BY id ASC", (self.last_processed_id,))
        rows = cursor.fetchall()
        
        if not rows:
            return  # Nothing new to process
            
        new_last_id = rows[-1][0]
        history_text = "\n".join([f"{r[1].upper()}: {r[2]}" for r in rows])
        
        # 1. Extract Preferences
        prompt = f"""
Analyze the following recent conversation. 
If the user explicitly stated a preference, rule, or constraint about how you should behave, extract it.
If not, reply with "NONE".
If a preference is found, output it clearly as a single sentence.

Conversation:
{history_text}
"""
        # Load thinker to process this silently via provider
        old_role = self.llm_agent.current_role
        self.llm_agent.load("thinker")
        
        extraction = self.llm_agent.chat_silent(
            history=[{"role": "user", "content": prompt}],
            use_smart_routing=True
        ).strip()
        
        if extraction and "NONE" not in extraction.upper() and len(extraction) > 10:
            logger.info(f"Consolidator extracted new core directive: {extraction}")
            # Update Core Memory
            current_directives = self.memory.core_memory.get("active_directives", [])
            if extraction not in current_directives:
                current_directives.append(extraction)
                self.memory.update_core_memory({"active_directives": current_directives})
                
        # 2. Promote to Archival
        # Optionally, we can summarize chunks of 20 messages and store the summary in Archival.
        # But for now, we just update the tracking ID
        self.last_processed_id = new_last_id
        
        # Restore old role if necessary
        if old_role and old_role != "thinker":
            self.llm_agent.load(old_role)
