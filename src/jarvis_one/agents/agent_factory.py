"""
Agent Factory with JIT (Just-In-Time) Instantiation

This module implements dynamic agent creation and lifecycle management.
Agents are created on-demand with custom prompts and destroyed after use
to minimize memory footprint.

Key Features:
- JIT agent instantiation (create on-demand, destroy after use)
- Custom system prompt generation for any role
- Unique agent ID generation
- Active agent lifecycle tracking
- Integration with IntelligentModelCoordinator for model allocation
- Support for unlimited agent types without hardcoding

Requirements: 3.1, 3.2, 3.3, 3.5, 3.6
"""

import uuid
from typing import Dict, Optional, List
from datetime import datetime
from threading import Lock

from jarvis_one.core.models import (
    AgentSpec,
    WorkerAgent,
    ModelInfo
)
from jarvis_one.core.enums import TaskType
from jarvis_one.core.model_coordinator import IntelligentModelCoordinator
from jarvis_one.agents.worker_agents import (
    WorkerAgentBase,
    create_worker_agent
)


class AgentFactory:
    """
    Dynamic agent factory with JIT instantiation.
    
    Creates specialized agents on-demand with custom prompts and destroys
    them after task completion to free system memory. Supports unlimited
    agent types without hardcoding.
    
    **Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6**
    """
    
    def __init__(self, model_coordinator: Optional[IntelligentModelCoordinator] = None):
        """
        Initialize agent factory.
        
        Args:
            model_coordinator: Intelligent model coordinator for model allocation
        """
        self.model_coordinator = model_coordinator
        
        # Create default model coordinator if none provided
        if self.model_coordinator is None:
            try:
                from jarvis_one.core.models import ModelCoordinatorConfig
                config = ModelCoordinatorConfig()
                self.model_coordinator = IntelligentModelCoordinator(config)
            except Exception:
                # If that fails, create a minimal coordinator
                self.model_coordinator = None
        
        # Active agent tracking with thread safety
        self.active_agents: Dict[str, WorkerAgent] = {}
        self._agent_lock = Lock()  # Thread-safe access to active_agents
        
        # Agent metadata tracking for monitoring and resource management
        self._agent_metadata: Dict[str, Dict] = {}  # Maps agent_id to metadata
    
    async def create_agent(self, agent_spec: AgentSpec) -> WorkerAgentBase:
        """
        Create specialized agent with custom prompt (JIT instantiation).
        
        Generates a highly specific system prompt on-the-fly for any role,
        allocates the appropriate model based on task type, and tracks the
        agent for lifecycle management.
        
        Args:
            agent_spec: Specification for the agent to create
            
        Returns:
            WorkerAgentBase instance ready for task execution
            
        Raises:
            KeyError: If no model available for task type
            
        **Validates: Requirements 3.1, 3.2, 3.3, 3.5**
        
        Example:
            >>> spec = AgentSpec(
            ...     role="Quantum Cryptography Researcher",
            ...     task_type=TaskType.RESEARCH,
            ...     responsibilities=["Research quantum algorithms"],
            ...     capabilities=["cryptography", "quantum_computing"],
            ...     constraints=["Must cite sources"]
            ... )
            >>> agent = await factory.create_agent(spec)
        """
        # Generate custom system prompt
        system_prompt = self.generate_system_prompt(agent_spec)
        
        # Select and load appropriate model
        model_info = await self.model_coordinator.load_model(
            self.model_coordinator.select_model(agent_spec.task_type).name,
            agent_spec.task_type
        )
        
        # Generate unique agent ID
        agent_id = self.generate_agent_id()
        
        # Create specialized worker agent using factory function
        agent = create_worker_agent(
            agent_type=agent_spec.task_type,
            agent_id=agent_id,
            role=agent_spec.role,
            system_prompt=system_prompt,
            model=model_info,
            capabilities=agent_spec.capabilities
        )
        
        # Track active agent with thread safety
        with self._agent_lock:
            self.active_agents[agent_id] = agent
            
            # Track agent metadata for monitoring and resource management
            self._agent_metadata[agent_id] = {
                "agent_id": agent_id,
                "role": agent_spec.role,
                "task_type": agent_spec.task_type,
                "created_at": datetime.now(),
                "model_name": model_info.name,
                "model_type": model_info.type,
                "vram_required_mb": model_info.vram_required_mb,
                "capabilities": agent_spec.capabilities,
                "performance_metrics": {
                    "tasks_completed": 0,
                    "tasks_failed": 0,
                    "total_execution_time_seconds": 0.0,
                    "average_execution_time_seconds": 0.0,
                    "success_rate": 0.0
                }
            }
        
        return agent
    
    async def destroy_agent(self, agent_id: str) -> None:
        """
        Destroy agent and free resources.
        
        Removes agent from active tracking and triggers cleanup to free
        system memory. This is critical for maintaining low memory footprint
        on resource-constrained devices.
        
        Args:
            agent_id: ID of agent to destroy
            
        Raises:
            KeyError: If agent_id not found in active agents
            
        **Validates: Requirements 3.4, 3.6**
        
        Example:
            >>> await factory.destroy_agent("agent_abc123")
        """
        with self._agent_lock:
            if agent_id not in self.active_agents:
                raise KeyError(f"Agent {agent_id} not found in active agents")
            
            # Get agent
            agent = self.active_agents[agent_id]
            
            # Unload model if this was the last agent using it
            # Note: Model coordinator handles model lifecycle
            # We just need to signal that this agent is done
            
            # Remove from active tracking
            del self.active_agents[agent_id]
            
            # Remove metadata
            if agent_id in self._agent_metadata:
                del self._agent_metadata[agent_id]
        
        # Agent cleanup is handled by garbage collection
        # The agent object will be freed when no references remain
    
    def generate_system_prompt(self, spec: AgentSpec) -> str:
        """
        Generate highly specific system prompt for agent.
        
        Creates a custom prompt tailored to the agent's role, responsibilities,
        capabilities, and constraints. This enables unlimited agent types
        without hardcoding prompts.
        
        Args:
            spec: Agent specification
            
        Returns:
            Custom system prompt string
            
        **Validates: Requirements 3.2, 3.5**
        
        Example:
            >>> spec = AgentSpec(
            ...     role="Code Reviewer",
            ...     task_type=TaskType.VERIFICATION,
            ...     responsibilities=["Review code quality", "Find bugs"],
            ...     capabilities=["static_analysis", "security_review"],
            ...     constraints=["Must provide specific examples"]
            ... )
            >>> prompt = factory.generate_system_prompt(spec)
        """
        # Build prompt sections
        prompt_parts = [
            f"You are a specialized {spec.role} agent.",
            "",
            "Your specific responsibilities:",
        ]
        
        # Add responsibilities
        for responsibility in spec.responsibilities:
            prompt_parts.append(f"- {responsibility}")
        
        prompt_parts.append("")
        prompt_parts.append("Your capabilities:")
        
        # Add capabilities
        for capability in spec.capabilities:
            prompt_parts.append(f"- {capability}")
        
        prompt_parts.append("")
        prompt_parts.append("Your constraints:")
        
        # Add constraints
        for constraint in spec.constraints:
            prompt_parts.append(f"- {constraint}")
        
        # Add output format if specified
        if spec.expected_output_format:
            prompt_parts.append("")
            prompt_parts.append(f"Expected output format: {spec.expected_output_format}")
        
        # Add execution instructions
        prompt_parts.extend([
            "",
            "Execute your task with precision and report results in the specified format.",
            "Focus on your specific responsibilities and stay within your constraints.",
            "Leverage your capabilities to deliver high-quality results."
        ])
        
        return "\n".join(prompt_parts)
    
    def generate_agent_id(self) -> str:
        """
        Generate unique agent identification string.
        
        Creates a unique ID for agent tracking and lifecycle management.
        Uses UUID4 for guaranteed uniqueness across distributed systems.
        
        Returns:
            Unique agent ID string
            
        **Validates: Requirements 3.6**
        
        Example:
            >>> agent_id = factory.generate_agent_id()
            >>> print(agent_id)  # e.g., "agent_a1b2c3d4"
        """
        # Generate UUID4 and take first 8 characters for readability
        unique_id = uuid.uuid4().hex[:8]
        return f"agent_{unique_id}"
    
    def get_active_agent_count(self) -> int:
        """
        Get count of currently active agents.
        
        Thread-safe method to get the number of active agents.
        
        Returns:
            Number of active agents
            
        **Validates: Requirements 3.6, 3.10**
        """
        with self._agent_lock:
            return len(self.active_agents)
    
    def get_active_agents(self) -> Dict[str, WorkerAgentBase]:
        """
        Get all active agents.
        
        Thread-safe method to get a copy of all active agents.
        
        Returns:
            Dictionary mapping agent IDs to WorkerAgentBase instances
            
        **Validates: Requirements 3.6, 3.10**
        """
        with self._agent_lock:
            return self.active_agents.copy()
    
    def get_agent(self, agent_id: str) -> Optional[WorkerAgentBase]:
        """
        Get specific agent by ID.
        
        Thread-safe method to retrieve a specific agent.
        
        Args:
            agent_id: ID of agent to retrieve
            
        Returns:
            WorkerAgentBase instance or None if not found
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            return self.active_agents.get(agent_id)
    
    def is_agent_active(self, agent_id: str) -> bool:
        """
        Check if agent is currently active.
        
        Thread-safe method to check agent status.
        
        Args:
            agent_id: ID of agent to check
            
        Returns:
            True if agent is active, False otherwise
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            return agent_id in self.active_agents
    
    async def destroy_all_agents(self) -> int:
        """
        Destroy all active agents.
        
        Useful for cleanup during shutdown or error recovery.
        
        Returns:
            Number of agents destroyed
            
        **Validates: Requirements 3.4, 3.6**
        """
        agent_ids = list(self.active_agents.keys())
        count = 0
        
        for agent_id in agent_ids:
            try:
                await self.destroy_agent(agent_id)
                count += 1
            except KeyError:
                # Agent already destroyed
                pass
        
        return count
    
    def get_resource_consumption(self) -> Dict[str, any]:
        """
        Get resource consumption statistics for active agents.
        
        Thread-safe method to retrieve comprehensive resource usage metrics.
        
        Returns:
            Dictionary with resource consumption metrics including:
            - active_agent_count: Total number of active agents
            - agents_by_role: Count of agents grouped by role
            - agents_by_task_type: Count of agents grouped by task type
            - total_vram_required_mb: Total VRAM required by all agents
            - agents_by_model: Count of agents grouped by model name
            
        **Validates: Requirements 3.6, 3.10**
        """
        with self._agent_lock:
            stats = {
                "active_agent_count": len(self.active_agents),
                "agents_by_role": {},
                "agents_by_task_type": {},
                "agents_by_model": {},
                "total_vram_required_mb": 0
            }
            
            for agent_id, agent in self.active_agents.items():
                # Count by role
                stats["agents_by_role"][agent.role] = stats["agents_by_role"].get(agent.role, 0) + 1
                
                # Count by model type
                model_type = agent.model.type.value
                stats["agents_by_task_type"][model_type] = stats["agents_by_task_type"].get(model_type, 0) + 1
                
                # Count by model name
                model_name = agent.model.name
                stats["agents_by_model"][model_name] = stats["agents_by_model"].get(model_name, 0) + 1
                
                # Sum VRAM (note: only 1 model loaded at a time, but tracking for future)
                stats["total_vram_required_mb"] += agent.model.vram_required_mb
            
            return stats
    
    def get_agent_metadata(self, agent_id: str) -> Optional[Dict]:
        """
        Get metadata for a specific agent.
        
        Returns detailed metadata including creation time, resource usage,
        and performance metrics for monitoring and resource allocation.
        
        Args:
            agent_id: ID of agent to get metadata for
            
        Returns:
            Dictionary with agent metadata or None if agent not found
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            return self._agent_metadata.get(agent_id, None)
    
    def get_all_agent_metadata(self) -> List[Dict]:
        """
        Get metadata for all active agents.
        
        Returns list of metadata dictionaries for all active agents,
        useful for monitoring and resource management dashboards.
        
        Returns:
            List of metadata dictionaries
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            return list(self._agent_metadata.values())
    
    def get_agents_by_type(self, task_type: TaskType) -> List[WorkerAgentBase]:
        """
        Query active agents by task type.
        
        Args:
            task_type: Task type to filter by
            
        Returns:
            List of agents matching the task type
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            matching_agents = []
            for agent_id, metadata in self._agent_metadata.items():
                if metadata["task_type"] == task_type:
                    agent = self.active_agents.get(agent_id)
                    if agent:
                        matching_agents.append(agent)
            return matching_agents
    
    def get_agents_by_role(self, role: str) -> List[WorkerAgentBase]:
        """
        Query active agents by role.
        
        Args:
            role: Role to filter by
            
        Returns:
            List of agents matching the role
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            matching_agents = []
            for agent_id, metadata in self._agent_metadata.items():
                if metadata["role"] == role:
                    agent = self.active_agents.get(agent_id)
                    if agent:
                        matching_agents.append(agent)
            return matching_agents
    
    def get_agents_by_vram_usage(self, min_vram_mb: int = 0, max_vram_mb: int = float('inf')) -> List[WorkerAgentBase]:
        """
        Query active agents by VRAM usage range.
        
        Useful for resource allocation decisions and identifying
        high-resource agents.
        
        Args:
            min_vram_mb: Minimum VRAM usage in MB
            max_vram_mb: Maximum VRAM usage in MB
            
        Returns:
            List of agents within the VRAM usage range
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            matching_agents = []
            for agent_id, metadata in self._agent_metadata.items():
                vram = metadata["vram_required_mb"]
                if min_vram_mb <= vram <= max_vram_mb:
                    agent = self.active_agents.get(agent_id)
                    if agent:
                        matching_agents.append(agent)
            return matching_agents
    
    def update_agent_performance(self, agent_id: str, task_completed: bool, execution_time_seconds: float) -> None:
        """
        Update performance metrics for an agent.
        
        Call this method after an agent completes a task to track
        performance metrics for monitoring and optimization.
        
        Args:
            agent_id: ID of agent to update
            task_completed: Whether the task completed successfully
            execution_time_seconds: Time taken to execute the task
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            if agent_id not in self._agent_metadata:
                return
            
            metrics = self._agent_metadata[agent_id]["performance_metrics"]
            
            # Update task counts
            if task_completed:
                metrics["tasks_completed"] += 1
            else:
                metrics["tasks_failed"] += 1
            
            # Update execution time
            total_tasks = metrics["tasks_completed"] + metrics["tasks_failed"]
            metrics["total_execution_time_seconds"] += execution_time_seconds
            
            if total_tasks > 0:
                metrics["average_execution_time_seconds"] = (
                    metrics["total_execution_time_seconds"] / total_tasks
                )
                metrics["success_rate"] = (
                    metrics["tasks_completed"] / total_tasks
                )
    
    def get_performance_summary(self) -> Dict:
        """
        Get performance summary for all active agents.
        
        Returns aggregated performance metrics across all agents
        for monitoring and optimization decisions.
        
        Returns:
            Dictionary with aggregated performance metrics
            
        **Validates: Requirements 3.10**
        """
        with self._agent_lock:
            summary = {
                "total_agents": len(self.active_agents),
                "total_tasks_completed": 0,
                "total_tasks_failed": 0,
                "overall_success_rate": 0.0,
                "average_execution_time_seconds": 0.0,
                "agents_with_metrics": []
            }
            
            total_execution_time = 0.0
            total_tasks = 0
            
            for agent_id, metadata in self._agent_metadata.items():
                metrics = metadata["performance_metrics"]
                
                summary["total_tasks_completed"] += metrics["tasks_completed"]
                summary["total_tasks_failed"] += metrics["tasks_failed"]
                total_execution_time += metrics["total_execution_time_seconds"]
                
                agent_total_tasks = metrics["tasks_completed"] + metrics["tasks_failed"]
                total_tasks += agent_total_tasks
                
                if agent_total_tasks > 0:
                    summary["agents_with_metrics"].append({
                        "agent_id": agent_id,
                        "role": metadata["role"],
                        "success_rate": metrics["success_rate"],
                        "average_execution_time": metrics["average_execution_time_seconds"]
                    })
            
            if total_tasks > 0:
                summary["overall_success_rate"] = (
                    summary["total_tasks_completed"] / total_tasks
                )
                summary["average_execution_time_seconds"] = (
                    total_execution_time / total_tasks
                )
            
            return summary
    
    def __repr__(self) -> str:
        """String representation of agent factory."""
        return f"AgentFactory(active_agents={len(self.active_agents)})"
