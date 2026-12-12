"""
Manager Agent for Epoch Management

This module implements the Manager Agent that handles epoch-level orchestration.
Manager Agents are mid-level agents spawned by the Core Metacognition Kernel to
handle individual epochs (approximately 40 steps each).

Key Features:
- Detailed step planning for 40-step epochs
- Worker Agent spawning via AgentFactory
- Context scoping (max 5 lines per worker)
- Step completion monitoring
- Progress reporting to Kernel
- JIT instantiation and destruction after epoch completion

Requirements: 1.2, 1.4, 2.2, 2.3
"""

import asyncio
from typing import List, Dict, Optional, Any
from datetime import datetime
from dataclasses import dataclass

from jarvis_one.core.models import (
    Epoch,
    Step,
    StepResult,
    EpochResult,
    ModelInfo,
    AgentSpec,
    ContextScope,
    MemoryEntry
)
from jarvis_one.core.enums import StepStatus, EpochStatus, TaskType
from jarvis_one.agents.agent_factory import AgentFactory
from jarvis_one.agents.worker_agents import WorkerAgentBase


@dataclass
class ProgressReport:
    """Progress report sent to Kernel."""
    epoch_id: str
    completed_steps: int
    total_steps: int
    current_step: Optional[Step]
    status: EpochStatus
    timestamp: datetime


class ManagerAgent:
    """
    Mid-level agent that handles an epoch's worth of work.
    
    Manager Agents are spawned by the Core Metacognition Kernel to handle
    individual epochs (approximately 40 steps). They plan detailed steps,
    spawn Worker Agents via AgentFactory, provide scoped context, monitor
    completion, and report progress back to the Kernel.
    
    **Validates: Requirements 1.2, 1.4, 2.2, 2.3**
    
    Lifecycle:
    1. Instantiated by Kernel for specific epoch
    2. Plans detailed steps for the epoch
    3. Executes steps by spawning Worker Agents
    4. Monitors progress and reports to Kernel
    5. Destroyed after epoch completion
    """
    
    def __init__(
        self,
        agent_id: str,
        epoch: Epoch,
        model: ModelInfo,
        agent_factory: AgentFactory,
        memory_system: Optional[Any] = None
    ):
        """
        Initialize Manager Agent.
        
        Args:
            agent_id: Unique agent identifier
            epoch: Epoch to manage
            model: Model information for this manager
            agent_factory: Factory for creating Worker Agents
            memory_system: Optional GraphRAG memory system for context scoping
            
        **Validates: Requirements 1.2**
        """
        self.agent_id = agent_id
        self.epoch = epoch
        self.model = model
        self.agent_factory = agent_factory
        self.memory_system = memory_system
        
        # Track spawned worker agents
        self.worker_agents: List[str] = []
        
        # Track step execution
        self.step_results: Dict[str, StepResult] = {}
        
        # Progress tracking
        self.completed_steps = 0
        self.failed_steps = 0
        self.start_time: Optional[datetime] = None
        self.end_time: Optional[datetime] = None
        
        # Context scoping configuration
        self.max_context_lines = 5
    
    async def plan_epoch(self) -> List[Step]:
        """
        Plan detailed steps for the epoch.
        
        Takes the high-level epoch goals and breaks them down into detailed,
        executable steps. Each step is assigned a task type and expected output.
        
        Returns:
            List of detailed steps for the epoch
            
        **Validates: Requirements 1.2, 1.4**
        
        Example:
            >>> manager = ManagerAgent(...)
            >>> steps = await manager.plan_epoch()
            >>> print(f"Planned {len(steps)} steps")
        """
        # If epoch already has steps, refine them
        if self.epoch.steps:
            return await self._refine_existing_steps(self.epoch.steps)
        
        # Otherwise, create detailed steps from epoch description
        # In production, this would use the Manager's model to generate steps
        detailed_steps = await self._generate_detailed_steps()
        
        # Update epoch with detailed steps
        self.epoch.steps = detailed_steps
        
        return detailed_steps
    
    async def execute_epoch(self) -> EpochResult:
        """
        Execute all steps in the epoch.
        
        Orchestrates the execution of all steps by:
        1. Planning detailed steps if not already done
        2. For each step:
           - Retrieving scoped context (max 5 lines)
           - Spawning appropriate Worker Agent
           - Executing step with scoped context
           - Monitoring completion
           - Reporting progress to Kernel
        3. Cleaning up Worker Agents
        4. Returning epoch result
        
        Returns:
            EpochResult with execution details
            
        **Validates: Requirements 1.2, 1.4, 2.2, 2.3**
        
        Example:
            >>> manager = ManagerAgent(...)
            >>> result = await manager.execute_epoch()
            >>> print(f"Completed {result.completed_steps}/{result.total_steps} steps")
        """
        self.start_time = datetime.now()
        self.epoch.status = EpochStatus.IN_PROGRESS
        
        # Plan detailed steps if not already done
        if not self.epoch.steps:
            await self.plan_epoch()
        
        # Execute each step
        for step in self.epoch.steps:
            try:
                # Get scoped context for this step
                context = await self._get_scoped_context(step)
                
                # Spawn Worker Agent for step
                worker = await self._spawn_worker_for_step(step)
                
                # Execute step with scoped context
                result = await self._execute_step_with_worker(step, worker, context)
                
                # Store result
                self.step_results[step.id] = result
                
                # Update step status
                if result.success:
                    step.status = StepStatus.COMPLETED
                    self.completed_steps += 1
                else:
                    step.status = StepStatus.FAILED
                    self.failed_steps += 1
                
                # Destroy Worker Agent to free memory
                await self.agent_factory.destroy_agent(worker.agent_id)
                self.worker_agents.remove(worker.agent_id)
                
                # Report progress to Kernel
                await self._report_progress(step)
                
            except Exception as e:
                # Handle step execution error
                step.status = StepStatus.FAILED
                self.failed_steps += 1
                
                self.step_results[step.id] = StepResult(
                    step_id=step.id,
                    success=False,
                    output="",
                    error=f"Step execution failed: {str(e)}",
                    execution_time_seconds=0.0
                )
                
                # Report error to Kernel
                await self._report_progress(step)
        
        # Calculate execution time
        self.end_time = datetime.now()
        execution_time = (self.end_time - self.start_time).total_seconds()
        
        # Update epoch status
        if self.failed_steps == 0:
            self.epoch.status = EpochStatus.COMPLETED
        else:
            self.epoch.status = EpochStatus.FAILED
        
        # Create epoch result
        result = EpochResult(
            epoch_id=self.epoch.id,
            success=self.failed_steps == 0,
            step_results=list(self.step_results.values()),
            total_steps=len(self.epoch.steps),
            completed_steps=self.completed_steps,
            failed_steps=self.failed_steps,
            execution_time_seconds=execution_time
        )
        
        return result
    
    async def _get_scoped_context(self, step: Step) -> str:
        """
        Retrieve scoped context for step (max 5 lines).
        
        Uses GraphRAG memory system to retrieve only relevant context for
        the current step, preventing context overflow. Suppresses ancestral
        history to keep context minimal.
        
        Args:
            step: Step to get context for
            
        Returns:
            Scoped context string (max 5 lines)
            
        **Validates: Requirements 2.2, 2.3**
        """
        if self.memory_system is None:
            # No memory system available, return minimal context
            return f"Step {step.number}: {step.description}"
        
        try:
            # Query memory system for relevant context
            # In production, this would use vector similarity search
            context_scope = await self.memory_system.get_scoped_context(
                step=step,
                max_lines=self.max_context_lines
            )
            
            return context_scope.to_context_string()
            
        except Exception as e:
            # Fallback to minimal context on error
            return f"Step {step.number}: {step.description}"
    
    async def _spawn_worker_for_step(self, step: Step) -> WorkerAgentBase:
        """
        Spawn appropriate Worker Agent for step.
        
        Creates an AgentSpec based on the step's task type and spawns
        a specialized Worker Agent via AgentFactory.
        
        Args:
            step: Step to spawn worker for
            
        Returns:
            WorkerAgentBase instance
            
        **Validates: Requirements 1.4**
        """
        # Create agent specification based on step task type
        agent_spec = self._create_agent_spec_for_step(step)
        
        # Spawn worker via factory
        worker = await self.agent_factory.create_agent(agent_spec)
        
        # Track worker agent
        self.worker_agents.append(worker.agent_id)
        
        return worker
    
    async def _execute_step_with_worker(
        self,
        step: Step,
        worker: WorkerAgentBase,
        context: str
    ) -> StepResult:
        """
        Execute step using Worker Agent with scoped context.
        
        Args:
            step: Step to execute
            worker: Worker Agent to use
            context: Scoped context for the step
            
        Returns:
            StepResult from execution
            
        **Validates: Requirements 1.4, 2.2**
        """
        start_time = datetime.now()
        
        try:
            # Update step status
            step.status = StepStatus.IN_PROGRESS
            
            # Prepare task for worker with scoped context
            task = self._prepare_task_for_worker(step, context)
            
            # Execute task with worker
            result = await worker.execute(task)
            
            # Calculate execution time
            execution_time = (datetime.now() - start_time).total_seconds()
            
            # If result is already a StepResult, update execution time
            if isinstance(result, StepResult):
                result.execution_time_seconds = execution_time
                return result
            
            # Otherwise, wrap result in StepResult
            return StepResult(
                step_id=step.id,
                success=True,
                output=result,
                execution_time_seconds=execution_time
            )
            
        except Exception as e:
            execution_time = (datetime.now() - start_time).total_seconds()
            
            return StepResult(
                step_id=step.id,
                success=False,
                output="",
                error=str(e),
                execution_time_seconds=execution_time
            )
    
    async def _report_progress(self, current_step: Step) -> None:
        """
        Report progress to Kernel.
        
        Sends progress updates to the Core Metacognition Kernel so it can
        monitor overall workflow health and make high-level decisions.
        
        Args:
            current_step: Current step being executed
            
        **Validates: Requirements 1.4**
        """
        report = ProgressReport(
            epoch_id=self.epoch.id,
            completed_steps=self.completed_steps,
            total_steps=len(self.epoch.steps),
            current_step=current_step,
            status=self.epoch.status,
            timestamp=datetime.now()
        )
        
        # In production, this would send report to Kernel via message queue
        # For now, we just log it
        # print(f"Progress: {report.completed_steps}/{report.total_steps} steps completed")
    
    async def _refine_existing_steps(self, steps: List[Step]) -> List[Step]:
        """
        Refine existing steps with more detail.
        
        Args:
            steps: Existing steps to refine
            
        Returns:
            Refined steps
        """
        # In production, this would use the Manager's model to add detail
        # For now, just return steps as-is
        return steps
    
    async def _generate_detailed_steps(self) -> List[Step]:
        """
        Generate detailed steps from epoch description.
        
        Returns:
            List of detailed steps
        """
        # In production, this would use the Manager's model to generate steps
        # For now, create placeholder steps
        steps = []
        
        # Create approximately 40 steps for the epoch
        num_steps = 40
        
        for i in range(num_steps):
            step = Step(
                id=f"{self.epoch.id}_step_{i+1}",
                number=(self.epoch.number - 1) * num_steps + i + 1,
                epoch_id=self.epoch.id,
                description=f"Step {i+1} of epoch {self.epoch.number}",
                task_type=TaskType.GENERAL,
                status=StepStatus.PENDING
            )
            steps.append(step)
        
        return steps
    
    def _create_agent_spec_for_step(self, step: Step) -> AgentSpec:
        """
        Create AgentSpec for step based on task type.
        
        Args:
            step: Step to create spec for
            
        Returns:
            AgentSpec for the step
        """
        # Map task type to agent role and capabilities
        role_map = {
            TaskType.CODE_GENERATION: "Code Generator",
            TaskType.VISION_ANALYSIS: "Vision Analyst",
            TaskType.DEEP_REASONING: "Deep Thinker",
            TaskType.RESEARCH: "Research Specialist",
            TaskType.VERIFICATION: "Quality Assurance Specialist",
            TaskType.ERROR_ANALYSIS: "Error Analysis Specialist",
            TaskType.ADVERSARIAL_TESTING: "Adversarial Tester",
            TaskType.COMMAND_EXECUTION: "Command Executor",
            TaskType.GENERAL: "General Purpose Agent"
        }
        
        responsibility_map = {
            TaskType.CODE_GENERATION: ["Generate code", "Debug code", "Refactor code"],
            TaskType.VISION_ANALYSIS: ["Analyze images", "Extract text", "Detect objects"],
            TaskType.DEEP_REASONING: ["Reason about problems", "Plan solutions", "Analyze dependencies"],
            TaskType.RESEARCH: ["Search for information", "Synthesize findings", "Extract insights"],
            TaskType.VERIFICATION: ["Verify outputs", "Test edge cases", "Find issues"],
            TaskType.ERROR_ANALYSIS: ["Analyze errors", "Identify root causes", "Generate fixes"],
            TaskType.ADVERSARIAL_TESTING: ["Try to break outputs", "Find vulnerabilities", "Test edge cases"],
            TaskType.COMMAND_EXECUTION: ["Execute commands", "Parse output", "Handle errors"],
            TaskType.GENERAL: ["Execute assigned task", "Report results"]
        }
        
        capability_map = {
            TaskType.CODE_GENERATION: ["python", "javascript", "debugging", "refactoring"],
            TaskType.VISION_ANALYSIS: ["image_understanding", "ocr", "scene_analysis"],
            TaskType.DEEP_REASONING: ["reasoning", "planning", "analysis"],
            TaskType.RESEARCH: ["web_search", "information_synthesis", "documentation_analysis"],
            TaskType.VERIFICATION: ["testing", "validation", "error_detection"],
            TaskType.ERROR_ANALYSIS: ["debugging", "error_analysis", "root_cause_analysis"],
            TaskType.ADVERSARIAL_TESTING: ["adversarial_testing", "security_analysis"],
            TaskType.COMMAND_EXECUTION: ["shell_commands", "system_operations"],
            TaskType.GENERAL: ["general_purpose"]
        }
        
        role = role_map.get(step.task_type, "General Purpose Agent")
        responsibilities = responsibility_map.get(step.task_type, ["Execute assigned task"])
        capabilities = capability_map.get(step.task_type, ["general_purpose"])
        
        return AgentSpec(
            role=role,
            task_type=step.task_type,
            responsibilities=responsibilities,
            capabilities=capabilities,
            constraints=[
                "Must complete task within allocated time",
                "Must report results in structured format",
                "Must handle errors gracefully"
            ],
            expected_output_format=step.expected_output
        )
    
    def _prepare_task_for_worker(self, step: Step, context: str) -> Any:
        """
        Prepare task for worker with scoped context.
        
        Args:
            step: Step to prepare
            context: Scoped context
            
        Returns:
            Task object for worker (type varies by task type)
        """
        # For code generation, return Step directly
        if step.task_type == TaskType.CODE_GENERATION:
            return step
        
        # For vision analysis, return dict with image path and query
        if step.task_type == TaskType.VISION_ANALYSIS:
            return {
                "image_path": step.code or "",  # Assuming code field contains image path
                "query": step.description
            }
        
        # For reasoning, return dict with problem and context
        if step.task_type == TaskType.DEEP_REASONING:
            return {
                "problem": step.description,
                "context": context
            }
        
        # For research, return dict with query
        if step.task_type == TaskType.RESEARCH:
            return {
                "query": step.description,
                "max_results": 10
            }
        
        # For verification, return dict with step info
        if step.task_type in [TaskType.VERIFICATION, TaskType.ADVERSARIAL_TESTING]:
            return {
                "step_id": step.id,
                "output": step.code or "",
                "expected": step.expected_output
            }
        
        # For general tasks, return step directly
        return step
    
    async def cleanup(self) -> None:
        """
        Cleanup Manager Agent resources.
        
        Destroys all active Worker Agents and frees memory. Called when
        Manager Agent is destroyed after epoch completion.
        """
        # Destroy all active worker agents
        for worker_id in self.worker_agents[:]:  # Copy list to avoid modification during iteration
            try:
                await self.agent_factory.destroy_agent(worker_id)
            except KeyError:
                # Worker already destroyed or doesn't exist
                pass
            finally:
                # Always remove from tracking list
                if worker_id in self.worker_agents:
                    self.worker_agents.remove(worker_id)
    
    def get_progress(self) -> Dict[str, Any]:
        """
        Get current progress information.
        
        Returns:
            Dictionary with progress metrics
        """
        return {
            "epoch_id": self.epoch.id,
            "epoch_number": self.epoch.number,
            "total_steps": len(self.epoch.steps),
            "completed_steps": self.completed_steps,
            "failed_steps": self.failed_steps,
            "active_workers": len(self.worker_agents),
            "status": self.epoch.status.value,
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "end_time": self.end_time.isoformat() if self.end_time else None
        }
    
    def __repr__(self) -> str:
        """String representation of Manager Agent."""
        return f"ManagerAgent(id={self.agent_id}, epoch={self.epoch.number}, steps={len(self.epoch.steps)})"
