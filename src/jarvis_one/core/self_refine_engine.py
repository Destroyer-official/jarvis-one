"""
Self-Refine Engine (IRONMAN+ Phase 2)
Implements a Generate -> Critique -> Improve loop for high-quality outputs.
Uses local THINKER model for critiquing and local CODER/BRAIN for generation.
"""
from typing import Dict, Any, Tuple
from jarvis_one.agents.provider_registry import ProviderRegistry, ModelRole
from jarvis_one.core.errors import get_logger

logger = get_logger()

class SelfRefineEngine:
    def __init__(self, provider_registry: ProviderRegistry):
        self.registry = provider_registry
        self.max_iterations = 3

    def generate_with_refinement(self, prompt: str, target_role: ModelRole = ModelRole.BRAIN) -> Tuple[str, bool]:
        """
        Generate a response, then critique and refine it up to max_iterations.
        Returns the final refined string and a success boolean.
        """
        logger.info(f"[Self-Refine] Starting refinement loop for task: {prompt[:50]}...")
        
        # Initial Generation
        current_draft = self.registry.generate(
            target_role,
            [{"role": "user", "content": prompt}],
            temperature=0.7
        )
        
        for iteration in range(self.max_iterations):
            logger.info(f"[Self-Refine] Iteration {iteration+1}/{self.max_iterations}")
            
            # Critique phase using THINKER (DeepSeek-R1)
            critique_prompt = (
                f"You are a strict evaluator. Review the following response to the prompt: '{prompt}'.\n"
                f"Response to review:\n---\n{current_draft}\n---\n"
                f"Identify any logical errors, missing information, or code bugs. "
                f"If the response is perfect, reply ONLY with 'PASS'. "
                f"Otherwise, provide specific, actionable feedback on what needs to be fixed."
            )
            
            critique = self.registry.generate(
                ModelRole.THINKER,
                [{"role": "user", "content": critique_prompt}],
                temperature=0.2
            )
            
            if "PASS" in critique.strip().upper():
                logger.info("[Self-Refine] Critique passed!")
                return current_draft, True
                
            logger.info(f"[Self-Refine] Critique received: {critique[:100]}...")
            
            # Improvement phase using original target role
            improve_prompt = (
                f"Original Prompt: '{prompt}'\n"
                f"Your Previous Draft:\n{current_draft}\n\n"
                f"Critique Feedback:\n{critique}\n\n"
                f"Rewrite your draft to fix all the issues mentioned in the critique."
            )
            
            current_draft = self.registry.generate(
                target_role,
                [{"role": "user", "content": improve_prompt}],
                temperature=0.5
            )
            
        logger.warning("[Self-Refine] Max iterations reached without perfect PASS.")
        return current_draft, False
