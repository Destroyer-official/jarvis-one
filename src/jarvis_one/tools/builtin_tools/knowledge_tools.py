"""
Knowledge & Memory Tools — IRONMAN+ Production Suite
4 production tools for autonomous memory manipulation.
Allows JARVIS to directly query and modify its own memory systems.
"""
import json
from typing import Optional
from jarvis_one.tools.tool_registry import jarvis_tool, ToolSafety


@jarvis_tool(category="knowledge", safety=ToolSafety.SAFE)
def search_memory(query: str, memory_type: str = "all") -> str:
    """Search JARVIS's memory for relevant information.
    query: What to search for
    memory_type: Type of memory to search: 'facts', 'episodes', 'skills', 'graph', 'all'
    """
    try:
        results = []

        if memory_type in ("facts", "all"):
            try:
                from jarvis_one.memory.memory_decision_engine import MemoryDecisionEngine
                engine = MemoryDecisionEngine()
                facts = engine.search_facts(query, limit=5)
                if facts:
                    results.append("=== Facts ===")
                    for f in facts:
                        results.append(f"  [{f['category']}] {f['key']}: {f['value']}")
            except Exception:
                pass

        if memory_type in ("episodes", "all"):
            try:
                from jarvis_one.memory.episodic_store import EpisodicStore
                store = EpisodicStore()
                episodes = store.search_episodes(query, limit=3)
                if episodes:
                    results.append("=== Episodes ===")
                    for ep in episodes:
                        results.append(f"  {ep['text'][:150]}")
            except Exception:
                pass

        if memory_type in ("skills", "all"):
            try:
                from jarvis_one.memory.procedural_store import ProceduralStore
                store = ProceduralStore()
                skills = store.search_skills(query, limit=3)
                if skills:
                    results.append("=== Skills ===")
                    for s in skills:
                        results.append(f"  {s['name']} (win_rate={s['win_rate']}): {s['description'][:100]}")
            except Exception:
                pass

        return "\n".join(results) if results else "No relevant memories found."
    except Exception as e:
        return f"Error searching memory: {e}"


@jarvis_tool(category="knowledge", safety=ToolSafety.CAUTION)
def store_fact(key: str, value: str, category: str = "general") -> str:
    """Store a fact in JARVIS's long-term memory.
    key: Short identifier for the fact (e.g. 'user_name', 'project_language')
    value: The fact content
    category: Category: user_preference, project_info, technical, personal, general
    """
    try:
        from jarvis_one.memory.memory_decision_engine import MemoryDecisionEngine, ExtractedFact
        engine = MemoryDecisionEngine()
        fact = ExtractedFact(key=key, value=value, category=category, confidence=1.0)
        results = engine.decide_and_apply([fact])
        action = "Added" if results.get("ADD", 0) > 0 else "Updated"
        return f"{action} fact: [{category}] {key} = {value}"
    except Exception as e:
        return f"Error storing fact: {e}"


@jarvis_tool(category="knowledge", safety=ToolSafety.CAUTION)
def store_skill(name: str, description: str, code: str) -> str:
    """Store a successful skill/code pattern for future reuse.
    name: Unique name for the skill
    description: What the skill does (used for semantic search)
    code: The code or procedure to store
    """
    try:
        from jarvis_one.memory.procedural_store import ProceduralStore
        store = ProceduralStore()
        success = store.store_skill(name, description, code)
        if success:
            return f"Stored skill: {name}"
        return f"Failed to store skill (embedder may not be available)"
    except Exception as e:
        return f"Error storing skill: {e}"


@jarvis_tool(category="knowledge", safety=ToolSafety.SAFE)
def get_memory_stats() -> str:
    """Get statistics about JARVIS's memory systems."""
    try:
        stats = {}
        try:
            from jarvis_one.memory.memory_decision_engine import MemoryDecisionEngine
            engine = MemoryDecisionEngine()
            stats["fact_store"] = engine.get_stats()
        except Exception:
            stats["fact_store"] = "unavailable"

        try:
            from jarvis_one.memory.procedural_store import ProceduralStore
            store = ProceduralStore()
            stats["procedural"] = store.get_stats()
        except Exception:
            stats["procedural"] = "unavailable"

        try:
            from jarvis_one.memory.episodic_store import EpisodicStore
            store = EpisodicStore()
            stats["episodic"] = store.get_stats()
        except Exception:
            stats["episodic"] = "unavailable"

        lines = ["=== Memory Statistics ==="]
        for system, data in stats.items():
            lines.append(f"\n[{system}]")
            if isinstance(data, dict):
                for k, v in data.items():
                    lines.append(f"  {k}: {v}")
            else:
                lines.append(f"  Status: {data}")
        return "\n".join(lines)
    except Exception as e:
        return f"Error getting memory stats: {e}"
