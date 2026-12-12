"""
Reflection Engine v1.0 — IRONMAN+ Phase 5
Analyzes task execution trajectories to extract reusable insights, 
identify failure patterns, and generate improvement strategies.
"""

from typing import Dict, Any, List, Optional
import json

from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.core.errors import get_logger

logger = get_logger()

class ReflectionEngine:
    def __init__(self, brain: LLMAgent):
        self.brain = brain
        
    def reflect_on_success(self, goal: str, execution_trace: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Analyze a successful execution to extract reusable patterns/skills.
        Returns a dictionary with 'skill_name', 'description', and 'pattern'.
        """
        logger.info(f"[Reflection] Analyzing successful execution for goal: {goal[:50]}...")
        
        prompt = (
            "Analyze the following successful execution trace. Your goal is to extract a highly reusable "
            "pattern or 'skill' that the agent can use in the future to solve similar tasks more efficiently.\n\n"
            "Format your response as a JSON object:\n"
            "{\n"
            "  \"skill_name\": \"Brief, descriptive name (e.g. search_and_summarize)\",\n"
            "  \"description\": \"What this skill does and when to use it\",\n"
            "  \"pattern\": \"Step-by-step generic instructions on how to execute this skill\"\n"
            "}\n\n"
            f"GOAL: {goal}\n"
            f"TRACE: {json.dumps(execution_trace)[:2000]}..." # Truncate to save context
        )
        
        return self._run_reflection(prompt)

    def reflect_on_failure(self, goal: str, error: str, execution_trace: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Analyze a failed execution to identify the root cause and generate a fix/strategy.
        Returns a dictionary with 'root_cause', 'anti_pattern', and 'correction_strategy'.
        """
        logger.info(f"[Reflection] Analyzing failed execution for goal: {goal[:50]}...")
        
        prompt = (
            "Analyze the following failed execution trace. Identify exactly what went wrong and "
            "formulate a strategy to avoid this failure in the future.\n\n"
            "Format your response as a JSON object:\n"
            "{\n"
            "  \"root_cause\": \"Brief explanation of the exact failure point\",\n"
            "  \"anti_pattern\": \"The specific action or assumption that led to failure\",\n"
            "  \"correction_strategy\": \"How the agent should approach this differently next time\"\n"
            "}\n\n"
            f"GOAL: {goal}\n"
            f"ERROR: {error}\n"
            f"TRACE: {json.dumps(execution_trace)[:2000]}..." # Truncate to save context
        )
        
        return self._run_reflection(prompt)
        
    def _run_reflection(self, prompt: str) -> Optional[Dict[str, Any]]:
        old_role = self.brain.current_role
        self.brain.load("thinker")
        
        try:
            raw_response = self.brain.chat_silent(
                [{"role": "user", "content": prompt}], 
                use_smart_routing=True
            ).strip()
            
            # Extract JSON
            import re
            match = re.search(r'\{.*\}', raw_response, re.DOTALL)
            if match:
                return json.loads(match.group(0))
            return None
            
        except Exception as e:
            logger.error(f"[Reflection] Error during reflection: {e}")
            return None
        finally:
            self.brain.load(old_role)
