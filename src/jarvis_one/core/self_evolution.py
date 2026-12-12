"""
Self-Evolution System v2.0 — IRONMAN+ Phase 5
Integrates ReflectionEngine, ContinuousLearner, and CapabilityForge into a unified 
autonomous improvement pipeline.
"""

from typing import Dict, Any, List, Optional
import time

from jarvis_one.core.reflection_engine import ReflectionEngine
from jarvis_one.core.continuous_learner import ContinuousLearner
from jarvis_one.core.capability_forge import CapabilityForge
from jarvis_one.memory.unified_memory import UnifiedMemory
from jarvis_one.tools.tool_registry import ToolRegistry
from jarvis_one.core.errors import get_logger

logger = get_logger()

class SelfEvolutionSystem:
    """
    Coordinates JARVIS's ability to learn from past executions and invent new tools dynamically.
    Replaces the massive v1 monolith with a delegated component architecture.
    """
    
    def __init__(
        self, 
        reflection_engine: ReflectionEngine,
        continuous_learner: ContinuousLearner,
        capability_forge: CapabilityForge,
        memory: UnifiedMemory,
        tool_registry: ToolRegistry
    ):
        self.reflection = reflection_engine
        self.learner = continuous_learner
        self.forge = capability_forge
        self.memory = memory
        self.tools = tool_registry
        
    def process_execution_trace(self, goal: str, success: bool, output: str, trace: Dict[str, Any]) -> bool:
        """
        Post-execution hook: Triggered after every AgenticLoop run.
        Allows the system to reflect on what it did and learn skills/anti-patterns.
        """
        logger.info(f"[Evolution] Processing trace for goal: {goal[:50]}...")
        try:
            return self.learner.process_execution(goal, success, output, trace)
        except Exception as e:
            logger.error(f"[Evolution] Error processing trace: {e}")
            return False

    def autonomously_forge_capability(self, missing_capability_desc: str, context: str = "") -> bool:
        """
        When JARVIS realizes it lacks a specific tool to accomplish a goal, 
        this pipeline is triggered to invent it dynamically.
        """
        logger.info(f"[Evolution] Attempting to forge capability: {missing_capability_desc[:50]}...")
        
        # 1. First, check procedural memory to see if we already learned how to build this
        past_skills = self.memory.procedural.search_skills(missing_capability_desc, limit=1)
        if past_skills and past_skills[0].get("win_rate", 0) > 0.7:
            logger.info(f"[Evolution] Found existing highly-rated skill in procedural memory: {past_skills[0]['name']}")
            # We could technically inject this code, but if it's a tool, we prefer the forge
            
        # 2. Forge the tool using the Sandbox
        tool_name = f"auto_tool_{int(time.time())}"
        result = self.forge.forge_and_register(missing_capability_desc, tool_name, self.tools)
        
        if result["success"]:
            logger.info(f"[Evolution] Successfully forged and registered new capability: {tool_name}")
            # Record the success of this forging operation in procedural memory
            self.memory.procedural.store_skill(
                skill_name=f"forge_{tool_name}",
                description=f"Generated tool for: {missing_capability_desc}",
                code=result.get("path", "")
            )
            return True
        else:
            logger.error(f"[Evolution] Failed to forge capability: {result.get('error')}")
            # Store the anti-pattern
            self.memory.procedural.store_anti_pattern(
                task_description=f"Forge tool: {missing_capability_desc}",
                failed_approach="CapabilityForge dynamic synthesis",
                failure_reason=result.get("error", "Unknown sandbox failure")
            )
            return False
            
    def get_evolution_stats(self) -> Dict[str, Any]:
        """Returns statistics on how much the system has evolved."""
        proc_stats = self.memory.procedural.get_stats()
        return {
            "learned_skills": proc_stats.get("total_skills", 0),
            "learned_anti_patterns": proc_stats.get("total_anti_patterns", 0),
            "top_skills": proc_stats.get("top_skills", [])
        }
