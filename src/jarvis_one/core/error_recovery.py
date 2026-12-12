"""
Error Recovery System
Automatically detects, analyzes, and fixes errors during workflow execution.
"""

import asyncio
from typing import Dict, Any, List, Optional
from dataclasses import dataclass
from datetime import datetime


@dataclass
class ErrorAnalysis:
    """Analysis of an error."""
    error_type: str
    root_cause: str
    fix_steps: List[str]
    confidence: float
    timestamp: datetime


@dataclass
class FixResult:
    """Result of applying a fix."""
    success: bool
    fixed_code: Optional[str]
    output: str
    attempts: int
    error: Optional[str] = None


class ErrorRecoverySystem:
    """
    Automatic error recovery system.
    
    Analyzes failures and generates fixes automatically through
    an execution traceback loop.
    """
    
    def __init__(self, agent_factory, docker_sandbox):
        """Initialize error recovery system."""
        self.agent_factory = agent_factory
        self.docker_sandbox = docker_sandbox
        self.fix_history: Dict[str, List[Dict]] = {}
        
    async def analyze_and_fix(self, step, error) -> FixResult:
        """
        Analyze error and generate fix.
        
        Args:
            step: The step that failed
            error: The execution error
            
        Returns:
            FixResult with fix details
        """
        # Create Error Analysis agent
        error_agent = await self._create_error_analyst()
        
        try:
            # Analyze the error
            analysis = await self._analyze_error(error_agent, step, error)
            
            # Generate fix instructions
            fix_instructions = await self._generate_fix_instructions(
                error_agent, analysis
            )
            
            # Apply the fix
            fix_result = await self.apply_fix(step, fix_instructions)
            
            # Store fix history
            self._store_fix_history(step.id, {
                'error': str(error),
                'analysis': analysis,
                'fix': fix_instructions,
                'result': fix_result,
                'timestamp': datetime.now()
            })
            
            return fix_result
            
        finally:
            # Cleanup error agent
            await self.agent_factory.destroy_agent(error_agent.agent_id)
    
    async def apply_fix(self, step, instructions) -> FixResult:
        """
        Apply fix and re-execute step.
        
        Args:
            step: The step to fix
            instructions: Fix instructions
            
        Returns:
            FixResult with execution details
        """
        # Create Coder agent to implement fix
        coder = await self._create_coder_agent()
        
        try:
            # Generate fixed code
            fixed_code = await self._implement_fix(
                coder, step.code, instructions
            )
            
            # Test in sandbox
            result = await self.docker_sandbox.execute(fixed_code)
            
            return FixResult(
                success=result.exit_code == 0,
                fixed_code=fixed_code,
                output=result.output,
                attempts=1,
                error=result.error if result.exit_code != 0 else None
            )
            
        finally:
            # Cleanup coder agent
            await self.agent_factory.destroy_agent(coder.agent_id)
    
    async def execution_traceback_loop(
        self, 
        step, 
        max_attempts: int = 10
    ) -> FixResult:
        """
        Run execution loop until success or max attempts.
        
        This is the core error recovery loop:
        1. Execute code in sandbox
        2. If fails, analyze error
        3. Generate fix
        4. Apply fix
        5. Repeat until success or max attempts
        
        Args:
            step: The step to execute
            max_attempts: Maximum fix attempts
            
        Returns:
            FixResult with final status
        """
        attempt = 0
        current_code = step.code
        
        while attempt < max_attempts:
            # Execute in sandbox
            result = await self.docker_sandbox.execute(current_code)
            
            # Check if successful
            if result.exit_code == 0:
                return FixResult(
                    success=True,
                    fixed_code=current_code,
                    output=result.output,
                    attempts=attempt + 1
                )
            
            # Analyze and fix error
            error = self._create_execution_error(result)
            fix_result = await self.analyze_and_fix(step, error)
            
            if not fix_result.success:
                attempt += 1
                continue
            
            # Update code with fix
            current_code = fix_result.fixed_code
            attempt += 1
        
        # Max attempts exceeded
        return FixResult(
            success=False,
            fixed_code=current_code,
            output="Max fix attempts exceeded",
            attempts=max_attempts,
            error="Could not fix error after maximum attempts"
        )
    
    async def handle_verification_failure(self, step, verification_result):
        """
        Handle failed verification by triggering error recovery.
        
        Args:
            step: The step that failed verification
            verification_result: The verification result
            
        Returns:
            Recovery result
        """
        # Create synthetic error from verification failure
        error = self._create_verification_error(verification_result)
        
        # Trigger error recovery
        return await self.analyze_and_fix(step, error)
    
    # Helper methods
    
    async def _create_error_analyst(self):
        """Create Error Analysis agent."""
        from jarvis_one.core.models import TaskType
        
        return await self.agent_factory.create_agent(
            role="Error Analysis Specialist",
            task_type=TaskType.ERROR_ANALYSIS,
            capabilities=["debugging", "error_analysis", "root_cause_analysis"]
        )
    
    async def _create_coder_agent(self):
        """Create Coder agent."""
        from jarvis_one.core.models import TaskType
        
        return await self.agent_factory.create_agent(
            role="Code Fixer",
            task_type=TaskType.CODE_GENERATION,
            capabilities=["coding", "debugging", "refactoring"]
        )
    
    async def _analyze_error(self, agent, step, error) -> ErrorAnalysis:
        """Analyze error using Error Analysis agent."""
        # In real implementation, this would call the agent's LLM
        # For now, return structured analysis
        
        error_type = type(error).__name__ if hasattr(error, '__name__') else str(type(error))
        
        return ErrorAnalysis(
            error_type=error_type,
            root_cause=f"Error in step {step.id}: {str(error)}",
            fix_steps=[
                "Identify the error location",
                "Understand the root cause",
                "Generate corrected code",
                "Test the fix"
            ],
            confidence=0.8,
            timestamp=datetime.now()
        )
    
    async def _generate_fix_instructions(self, agent, analysis) -> Dict[str, Any]:
        """Generate fix instructions from analysis."""
        return {
            'error_type': analysis.error_type,
            'root_cause': analysis.root_cause,
            'fix_steps': analysis.fix_steps,
            'approach': 'Rewrite the problematic code section'
        }
    
    async def _implement_fix(self, agent, original_code, instructions) -> str:
        """Implement fix using Coder agent."""
        # In real implementation, this would call the agent's LLM
        # For now, return modified code with error handling
        
        # Add basic error handling
        fixed_code = f"""
try:
{self._indent_code(original_code, 4)}
except Exception as e:
    print(f"Error: {{e}}")
    raise
"""
        return fixed_code
    
    def _indent_code(self, code: str, spaces: int) -> str:
        """Indent code by specified spaces."""
        indent = " " * spaces
        return "\n".join(indent + line for line in code.split("\n"))
    
    def _create_execution_error(self, result):
        """Create execution error from sandbox result."""
        from jarvis_one.core.models import ExecutionError
        
        return ExecutionError(
            step_id="unknown",
            error_type="ExecutionError",
            message=result.error or "Execution failed",
            traceback=result.output
        )
    
    def _create_verification_error(self, verification_result):
        """Create error from verification failure."""
        from jarvis_one.core.models import ExecutionError
        
        return ExecutionError(
            step_id="unknown",
            error_type="VerificationError",
            message="Verification failed",
            traceback=str(verification_result.issues)
        )
    
    def _store_fix_history(self, step_id: str, fix_data: Dict):
        """Store fix history for learning."""
        if step_id not in self.fix_history:
            self.fix_history[step_id] = []
        self.fix_history[step_id].append(fix_data)
    
    def get_fix_history(self, step_id: str) -> List[Dict]:
        """Get fix history for a step."""
        return self.fix_history.get(step_id, [])
