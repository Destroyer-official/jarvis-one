"""
Tool Orchestration Engine

This module implements the tool orchestration engine for coordinating skill execution
across worker agents with caching, batching, and workflow support.

Requirements: 23.10, 23.11, 23.12, 23.13
"""

import asyncio
import time
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, asdict
from enum import Enum
import logging
from collections import defaultdict

logger = logging.getLogger(__name__)


class SkillStatus(str, Enum):
    """Skill execution status"""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CACHED = "cached"


@dataclass
class SkillResult:
    """Skill execution result"""
    skill_name: str
    status: SkillStatus
    result: Any
    execution_time: float
    error: Optional[str] = None
    cached: bool = False
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WorkflowStep:
    """Workflow step definition"""
    skill_name: str
    params: Dict[str, Any]
    depends_on: List[str] = None
    condition: Optional[str] = None
    
    def __post_init__(self):
        if self.depends_on is None:
            self.depends_on = []


class ToolOrchestrationEngine:
    """
    Tool Orchestration Engine for coordinating skill execution.
    
    Features:
    - Single skill invocation
    - Batch parallel execution
    - Workflow template execution with context passing
    - Result caching
    - Timeout and retry logic
    - Integration with AgentFactory
    
    Requirements: 23.10, 23.11, 23.12, 23.13
    """
    
    def __init__(self, agent_factory=None, skill_registry=None):
        """
        Initialize Tool Orchestration Engine.
        
        Args:
            agent_factory: AgentFactory for creating worker agents
            skill_registry: SkillRegistry for skill lookup
        """
        self.agent_factory = agent_factory
        self.skill_registry = skill_registry
        
        self.result_cache: Dict[str, SkillResult] = {}
        self.execution_stats: Dict[str, List[float]] = defaultdict(list)
        
        # Configuration
        self.default_timeout = 300  # 5 minutes
        self.max_retries = 3
        self.cache_ttl = 3600  # 1 hour
        
        logger.info("Tool Orchestration Engine initialized")
    
    async def invoke_skill(self, skill_name: str, params: Dict[str, Any],
                          timeout: Optional[int] = None,
                          use_cache: bool = True) -> SkillResult:
        """
        Invoke a single skill.
        
        Args:
            skill_name: Name of skill to invoke
            params: Skill parameters
            timeout: Optional timeout in seconds
            use_cache: Whether to use cached results
            
        Returns:
            SkillResult with execution outcome
        """
        start_time = time.time()
        
        # Check cache
        if use_cache:
            cached_result = self._get_cached_result(skill_name, params)
            if cached_result:
                logger.info(f"Using cached result for skill: {skill_name}")
                return cached_result
        
        # Get skill from registry
        if self.skill_registry:
            skill = await self.skill_registry.get_skill(skill_name)
            if not skill:
                return SkillResult(
                    skill_name=skill_name,
                    status=SkillStatus.FAILED,
                    result=None,
                    execution_time=time.time() - start_time,
                    error=f"Skill not found: {skill_name}"
                )
        
        # Execute with retry logic
        timeout_val = timeout or self.default_timeout
        
        for attempt in range(self.max_retries):
            try:
                logger.info(f"Executing skill: {skill_name} (attempt {attempt + 1}/{self.max_retries})")
                
                # Execute skill with timeout
                result = await asyncio.wait_for(
                    self._execute_skill(skill_name, params),
                    timeout=timeout_val
                )
                
                execution_time = time.time() - start_time
                
                # Create result
                skill_result = SkillResult(
                    skill_name=skill_name,
                    status=SkillStatus.COMPLETED,
                    result=result,
                    execution_time=execution_time
                )
                
                # Cache result
                if use_cache:
                    self._cache_result(skill_name, params, skill_result)
                
                # Record stats
                self.execution_stats[skill_name].append(execution_time)
                
                return skill_result
                
            except asyncio.TimeoutError:
                logger.warning(f"Skill {skill_name} timed out (attempt {attempt + 1})")
                if attempt == self.max_retries - 1:
                    return SkillResult(
                        skill_name=skill_name,
                        status=SkillStatus.FAILED,
                        result=None,
                        execution_time=time.time() - start_time,
                        error=f"Timeout after {timeout_val}s"
                    )
            
            except Exception as e:
                logger.error(f"Skill {skill_name} failed: {e}", exc_info=True)
                if attempt == self.max_retries - 1:
                    return SkillResult(
                        skill_name=skill_name,
                        status=SkillStatus.FAILED,
                        result=None,
                        execution_time=time.time() - start_time,
                        error=str(e)
                    )
            
            # Exponential backoff
            await asyncio.sleep(2 ** attempt)
        
        # Should not reach here
        return SkillResult(
            skill_name=skill_name,
            status=SkillStatus.FAILED,
            result=None,
            execution_time=time.time() - start_time,
            error="Max retries exceeded"
        )
    
    async def invoke_skills_batch(self, skills: List[Dict[str, Any]],
                                  max_parallel: int = 5) -> List[SkillResult]:
        """
        Invoke multiple skills in parallel (batch execution).
        
        Args:
            skills: List of skill invocations with 'name' and 'params'
            max_parallel: Maximum number of parallel executions
            
        Returns:
            List of SkillResults
        """
        logger.info(f"Batch executing {len(skills)} skills (max_parallel={max_parallel})")
        
        # Create semaphore for limiting parallelism
        semaphore = asyncio.Semaphore(max_parallel)
        
        async def execute_with_semaphore(skill_def):
            async with semaphore:
                return await self.invoke_skill(
                    skill_name=skill_def["name"],
                    params=skill_def.get("params", {})
                )
        
        # Execute all skills in parallel (limited by semaphore)
        results = await asyncio.gather(*[
            execute_with_semaphore(skill_def)
            for skill_def in skills
        ])
        
        # Log summary
        completed = sum(1 for r in results if r.status == SkillStatus.COMPLETED)
        failed = sum(1 for r in results if r.status == SkillStatus.FAILED)
        logger.info(f"Batch execution complete: {completed} succeeded, {failed} failed")
        
        return results
    
    async def invoke_skill_workflow(self, workflow_name: str,
                                   initial_context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Execute a workflow template with context passing between steps.
        
        Args:
            workflow_name: Name of workflow template
            initial_context: Initial context for workflow
            
        Returns:
            Workflow execution result with aggregated outputs
        """
        logger.info(f"Executing workflow: {workflow_name}")
        
        # Load workflow template
        workflow_steps = self._load_workflow_template(workflow_name)
        if not workflow_steps:
            return {
                "workflow": workflow_name,
                "status": "failed",
                "error": f"Workflow not found: {workflow_name}"
            }
        
        # Initialize context
        context = initial_context or {}
        results = {}
        
        # Execute steps in dependency order
        executed = set()
        
        while len(executed) < len(workflow_steps):
            # Find steps ready to execute (dependencies met)
            ready_steps = [
                step for step in workflow_steps
                if step.skill_name not in executed and
                all(dep in executed for dep in step.depends_on)
            ]
            
            if not ready_steps:
                # Circular dependency or all remaining steps have unmet dependencies
                remaining = [s.skill_name for s in workflow_steps if s.skill_name not in executed]
                return {
                    "workflow": workflow_name,
                    "status": "failed",
                    "error": f"Circular dependency or unmet dependencies for steps: {remaining}",
                    "results": results,
                    "context": context
                }
            
            # Execute ready steps in parallel
            step_results = await asyncio.gather(*[
                self._execute_workflow_step(step, context)
                for step in ready_steps
            ])
            
            # Update context and results
            for step, result in zip(ready_steps, step_results):
                results[step.skill_name] = result
                executed.add(step.skill_name)
                
                # Pass result to context for next steps
                if result.status == SkillStatus.COMPLETED:
                    context[step.skill_name] = result.result
                else:
                    # Step failed, decide whether to continue or abort
                    logger.warning(f"Workflow step {step.skill_name} failed: {result.error}")
                    # For now, continue with other steps
        
        # Aggregate results
        all_completed = all(r.status == SkillStatus.COMPLETED for r in results.values())
        
        return {
            "workflow": workflow_name,
            "status": "completed" if all_completed else "partial",
            "results": {k: v.to_dict() for k, v in results.items()},
            "context": context,
            "total_time": sum(r.execution_time for r in results.values())
        }
    
    async def _execute_skill(self, skill_name: str, params: Dict[str, Any]) -> Any:
        """
        Execute a skill (internal implementation).
        
        Args:
            skill_name: Skill name
            params: Skill parameters
            
        Returns:
            Skill execution result
        """
        # If skill registry available, use it
        if self.skill_registry:
            return await self.skill_registry.invoke_skill(skill_name, params)
        
        # If agent factory available, create worker agent
        if self.agent_factory:
            # TODO: Implement agent-based skill execution
            logger.warning("Agent-based skill execution not yet implemented")
        
        # Fallback: return mock result
        logger.warning(f"No execution backend available for skill: {skill_name}")
        return {
            "skill": skill_name,
            "status": "mock_execution",
            "params": params
        }
    
    async def _execute_workflow_step(self, step: WorkflowStep,
                                    context: Dict[str, Any]) -> SkillResult:
        """
        Execute a workflow step with context.
        
        Args:
            step: Workflow step
            context: Current workflow context
            
        Returns:
            SkillResult
        """
        # Check condition if specified
        if step.condition:
            if not self._evaluate_condition(step.condition, context):
                logger.info(f"Skipping step {step.skill_name} (condition not met)")
                return SkillResult(
                    skill_name=step.skill_name,
                    status=SkillStatus.COMPLETED,
                    result={"skipped": True, "reason": "condition not met"},
                    execution_time=0.0
                )
        
        # Merge step params with context
        params = {**step.params}
        params["context"] = context
        
        # Execute skill
        return await self.invoke_skill(step.skill_name, params)
    
    def _evaluate_condition(self, condition: str, context: Dict[str, Any]) -> bool:
        """Evaluate a workflow step condition."""
        try:
            # Simple condition evaluation (can be extended)
            # Format: "key == value" or "key in context"
            if " == " in condition:
                key, value = condition.split(" == ")
                return context.get(key.strip()) == value.strip().strip("'\"")
            elif " in context" in condition:
                key = condition.replace(" in context", "").strip()
                return key in context
            else:
                return True
        except Exception as e:
            logger.error(f"Failed to evaluate condition '{condition}': {e}")
            return False
    
    def _load_workflow_template(self, workflow_name: str) -> List[WorkflowStep]:
        """
        Load a workflow template.
        
        Workflow templates:
        - ship-saas-mvp: Ship a SaaS MVP
        - security-audit: Perform security audit
        - build-ai-agent-system: Build AI agent system
        - migrate-to-cloud: Migrate to cloud
        - implement-ci-cd: Implement CI/CD pipeline
        """
        workflows = {
            "ship-saas-mvp": [
                WorkflowStep("setup_project", {"type": "web"}),
                WorkflowStep("design_database", {"type": "relational"}, depends_on=["setup_project"]),
                WorkflowStep("implement_backend", {"framework": "fastapi"}, depends_on=["design_database"]),
                WorkflowStep("implement_frontend", {"framework": "react"}, depends_on=["setup_project"]),
                WorkflowStep("setup_auth", {"provider": "oauth"}, depends_on=["implement_backend"]),
                WorkflowStep("deploy_app", {"platform": "vercel"}, depends_on=["implement_backend", "implement_frontend"])
            ],
            "security-audit": [
                WorkflowStep("scan_dependencies", {}),
                WorkflowStep("analyze_code", {}, depends_on=["scan_dependencies"]),
                WorkflowStep("test_authentication", {}, depends_on=["analyze_code"]),
                WorkflowStep("test_authorization", {}, depends_on=["analyze_code"]),
                WorkflowStep("check_encryption", {}, depends_on=["analyze_code"]),
                WorkflowStep("generate_report", {}, depends_on=["test_authentication", "test_authorization", "check_encryption"])
            ],
            "build-ai-agent-system": [
                WorkflowStep("design_architecture", {"type": "multi-agent"}),
                WorkflowStep("setup_llm", {"model": "gpt-4"}, depends_on=["design_architecture"]),
                WorkflowStep("implement_agents", {}, depends_on=["setup_llm"]),
                WorkflowStep("setup_memory", {"type": "vector"}, depends_on=["design_architecture"]),
                WorkflowStep("implement_tools", {}, depends_on=["implement_agents"]),
                WorkflowStep("test_system", {}, depends_on=["implement_agents", "setup_memory", "implement_tools"])
            ],
            "migrate-to-cloud": [
                WorkflowStep("assess_current", {}),
                WorkflowStep("choose_provider", {"options": ["aws", "azure", "gcp"]}, depends_on=["assess_current"]),
                WorkflowStep("setup_infrastructure", {}, depends_on=["choose_provider"]),
                WorkflowStep("migrate_data", {}, depends_on=["setup_infrastructure"]),
                WorkflowStep("migrate_services", {}, depends_on=["setup_infrastructure"]),
                WorkflowStep("test_migration", {}, depends_on=["migrate_data", "migrate_services"]),
                WorkflowStep("cutover", {}, depends_on=["test_migration"])
            ],
            "implement-ci-cd": [
                WorkflowStep("setup_version_control", {"provider": "github"}),
                WorkflowStep("configure_ci", {"tool": "github-actions"}, depends_on=["setup_version_control"]),
                WorkflowStep("setup_testing", {}, depends_on=["configure_ci"]),
                WorkflowStep("setup_deployment", {}, depends_on=["configure_ci"]),
                WorkflowStep("configure_monitoring", {}, depends_on=["setup_deployment"]),
                WorkflowStep("test_pipeline", {}, depends_on=["setup_testing", "setup_deployment"])
            ]
        }
        
        return workflows.get(workflow_name, [])
    
    def _get_cached_result(self, skill_name: str, params: Dict[str, Any]) -> Optional[SkillResult]:
        """Get cached result if available and not expired."""
        cache_key = self._make_cache_key(skill_name, params)
        
        if cache_key in self.result_cache:
            cached = self.result_cache[cache_key]
            # Check TTL (simplified - would need timestamp in production)
            cached.cached = True
            return cached
        
        return None
    
    def _cache_result(self, skill_name: str, params: Dict[str, Any], result: SkillResult):
        """Cache skill execution result."""
        cache_key = self._make_cache_key(skill_name, params)
        self.result_cache[cache_key] = result
        
        # Simple cache size management
        if len(self.result_cache) > 1000:
            # Remove oldest entries (simplified - would use LRU in production)
            keys_to_remove = list(self.result_cache.keys())[:100]
            for key in keys_to_remove:
                del self.result_cache[key]
    
    def _make_cache_key(self, skill_name: str, params: Dict[str, Any]) -> str:
        """Create cache key from skill name and params."""
        import hashlib
        import json
        
        params_str = json.dumps(params, sort_keys=True)
        params_hash = hashlib.md5(params_str.encode()).hexdigest()
        return f"{skill_name}:{params_hash}"
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get orchestration statistics."""
        return {
            "cache_size": len(self.result_cache),
            "skills_executed": len(self.execution_stats),
            "average_execution_times": {
                skill: sum(times) / len(times)
                for skill, times in self.execution_stats.items()
            }
        }


# Example usage
if __name__ == "__main__":
    async def main():
        # Create orchestration engine
        engine = ToolOrchestrationEngine()
        
        # Test single skill invocation
        result = await engine.invoke_skill("test_skill", {"param": "value"})
        print(f"Single skill result: {result.to_dict()}")
        
        # Test batch execution
        skills = [
            {"name": "skill1", "params": {"x": 1}},
            {"name": "skill2", "params": {"x": 2}},
            {"name": "skill3", "params": {"x": 3}}
        ]
        batch_results = await engine.invoke_skills_batch(skills)
        print(f"\nBatch results: {len(batch_results)} skills executed")
        
        # Test workflow execution
        workflow_result = await engine.invoke_skill_workflow("ship-saas-mvp")
        print(f"\nWorkflow result: {workflow_result['status']}")
        
        # Get statistics
        stats = engine.get_statistics()
        print(f"\nStatistics: {stats}")
    
    asyncio.run(main())
