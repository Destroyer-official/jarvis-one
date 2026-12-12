"""
Step Verification System
Verifies step outputs for correctness using QA agents and Devil's Advocate testing.
"""

import asyncio
from typing import Dict, Any, List, Optional
from dataclasses import dataclass
from datetime import datetime


@dataclass
class VerificationResult:
    """Result of step verification."""
    passed: bool
    verified_by: str
    issues: List[str]
    confidence: float
    timestamp: datetime
    details: Optional[Dict[str, Any]] = None


class StepVerificationSystem:
    """
    Step verification system with QA Swarm.
    
    Verifies step outputs using:
    - QA agents for correctness checking
    - Devil's Advocate agents for adversarial testing
    - Parallel verification for comprehensive coverage
    """
    
    def __init__(self, agent_factory):
        """Initialize verification system."""
        self.agent_factory = agent_factory
        self.verification_history: Dict[str, List[VerificationResult]] = {}
    
    async def verify_step(self, step, output) -> VerificationResult:
        """
        Verify step output for correctness.
        
        Args:
            step: The step to verify
            output: The step output
            
        Returns:
            VerificationResult with verification details
        """
        # Create QA agent
        qa_agent = await self._create_qa_agent()
        
        try:
            # Verify output
            result = await self._verify_output(qa_agent, step, output)
            
            # Store verification history
            self._store_verification(step.id, result)
            
            return result
            
        finally:
            # Cleanup QA agent
            await self.agent_factory.destroy_agent(qa_agent.agent_id)
    
    async def run_qa_swarm(self, step, output) -> List[VerificationResult]:
        """
        Run parallel verification with multiple QA agents.
        
        Creates a swarm of Devil's Advocate agents that actively
        try to break or find flaws in the output.
        
        Args:
            step: The step to verify
            output: The step output
            
        Returns:
            List of VerificationResults from all agents
        """
        # Spawn multiple Devil's Advocate agents
        num_agents = 3
        agents = await asyncio.gather(*[
            self.create_devils_advocate_agent(f"Adversarial Tester {i}")
            for i in range(num_agents)
        ])
        
        try:
            # Run parallel verification
            results = await asyncio.gather(*[
                self._adversarial_test(agent, output)
                for agent in agents
            ])
            
            # Store all results
            for result in results:
                self._store_verification(step.id, result)
            
            return results
            
        finally:
            # Cleanup all agents
            await asyncio.gather(*[
                self.agent_factory.destroy_agent(agent.agent_id)
                for agent in agents
            ])
    
    async def create_devils_advocate_agent(self, name: str):
        """
        Create Devil's Advocate agent.
        
        These agents actively try to break outputs and find flaws.
        
        Args:
            name: Agent name
            
        Returns:
            Devil's Advocate agent
        """
        from jarvis_one.core.models import TaskType
        
        return await self.agent_factory.create_agent(
            role=f"Devil's Advocate - {name}",
            task_type=TaskType.ADVERSARIAL_TESTING,
            capabilities=[
                "adversarial_testing",
                "security_analysis",
                "edge_case_testing",
                "flaw_detection"
            ]
        )
    
    # Helper methods
    
    async def _create_qa_agent(self):
        """Create QA agent."""
        from jarvis_one.core.models import TaskType
        
        return await self.agent_factory.create_agent(
            role="Quality Assurance Specialist",
            task_type=TaskType.VERIFICATION,
            capabilities=["testing", "validation", "error_detection"]
        )
    
    async def _verify_output(self, agent, step, output) -> VerificationResult:
        """Verify output using QA agent."""
        # In real implementation, this would call the agent's LLM
        # For now, perform basic verification
        
        issues = []
        
        # Check if output exists
        if not output or not output.result:
            issues.append("Output is empty or missing")
        
        # Check if output matches expected format
        if hasattr(step, 'expected_output') and step.expected_output:
            if str(output.result) != str(step.expected_output):
                issues.append(f"Output mismatch: expected {step.expected_output}, got {output.result}")
        
        # Check for errors in output
        if hasattr(output, 'error') and output.error:
            issues.append(f"Output contains error: {output.error}")
        
        passed = len(issues) == 0
        
        return VerificationResult(
            passed=passed,
            verified_by=agent.agent_id,
            issues=issues,
            confidence=0.9 if passed else 0.5,
            timestamp=datetime.now(),
            details={
                'step_id': step.id,
                'output': str(output.result) if output else None
            }
        )
    
    async def _adversarial_test(self, agent, output) -> VerificationResult:
        """
        Perform adversarial testing.
        
        Devil's Advocate agent tries to break the output.
        """
        # In real implementation, this would call the agent's LLM
        # For now, perform basic adversarial checks
        
        issues = []
        
        # Check for common vulnerabilities
        if hasattr(output, 'code') and output.code:
            code = output.code
            
            # Check for unsafe operations
            unsafe_patterns = ['eval(', 'exec(', 'os.system(', '__import__']
            for pattern in unsafe_patterns:
                if pattern in code:
                    issues.append(f"Potentially unsafe operation: {pattern}")
            
            # Check for missing error handling
            if 'try:' not in code and 'except' not in code:
                issues.append("Missing error handling")
        
        # Check for edge cases
        if hasattr(output, 'result'):
            result = output.result
            
            # Check for None/null handling
            if result is None:
                issues.append("Result is None - may not handle null cases")
            
            # Check for empty collections
            if isinstance(result, (list, dict)) and len(result) == 0:
                issues.append("Result is empty - may not handle empty cases")
        
        passed = len(issues) == 0
        
        return VerificationResult(
            passed=passed,
            verified_by=agent.agent_id,
            issues=issues,
            confidence=0.8 if passed else 0.6,
            timestamp=datetime.now(),
            details={
                'test_type': 'adversarial',
                'agent': agent.role
            }
        )
    
    def _store_verification(self, step_id: str, result: VerificationResult):
        """Store verification result in history."""
        if step_id not in self.verification_history:
            self.verification_history[step_id] = []
        self.verification_history[step_id].append(result)
    
    def get_verification_history(self, step_id: str) -> List[VerificationResult]:
        """Get verification history for a step."""
        return self.verification_history.get(step_id, [])
    
    def get_verification_stats(self) -> Dict[str, Any]:
        """Get verification statistics."""
        total_verifications = sum(
            len(results) for results in self.verification_history.values()
        )
        
        passed_verifications = sum(
            sum(1 for r in results if r.passed)
            for results in self.verification_history.values()
        )
        
        return {
            'total_verifications': total_verifications,
            'passed': passed_verifications,
            'failed': total_verifications - passed_verifications,
            'pass_rate': (passed_verifications / total_verifications * 100) 
                        if total_verifications > 0 else 0
        }
