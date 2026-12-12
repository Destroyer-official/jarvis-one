"""
Continuous Learner v1.0 — IRONMAN+ Phase 5
Connects the Reflection Engine with the Procedural Store.
Automates the process of saving learned skills and anti-patterns to long-term memory.
"""

from typing import Dict, Any
from jarvis_one.core.reflection_engine import ReflectionEngine
from jarvis_one.memory.procedural_store import ProceduralStore
from jarvis_one.core.errors import get_logger

logger = get_logger()

class ContinuousLearner:
    def __init__(self, reflection_engine: ReflectionEngine, procedural_store: ProceduralStore):
        self.reflection = reflection_engine
        self.store = procedural_store
        
    def process_execution(self, goal: str, success: bool, output: str, trace: Dict[str, Any]) -> bool:
        """
        Process an execution trace, run reflection, and store insights.
        Returns True if a new insight was successfully stored.
        """
        if success:
            logger.info("[Learner] Processing successful execution...")
            insight = self.reflection.reflect_on_success(goal, trace)
            if insight and "skill_name" in insight and "pattern" in insight:
                # Convert the "pattern" (instructions) into a stored skill
                name = insight["skill_name"]
                desc = insight.get("description", f"Skill learned from solving: {goal}")
                pattern = insight["pattern"]
                
                success = self.store.store_skill(name, desc, pattern)
                if success:
                    logger.info(f"[Learner] Automatically learned and stored new skill: {name}")
                    return True
        else:
            logger.info("[Learner] Processing failed execution...")
            insight = self.reflection.reflect_on_failure(goal, output, trace)
            if insight and "anti_pattern" in insight and "correction_strategy" in insight:
                anti_pattern = insight["anti_pattern"]
                correction = insight["correction_strategy"]
                
                # Store the failure pattern to avoid it in the future
                # The procedural store needs a method to store anti-patterns, 
                # or we just store it as a "negative" skill.
                success = self.store.store_anti_pattern(goal, anti_pattern, correction)
                if success:
                    logger.info("[Learner] Automatically learned and stored new anti-pattern.")
                    return True
                    
        return False
