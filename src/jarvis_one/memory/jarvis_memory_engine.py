"""
Unified Local Memory Engine
Coordinates Working, Episodic, Semantic, and Procedural memory stores.
Designed to run 100% locally and efficiently on low-end devices.
"""
from typing import Dict, List, Any
import time

from jarvis_one.memory.episodic_store import EpisodicStore
from jarvis_one.memory.semantic_store import SemanticStore
from jarvis_one.memory.procedural_store import ProceduralStore

class JarvisMemoryEngine:
    def __init__(self, persist_dir: str = "jarvis_memory"):
        self.persist_dir = persist_dir
        
        # 1. Working Memory (Short-term, RAM only)
        self.working_memory: List[Dict[str, str]] = []
        self.max_working_memory = 10  # keep last 10 turns
        
        # 2. Semantic Memory (Facts, user prefs)
        self.semantic = SemanticStore(f"{persist_dir}/semantic_memory.db")
        
        # 3. Episodic Memory (Past conversations, vector search)
        self.episodic = EpisodicStore(f"{persist_dir}/chroma_episodic")
        
        # 4. Procedural Memory (Skills, code patterns)
        self.procedural = ProceduralStore(f"{persist_dir}/chroma_procedural")

    def add_to_working_memory(self, role: str, content: str):
        """Add a turn to working memory."""
        self.working_memory.append({"role": role, "content": content})
        if len(self.working_memory) > self.max_working_memory:
            # Shift out oldest, save to episodic
            old_turn = self.working_memory.pop(0)
            # In a real system, we'd batch these or save full episodes
            pass

    def store_conversation_turn(self, user_input: str, response: str):
        """Store a full turn in episodic memory and update working memory."""
        self.add_to_working_memory("user", user_input)
        self.add_to_working_memory("assistant", response)
        
        episode_id = f"turn_{int(time.time())}"
        combined_text = f"User: {user_input}\nAssistant: {response}"
        
        # Store in episodic
        self.episodic.store_episode(episode_id, combined_text, {"timestamp": time.time()})
        
        # Note: Semantic extraction (Mem0 style) would happen here asynchronously
        # to avoid blocking the main execution thread on low-end devices.

    def get_context_window(self, query: str) -> str:
        """
        Builds the context window for the LLM using hybrid retrieval.
        """
        context_parts = []
        
        # 1. Semantic Facts (Core Identity & User Prefs)
        facts = self.semantic.get_facts()
        if facts:
            context_parts.append("=== CORE FACTS ===")
            fact_lines = [f"- {f['key']}: {f['value']}" for f in facts[:20]]
            context_parts.append("\n".join(fact_lines))
            
        # 2. Episodic Recall
        episodes = self.episodic.search_episodes(query, limit=3)
        if episodes:
            context_parts.append("\n=== RELEVANT PAST CONVERSATIONS ===")
            ep_lines = [f"- {ep['text']}" for ep in episodes if ep['distance'] < 1.0] # Threshold
            if ep_lines:
                context_parts.append("\n".join(ep_lines))
                
        # 3. Procedural Recall (if query seems technical)
        skills = self.procedural.search_skills(query, limit=2)
        if skills:
            context_parts.append("\n=== RELEVANT SKILLS ===")
            skill_lines = [f"- {s['name']}: {s['description']}\nCode:\n{s['code']}" for s in skills if s['distance'] < 1.0]
            if skill_lines:
                context_parts.append("\n\n".join(skill_lines))
                
        # 4. Working Memory (Recent context)
        if self.working_memory:
            context_parts.append("\n=== RECENT CONTEXT ===")
            wm_lines = [f"{m['role'].upper()}: {m['content']}" for m in self.working_memory]
            context_parts.append("\n".join(wm_lines))
            
        return "\n".join(context_parts)
