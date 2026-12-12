"""
Recursive LLM Task Decomposer for JARVIS

Creates extremely massive, deeply nested execution graphs by using
recursive LLM Phase-to-Step explosion to construct up to 200 item workloads.
"""

import uuid
import json
from typing import List, Dict, Any, Optional

from jarvis_one.core.errors import get_logger, log_info, log_error, log_warning
from jarvis_one.agents.goal_manager import SubTask, Goal

class LLMTaskDecomposer:
    """
    Dynamically breaks down massive goals into hundreds of steps using an LLM.
    Uses Phase-based recursion to bypass context limits.
    """
    
    def __init__(self):
        self.logger = get_logger()
        self.llm = None
        
    def _initialize_llm(self):
        """Lazy load the LLM Agent to avoid massive memory spikes until needed."""
        if not self.llm:
            try:
                from jarvis_one.agents.llm_agent import LLMAgent
                self.llm = LLMAgent()
                # Load generic orchestrator role, fallback to anything mapped
                self.llm.load("orchestrator")
            except Exception as e:
                log_error(e, context={"action": "llm_initialization"})
            
    def decompose(self, goal: Goal) -> List[SubTask]:
        """Explodes a complex Goal into up to 200 individual sub-tasks."""
        self._initialize_llm()
        log_info(f"Initiating Recursive Macro-Decomposition for Goal: {goal.description}")
        
        # Fallback if no LLM
        if not getattr(self.llm, "model", None):
            log_warning("LLM offline. Falling back to generic monolithic step.")
            return [SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description=f"Execute: {goal.description}",
                action_type="generic_execute",
                parameters={"objective": goal.description},
                priority=goal.priority
            )]
        
        # Phase 1: High Level Strategy Mapping
        phases = self._extract_phases(goal.description)
        if not phases:
            log_warning("Failed to extract phases. Falling back to single phase mode.")
            phases = ["Execute complex requirements sequentially."]
            
        final_subtasks = []
        phase_dependencies = []
        
        for idx, phase in enumerate(phases):
            log_info(f"Expanding Matrix Phase {idx+1}/{len(phases)}: {phase}")
            steps = self._extract_atomic_steps(goal.description, phase)
            
            prev_step_id = None
            
            for step_dict in steps:
                step_id = f"st_{uuid.uuid4().hex[:8]}"
                
                deps = []
                # Make strictly sequential inside the phase to emulate LLM reasoning context securely
                if prev_step_id:
                    deps.append(prev_step_id)
                elif phase_dependencies:
                    # Phase 2 starts after Phase 1 finishes completely
                    deps.append(phase_dependencies[-1])
                    
                subtask = SubTask(
                    subtask_id=step_id,
                    goal_id=goal.goal_id,
                    description=step_dict.get("description", "Execute objective step"),
                    action_type=step_dict.get("action_type", "autonomous_execution"),
                    parameters=step_dict.get("parameters", {}),
                    priority=goal.priority,
                    dependencies=deps
                )
                
                final_subtasks.append(subtask)
                prev_step_id = step_id
                
            # Cap the phase dependency logic to ensure next phase waits for the last item of this phase
            if prev_step_id:
                phase_dependencies.append(prev_step_id)
                
        log_info(f"Successfully decomposed Goal {goal.goal_id} into {len(final_subtasks)} isolated computational steps.")
        return final_subtasks
        
    def _extract_phases(self, goal_description: str) -> List[str]:
        prompt = f"""
You are the JARVIS core orchestrator.
Your task is to break down the following massive objective into 5 to 15 highly distinct, sequential phases.
Do not write the granular code steps yet; just map out the broad milestones.

GOAL: {goal_description}

Return ONLY a perfectly formatted JSON array of strings, where each string is a Phase description.
Example format:
[
  "Phase 1: Deep Research and Documentation",
  "Phase 2: Environment Provisioning",
  "Phase 3: Core Framework Construction"
]
"""
        response = self.llm.generate(prompt)
        try:
            # Clean possible markdown formatting
            cleaned = response.strip()
            if cleaned.startswith("```json"): cleaned = cleaned[7:]
            elif cleaned.startswith("```"): cleaned = cleaned[3:]
            if cleaned.endswith("```"): cleaned = cleaned[:-3]
            
            phases = json.loads(cleaned.strip())
            if isinstance(phases, list):
                return phases
            return []
        except Exception:
            return []

    def _extract_atomic_steps(self, goal_desc: str, phase_desc: str) -> List[Dict]:
        prompt = f"""
You are the execution intelligence of JARVIS.
Overall Objective: {goal_desc}
Phase You Must Process Now: {phase_desc}

Break this single Phase down into extremely granular, atomic steps. Generate between 5 and 20 steps.
Assign an 'action_type' string that represents the nature of the task. For code use "execute_python", for research use "system_research", for system modifications use "modify_system".

Return ONLY a JSON array of objects. Example:
[
  {{
    "description": "Establish base imports and classes",
    "action_type": "execute_python", 
    "parameters": {{"details": "build the file structure"}}
  }}
]
"""
        response = self.llm.generate(prompt)
        try:
            cleaned = response.strip()
            if cleaned.startswith("```json"): cleaned = cleaned[7:]
            elif cleaned.startswith("```"): cleaned = cleaned[3:]
            if cleaned.endswith("```"): cleaned = cleaned[:-3]
            
            steps = json.loads(cleaned.strip())
            if isinstance(steps, list):
                return steps
            return []
        except Exception:
            return [{"description": phase_desc, "action_type": "autonomous_fallback", "parameters": {}}]
