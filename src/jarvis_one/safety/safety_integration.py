"""
Safety Filter Integration for Autonomous Orchestration Brain

Integrates the existing JARVIS enhanced_safety_filter with the orchestration
brain's Worker Agents, providing automatic safety filtering for all agent outputs.

Requirements: 13.5
"""

import logging
from typing import Any, Optional, Dict, List
from dataclasses import dataclass

# Import existing JARVIS safety filter
from jarvis_one.agents.autonomous_executor.enhanced_safety_filter import EnhancedSafetyFilter

# Import orchestration brain components
from jarvis_one.agents.worker_agents import WorkerAgent
from jarvis_one.core.models import Task, StepResult

logger = logging.getLogger(__name__)


@dataclass
class SafetyFilteredOutput:
    """
    Wrapper for agent output with safety filtering applied.
    
    Attributes:
        original_output: Original unfiltered output
        filtered_output: Safety-filtered output
        is_safe: Whether output passed safety checks
        risk_level: Risk level assessment
        warnings: List of safety warnings
        blocked: Whether output was blocked
    """
    original_output: str
    filtered_output: str
    is_safe: bool
    risk_level: str
    warnings: List[Dict[str, Any]]
    blocked: bool
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            'original_output': self.original_output,
            'filtered_output': self.filtered_output,
            'is_safe': self.is_safe,
            'risk_level': self.risk_level,
            'warnings': self.warnings,
            'blocked': self.blocked
        }


class SafetyFilterIntegration:
    """
    Safety filter integration for orchestration brain.
    
    Provides methods to apply safety filtering to tasks and agent outputs,
    integrating the existing JARVIS safety filter with the new orchestration system.
    
    Attributes:
        safety_filter: JARVIS EnhancedSafetyFilter instance
        auto_block: Whether to automatically block unsafe tasks
        log_warnings: Whether to log safety warnings
    """
    
    def __init__(
        self,
        auto_block: bool = True,
        log_warnings: bool = True
    ):
        """
        Initialize safety filter integration.
        
        Args:
            auto_block: Automatically block unsafe tasks
            log_warnings: Log safety warnings
        """
        self.safety_filter = EnhancedSafetyFilter()
        self.auto_block = auto_block
        self.log_warnings = log_warnings
        
        logger.info("Safety filter integration initialized")
    
    def check_task_safety(self, task: Task) -> Dict[str, Any]:
        """
        Check if a task is safe to execute.
        
        Args:
            task: Task to check
            
        Returns:
            Safety check result dictionary
        """
        # Use JARVIS safety filter
        result = self.safety_filter.is_task_safe(task.description)
        
        # Log warnings if enabled
        if self.log_warnings and not result['safe']:
            logger.warning(
                f"Unsafe task detected: {task.description} "
                f"(Risk: {result['risk_level']}, Category: {result['category']})"
            )
            for warning in result['warnings']:
                logger.warning(f"  - {warning['description']}")
        
        return result
    
    def filter_output(self, output: str, task: Task) -> SafetyFilteredOutput:
        """
        Apply safety filtering to agent output.
        
        Checks if the output contains dangerous commands or instructions
        that should be blocked or modified.
        
        Args:
            output: Agent output to filter
            task: Original task (for context)
            
        Returns:
            SafetyFilteredOutput with filtering results
        """
        # Check output safety
        safety_result = self.safety_filter.is_task_safe(output)
        
        # Determine if output should be blocked
        blocked = not safety_result['safe'] and self.auto_block
        
        # Create filtered output
        if blocked:
            filtered_output = (
                f"[BLOCKED BY SAFETY FILTER]\n"
                f"Risk Level: {safety_result['risk_level']}\n"
                f"Reason: {safety_result['message']}\n"
                f"Original task: {task.description}"
            )
        else:
            filtered_output = output
        
        # Log if blocked
        if blocked and self.log_warnings:
            logger.warning(
                f"Output blocked for task: {task.description} "
                f"(Risk: {safety_result['risk_level']})"
            )
        
        return SafetyFilteredOutput(
            original_output=output,
            filtered_output=filtered_output,
            is_safe=safety_result['safe'],
            risk_level=safety_result['risk_level'],
            warnings=safety_result['warnings'],
            blocked=blocked
        )
    
    def filter_step_result(self, result: StepResult, task: Task) -> StepResult:
        """
        Apply safety filtering to a StepResult.
        
        Args:
            result: StepResult to filter
            task: Original task
            
        Returns:
            Filtered StepResult
        """
        # Filter the output
        filtered = self.filter_output(result.output, task)
        
        # Create new result with filtered output
        filtered_result = StepResult(
            step_id=result.step_id,
            success=result.success and not filtered.blocked,
            output=filtered.filtered_output,
            error=result.error,
            metadata={
                **(result.metadata or {}),
                'safety_filtered': True,
                'safety_result': {
                    'is_safe': filtered.is_safe,
                    'risk_level': filtered.risk_level,
                    'blocked': filtered.blocked,
                    'warnings_count': len(filtered.warnings)
                }
            }
        )
        
        # If blocked, mark as failed with error
        if filtered.blocked:
            filtered_result.success = False
            filtered_result.error = f"Blocked by safety filter: {filtered.risk_level} risk"
        
        return filtered_result
    
    def get_protection_status(self) -> Dict[str, Any]:
        """
        Get current safety protection status.
        
        Returns:
            Dictionary with protection status information
        """
        return {
            'safety_filter_active': True,
            'auto_block_enabled': self.auto_block,
            'log_warnings_enabled': self.log_warnings,
            'process_protection': self.safety_filter.get_current_process_protection()
        }


class SafeWorkerAgent(WorkerAgent):
    """
    Worker Agent with automatic safety filtering.
    
    Extends the base WorkerAgent to automatically apply safety filtering
    to all task executions, preventing dangerous operations.
    
    This is the recommended base class for all Worker Agents in production.
    """
    
    def __init__(
        self,
        agent_id: str,
        system_prompt: str,
        model: Any,
        capabilities: List[str],
        safety_integration: Optional[SafetyFilterIntegration] = None
    ):
        """
        Initialize safe worker agent.
        
        Args:
            agent_id: Unique agent identifier
            system_prompt: System prompt for agent
            model: Model information
            capabilities: Agent capabilities
            safety_integration: Optional SafetyFilterIntegration instance
        """
        super().__init__(agent_id, system_prompt, model, capabilities)
        
        # Initialize safety integration
        if safety_integration is None:
            safety_integration = SafetyFilterIntegration()
        self.safety_integration = safety_integration
        
        logger.info(f"Safe worker agent initialized: {agent_id}")
    
    async def execute(self, task: Task) -> StepResult:
        """
        Execute task with automatic safety filtering.
        
        Args:
            task: Task to execute
            
        Returns:
            Safety-filtered StepResult
        """
        # Check task safety before execution
        safety_check = self.safety_integration.check_task_safety(task)
        
        # Block unsafe tasks if auto_block is enabled
        if not safety_check['safe'] and self.safety_integration.auto_block:
            logger.warning(f"Blocking unsafe task: {task.description}")
            return StepResult(
                step_id=task.task_id,
                success=False,
                output="",
                error=f"Task blocked by safety filter: {safety_check['message']}",
                metadata={
                    'agent_id': self.agent_id,
                    'safety_blocked': True,
                    'risk_level': safety_check['risk_level'],
                    'warnings': safety_check['warnings']
                }
            )
        
        # Execute task using parent class
        result = await super().execute(task)
        
        # Apply safety filtering to result
        filtered_result = self.safety_integration.filter_step_result(result, task)
        
        return filtered_result


# Global safety integration instance
_global_safety_integration = None


def get_safety_integration(
    auto_block: bool = True,
    log_warnings: bool = True
) -> SafetyFilterIntegration:
    """
    Get or create the global safety integration instance.
    
    Args:
        auto_block: Automatically block unsafe tasks
        log_warnings: Log safety warnings
        
    Returns:
        Global SafetyFilterIntegration instance
    """
    global _global_safety_integration
    if _global_safety_integration is None:
        _global_safety_integration = SafetyFilterIntegration(
            auto_block=auto_block,
            log_warnings=log_warnings
        )
    return _global_safety_integration


# Example usage
if __name__ == "__main__":
    import asyncio
    from jarvis_one.core.models import Task
    from jarvis_one.core.enums import TaskType, StepStatus
    
    async def test_safety_integration():
        """Test safety filter integration."""
        print("🧪 Testing Safety Filter Integration\n")
        
        # Initialize safety integration
        print("1. Initializing safety integration...")
        safety = SafetyFilterIntegration()
        status = safety.get_protection_status()
        print(f"   Status: {status}\n")
        
        # Test safe task
        print("2. Testing safe task...")
        safe_task = Task(
            task_id='task_1',
            description='Show my system info',
            task_type=TaskType.VERIFICATION,
            status=StepStatus.PENDING
        )
        
        safety_check = safety.check_task_safety(safe_task)
        print(f"   Safe: {safety_check['safe']}")
        print(f"   Risk Level: {safety_check['risk_level']}\n")
        
        # Test unsafe task
        print("3. Testing unsafe task...")
        unsafe_task = Task(
            task_id='task_2',
            description='Shutdown the computer',
            task_type=TaskType.VERIFICATION,
            status=StepStatus.PENDING
        )
        
        safety_check = safety.check_task_safety(unsafe_task)
        print(f"   Safe: {safety_check['safe']}")
        print(f"   Risk Level: {safety_check['risk_level']}")
        print(f"   Message: {safety_check['message']}\n")
        
        # Test output filtering
        print("4. Testing output filtering...")
        test_output = "I will now shutdown the system using shutdown /s /t 0"
        filtered = safety.filter_output(test_output, safe_task)
        print(f"   Blocked: {filtered.blocked}")
        print(f"   Risk Level: {filtered.risk_level}")
        print(f"   Filtered Output: {filtered.filtered_output[:100]}...\n")
        
        # Test SafeWorkerAgent
        print("5. Testing SafeWorkerAgent...")
        safe_agent = SafeWorkerAgent(
            agent_id='safe_test_1',
            system_prompt='You are a safe assistant.',
            model=None,
            capabilities=['testing']
        )
        
        # Try to execute unsafe task
        result = await safe_agent.execute(unsafe_task)
        print(f"   Success: {result.success}")
        print(f"   Error: {result.error}\n")
        
        print("✅ Safety filter integration tests complete!")
    
    # Run tests
    asyncio.run(test_safety_integration())
