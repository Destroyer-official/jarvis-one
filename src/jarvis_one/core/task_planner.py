"""
Task Planner v1.0 — IRONMAN+ Phase 4
Hierarchical Task Network (HTN) Planner.
Decomposes complex goals into sequential sub-tasks mapped to specific agent personas.
"""

from typing import Dict, Any, List
import json
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.core.errors import get_logger

logger = get_logger()

class TaskPlanner:
    def __init__(self, brain: LLMAgent):
        self.brain = brain
        
    def generate_plan(self, goal: str, context: str = "") -> List[Dict[str, Any]]:
        """
        Decomposes a goal into a list of executable sub-tasks.
        Uses the 'thinker' persona for high-level reasoning.
        """
        logger.info(f"[Planner] Generating plan for goal: {goal[:50]}...")
        
        prompt = (
            "You are a master task planner. Break down the user's GOAL into a sequential list of Sub-Tasks.\n"
            "Each Sub-Task must be assigned an 'agent_persona' based on what needs to be done.\n\n"
            "Available Personas:\n"
            "- friend (simple chat, synthesis, formatting)\n"
            "- brain (tool calling, research, planning)\n"
            "- thinker (deep reasoning, math, logic)\n"
            "- coder (writing code, debugging, analyzing files)\n\n"
            "Format your response strictly as a JSON array of objects:\n"
            "[\n"
            "  {\n"
            "    \"id\": 1,\n"
            "    \"description\": \"Detailed description of what to do\",\n"
            "    \"agent_persona\": \"coder\"\n"
            "  }\n"
            "]\n\n"
            f"GOAL: {goal}\n"
            f"CONTEXT: {context}"
        )
        
        old_role = self.brain.current_role
        self.brain.load("thinker")
        
        try:
            raw_response = self.brain.chat_silent(
                [{"role": "user", "content": prompt}], 
                use_smart_routing=True
            ).strip()
            
            plan = self._extract_json_array(raw_response)
            
            if not plan:
                logger.warning("[Planner] Failed to generate JSON plan. Falling back to single task.")
                return [{"id": 1, "description": goal, "agent_persona": "brain"}]
                
            logger.info(f"[Planner] Generated {len(plan)} sub-tasks.")
            return plan
            
        except Exception as e:
            logger.error(f"[Planner] Error generating plan: {e}")
            return [{"id": 1, "description": goal, "agent_persona": "brain"}]
        finally:
            self.brain.load(old_role)

    def _extract_json_array(self, raw: str) -> List[Dict[str, Any]]:
        """Safely extract a JSON array from LLM text."""
        import re
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r'\[.*\]', raw.strip(), re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except Exception:
                    pass
        return []
