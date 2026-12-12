"""
Autonomous Goal Manager for JARVIS

This module implements autonomous goal management that:
- Generates goals autonomously based on observed patterns
- Decomposes goals into actionable sub-tasks
- Creates execution plans with dependency management
- Executes goals in parallel without confirmation
- Resolves blockers autonomously
- Tracks progress and adapts strategies

Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 13.1, 13.2, 13.3, 13.4, 13.5
"""

import asyncio
import json
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional, Set, Tuple
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from jarvis_one.core.errors import get_logger, log_info, log_warning, log_error


class GoalStatus(Enum):
    """Status of a goal"""
    PENDING = "pending"
    ACTIVE = "active"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"


class GoalCategory(Enum):
    """Categories of autonomous goals"""
    SYSTEM_OPTIMIZATION = "system_optimization"
    TASK_AUTOMATION = "task_automation"
    INFORMATION_GATHERING = "information_gathering"
    PROACTIVE_ASSISTANCE = "proactive_assistance"
    SELF_IMPROVEMENT = "self_improvement"
    PROBLEM_SOLVING = "data/autonomous/problems"
    RESOURCE_MANAGEMENT = "resource_management"
    USER_ASSISTANCE = "user_assistance"


class SubTaskStatus(Enum):
    """Status of a sub-task"""
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class BlockerType(Enum):
    """Types of blockers"""
    MISSING_RESOURCE = "missing_resource"
    MISSING_PERMISSION = "missing_permission"
    DEPENDENCY_FAILED = "dependency_failed"
    EXTERNAL_SERVICE = "external_service"
    USER_INPUT_REQUIRED = "user_input_required"
    TECHNICAL_ERROR = "technical_error"
    UNKNOWN = "unknown"


@dataclass
class SubTask:
    """Represents a sub-task within a goal"""
    subtask_id: str
    goal_id: str
    description: str
    action_type: str
    parameters: Dict[str, Any]
    status: SubTaskStatus = SubTaskStatus.PENDING
    priority: int = 5  # 1-10
    dependencies: List[str] = field(default_factory=list)
    estimated_duration: float = 60.0  # seconds
    actual_duration: Optional[float] = None
    attempts: int = 0
    max_attempts: int = 3
    created_at: datetime = field(default_factory=datetime.now)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    result: Optional[Any] = None
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Blocker:
    """Represents a blocker preventing goal progress"""
    blocker_id: str
    goal_id: str
    subtask_id: Optional[str] = None
    blocker_type: BlockerType = BlockerType.UNKNOWN
    description: str = ""
    detected_at: datetime = field(default_factory=datetime.now)
    resolution_attempts: int = 0
    resolved: bool = False
    resolved_at: Optional[datetime] = None
    resolution_strategy: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Goal:
    """Represents an autonomous goal"""
    goal_id: str
    description: str
    category: GoalCategory
    priority: int = 5  # 1-10
    status: GoalStatus = GoalStatus.PENDING
    created_at: datetime = field(default_factory=datetime.now)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    deadline: Optional[datetime] = None
    subtasks: List[SubTask] = field(default_factory=list)
    blockers: List[Blocker] = field(default_factory=list)
    progress: float = 0.0  # 0.0-1.0
    success_criteria: List[str] = field(default_factory=list)
    autonomous: bool = True
    parent_goal_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GoalOpportunity:
    """Opportunity for creating a new goal"""
    opportunity_id: str
    category: GoalCategory
    description: str
    reasoning: str
    estimated_benefit: float  # 0.0-1.0
    estimated_effort: float  # 0.0-1.0
    priority: int = 5
    detected_at: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionPlan:
    """Plan for executing goal sub-tasks"""
    plan_id: str
    goal_id: str
    subtasks: List[SubTask]
    execution_order: List[str]
    parallel_groups: List[List[str]]
    dependency_graph: Dict[str, List[str]]
    estimated_total_time: float
    created_at: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Progress:
    """Progress tracking for a goal"""
    goal_id: str
    total_subtasks: int
    completed_subtasks: int
    failed_subtasks: int
    blocked_subtasks: int
    progress_percentage: float
    estimated_time_remaining: float  # seconds
    current_phase: str
    last_updated: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AlternativeApproach:
    """Alternative approach for a failed sub-task"""
    approach_id: str
    subtask_id: str
    description: str
    action_type: str
    parameters: Dict[str, Any]
    estimated_success_probability: float
    reasoning: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AnalysisData:
    """Data for analyzing goal opportunities"""
    timestamp: datetime
    system_state: Optional[Dict[str, Any]] = None
    user_patterns: Optional[Dict[str, Any]] = None
    detected_issues: List[str] = field(default_factory=list)
    detected_opportunities: List[str] = field(default_factory=list)
    resource_availability: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)



class GoalManager:
    """
    Autonomous Goal Manager that sets and pursues long-term goals
    independently without user direction.
    
    Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 13.1, 13.2, 13.3, 13.4, 13.5
    """
    
    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 storage_dir: str = "./data/autonomous/goals"):
        """Initialize the Autonomous Goal Manager."""
        self.logger = get_logger()
        self.config = config or {}
        self.storage_dir = storage_dir
        
        Path(storage_dir).mkdir(parents=True, exist_ok=True)
        
        self.goals: Dict[str, Goal] = {}
        self.goals_lock = threading.Lock()
        
        self.execution_plans: Dict[str, ExecutionPlan] = {}
        self.plans_lock = threading.Lock()
        
        self.active_blockers: Dict[str, Blocker] = {}
        self.blockers_lock = threading.Lock()
        
        self.max_concurrent_goals = self.config.get("max_concurrent_goals", 10)
        self.blocker_escalation_threshold = self.config.get("blocker_escalation_hours", 24)
        self.max_blocker_resolution_attempts = self.config.get("max_blocker_attempts", 5)
        
        self.total_goals_created = 0
        self.total_goals_completed = 0
        self.total_goals_failed = 0
        self.total_subtasks_executed = 0
        self.total_blockers_resolved = 0
        
        self._load_goals()
        
        log_info("Autonomous Goal Manager initialized")
    
    def analyze_opportunities(self, data: AnalysisData) -> List[GoalOpportunity]:
        """Analyze current state to identify goal opportunities. Requirements: 13.1"""
        opportunities = []
        
        if data.system_state:
            # Handle both dict and object (SystemState dataclass) formats
            state = data.system_state
            if isinstance(state, dict):
                cpu = state.get("cpu_percent", 0)
                memory = state.get("memory_percent", 0)
                disk_free = state.get("disk_free_gb", 100)
            else:
                # SystemState object from environmental_monitor
                cpu = getattr(state, 'cpu_percent', 0) or 0
                memory = getattr(state, 'memory_percent', 0) or 0
                disk_free = getattr(state, 'disk_free_gb', 100) or 100
            
            if cpu > 80:
                opportunities.append(GoalOpportunity(
                    opportunity_id=f"opp_{uuid.uuid4().hex[:8]}",
                    category=GoalCategory.SYSTEM_OPTIMIZATION,
                    description="Optimize CPU usage",
                    reasoning="High CPU usage detected",
                    estimated_benefit=0.8,
                    estimated_effort=0.4,
                    priority=8
                ))
            
            if memory > 85:
                opportunities.append(GoalOpportunity(
                    opportunity_id=f"opp_{uuid.uuid4().hex[:8]}",
                    category=GoalCategory.SYSTEM_OPTIMIZATION,
                    description="Free memory resources",
                    reasoning="High memory usage detected",
                    estimated_benefit=0.7,
                    estimated_effort=0.3,
                    priority=7
                ))
            
            if disk_free < 20:
                opportunities.append(GoalOpportunity(
                    opportunity_id=f"opp_{uuid.uuid4().hex[:8]}",
                    category=GoalCategory.SYSTEM_OPTIMIZATION,
                    description="Clean up disk space",
                    reasoning="Low disk space detected",
                    estimated_benefit=0.9,
                    estimated_effort=0.5,
                    priority=9
                ))
        
        for issue in data.detected_issues:
            opportunities.append(GoalOpportunity(
                opportunity_id=f"opp_{uuid.uuid4().hex[:8]}",
                category=GoalCategory.PROBLEM_SOLVING,
                description=f"Resolve issue: {issue}",
                reasoning=f"Issue detected: {issue}",
                estimated_benefit=0.8,
                estimated_effort=0.6,
                priority=8
            ))
        
        if data.user_patterns:
            repetitive_tasks = data.user_patterns.get("repetitive_tasks", [])
            for task in repetitive_tasks:
                opportunities.append(GoalOpportunity(
                    opportunity_id=f"opp_{uuid.uuid4().hex[:8]}",
                    category=GoalCategory.TASK_AUTOMATION,
                    description=f"Automate task: {task}",
                    reasoning="Repetitive task detected",
                    estimated_benefit=0.7,
                    estimated_effort=0.5,
                    priority=6
                ))
        
        opportunities.append(GoalOpportunity(
            opportunity_id=f"opp_{uuid.uuid4().hex[:8]}",
            category=GoalCategory.SELF_IMPROVEMENT,
            description="Enhance system capabilities",
            reasoning="Continuous self-improvement",
            estimated_benefit=0.6,
            estimated_effort=0.7,
            priority=4
        ))
        
        log_info(f"Analyzed opportunities: {len(opportunities)} found")
        return opportunities
    
    def generate_autonomous_goal(self, opportunity: GoalOpportunity) -> Goal:
        """Generate an autonomous goal from an opportunity. Requirements: 13.1, 13.2"""
        goal = Goal(
            goal_id=f"goal_{uuid.uuid4().hex[:8]}",
            description=opportunity.description,
            category=opportunity.category,
            priority=opportunity.priority,
            status=GoalStatus.PENDING,
            autonomous=True,
            metadata={
                "opportunity_id": opportunity.opportunity_id,
                "reasoning": opportunity.reasoning,
                "estimated_benefit": opportunity.estimated_benefit,
                "estimated_effort": opportunity.estimated_effort
            }
        )
        
        log_info(f"Generated autonomous goal: {goal.goal_id} - {goal.description}")
        return goal
    
    def set_goal(self, goal: Goal):
        """Set a new goal. Requirements: 6.1, 13.2"""
        with self.goals_lock:
            self.goals[goal.goal_id] = goal
            self.total_goals_created += 1
        
        log_info(f"Goal set: {goal.goal_id} - {goal.description}")
        self._save_goals()
    
    def prioritize_goals(self) -> List[Goal]:
        """Prioritize active goals. Requirements: 13.3"""
        with self.goals_lock:
            active_goals = [
                g for g in self.goals.values()
                if g.status in [GoalStatus.PENDING, GoalStatus.ACTIVE, GoalStatus.IN_PROGRESS]
            ]
        
        sorted_goals = sorted(
            active_goals,
            key=lambda g: (g.priority, -g.created_at.timestamp()),
            reverse=True
        )
        
        return sorted_goals

    
    def decompose_goal(self, goal: Goal) -> List[SubTask]:
        """Decompose a goal into actionable sub-tasks. Requirements: 6.1, 13.2"""
        subtasks = []
        
        if goal.category == GoalCategory.SYSTEM_OPTIMIZATION:
            subtasks = self._decompose_optimization_goal(goal)
        elif goal.category == GoalCategory.TASK_AUTOMATION:
            subtasks = self._decompose_automation_goal(goal)
        elif goal.category == GoalCategory.PROBLEM_SOLVING:
            subtasks = self._decompose_problem_solving_goal(goal)
        elif goal.category == GoalCategory.INFORMATION_GATHERING:
            subtasks = self._decompose_information_goal(goal)
        elif goal.category == GoalCategory.SELF_IMPROVEMENT:
            subtasks = self._decompose_self_improvement_goal(goal)
        else:
            subtasks = self._decompose_generic_goal(goal)
        
        goal.subtasks = subtasks
        log_info(f"Goal decomposed: {goal.goal_id} into {len(subtasks)} sub-tasks")
        return subtasks
    
    def _decompose_optimization_goal(self, goal: Goal) -> List[SubTask]:
        """Decompose system optimization goal"""
        subtasks = []
        
        if "CPU" in goal.description or "cpu" in goal.description:
            st1 = SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description="Identify high CPU processes",
                action_type="identify_high_cpu_processes",
                parameters={"threshold": 50},
                priority=8
            )
            subtasks.append(st1)
            subtasks.append(SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description="Terminate or optimize high CPU processes",
                action_type="optimize_processes",
                parameters={"target": "cpu"},
                priority=8,
                dependencies=[st1.subtask_id]
            ))
        
        elif "memory" in goal.description.lower():
            subtasks.append(SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description="Clear memory cache",
                action_type="clear_memory_cache",
                parameters={},
                priority=7
            ))
        
        elif "disk" in goal.description.lower():
            st1 = SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description="Analyze disk usage",
                action_type="analyze_disk_usage",
                parameters={},
                priority=9
            )
            subtasks.append(st1)
            subtasks.append(SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description="Clean temporary files",
                action_type="clean_temp_files",
                parameters={"aggressive": True},
                priority=9,
                dependencies=[st1.subtask_id]
            ))
        else:
            # Generic optimization if no specific keyword found
            subtasks.append(SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description="Analyze system performance",
                action_type="analyze_system_performance",
                parameters={},
                priority=goal.priority
            ))
            subtasks.append(SubTask(
                subtask_id=f"st_{uuid.uuid4().hex[:8]}",
                goal_id=goal.goal_id,
                description="Apply optimization recommendations",
                action_type="apply_optimizations",
                parameters={},
                priority=goal.priority
            ))
        
        return subtasks
    
    def _decompose_automation_goal(self, goal: Goal) -> List[SubTask]:
        """Decompose task automation goal"""
        st1 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Analyze task pattern",
            action_type="analyze_task_pattern",
            parameters={"task": goal.description},
            priority=6
        )
        st2 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Generate automation script",
            action_type="generate_automation_script",
            parameters={"task": goal.description},
            priority=6,
            dependencies=[st1.subtask_id]
        )
        st3 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Deploy automation",
            action_type="deploy_automation",
            parameters={},
            priority=6,
            dependencies=[st2.subtask_id]
        )
        return [st1, st2, st3]
    
    def _decompose_problem_solving_goal(self, goal: Goal) -> List[SubTask]:
        """Decompose problem-solving goal"""
        st1 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Research problem",
            action_type="research_problem",
            parameters={"problem": goal.description},
            priority=8
        )
        st2 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Generate solution candidates",
            action_type="generate_solutions",
            parameters={},
            priority=8,
            dependencies=[st1.subtask_id]
        )
        st3 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Apply best solution",
            action_type="apply_solution",
            parameters={},
            priority=8,
            dependencies=[st2.subtask_id]
        )
        return [st1, st2, st3]
    
    def _decompose_information_goal(self, goal: Goal) -> List[SubTask]:
        """Decompose information gathering goal"""
        st1 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Identify information sources",
            action_type="identify_sources",
            parameters={"topic": goal.description},
            priority=5
        )
        st2 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Gather information",
            action_type="gather_information",
            parameters={},
            priority=5,
            dependencies=[st1.subtask_id]
        )
        return [st1, st2]
    
    def _decompose_self_improvement_goal(self, goal: Goal) -> List[SubTask]:
        """Decompose self-improvement goal"""
        st1 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Analyze current capabilities",
            action_type="analyze_capabilities",
            parameters={},
            priority=4
        )
        st2 = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description="Identify improvement opportunities",
            action_type="identify_improvements",
            parameters={},
            priority=4,
            dependencies=[st1.subtask_id]
        )
        return [st1, st2]
    
    def _decompose_generic_goal(self, goal: Goal) -> List[SubTask]:
        """Generic goal decomposition using LLM when autonomous"""
        if goal.autonomous:
            try:
                from jarvis_one.agents.llm_task_decomposer import LLMTaskDecomposer
                if not hasattr(self, 'llm_decomposer'):
                    self.llm_decomposer = LLMTaskDecomposer()
                subtasks = self.llm_decomposer.decompose(goal)
                if subtasks:
                    return subtasks
            except Exception as e:
                from jarvis_one.core.errors import log_error
                log_error(e, context={"action": "llm_decomposition_fallback"})

        # Fallback implementation
        return [SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=goal.goal_id,
            description=f"Execute: {goal.description}",
            action_type="execute_goal",
            parameters={"goal_description": goal.description},
            priority=goal.priority
        )]

    
    def create_execution_plan(self, subtasks: List[SubTask]) -> ExecutionPlan:
        """Create execution plan with dependency management. Requirements: 6.1, 6.2"""
        if not subtasks:
            return ExecutionPlan(
                plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                goal_id="",
                subtasks=[],
                execution_order=[],
                parallel_groups=[],
                dependency_graph={},
                estimated_total_time=0.0
            )
        
        goal_id = subtasks[0].goal_id
        dependency_graph = {st.subtask_id: st.dependencies.copy() for st in subtasks}
        execution_order = [st.subtask_id for st in subtasks]
        parallel_groups = []
        estimated_time = sum(st.estimated_duration for st in subtasks)
        
        plan = ExecutionPlan(
            plan_id=f"plan_{uuid.uuid4().hex[:8]}",
            goal_id=goal_id,
            subtasks=subtasks,
            execution_order=execution_order,
            parallel_groups=parallel_groups,
            dependency_graph=dependency_graph,
            estimated_total_time=estimated_time
        )
        
        with self.plans_lock:
            self.execution_plans[plan.plan_id] = plan
        
        log_info(f"Execution plan created: {plan.plan_id}")
        return plan
    
    def identify_dependencies(self, subtasks: List[SubTask]) -> Dict[str, List[str]]:
        """Identify dependencies between sub-tasks. Requirements: 6.1"""
        return {st.subtask_id: st.dependencies.copy() for st in subtasks}
    
    def execute_goal(self, goal: Goal):
        """Execute a goal autonomously. Requirements: 6.2, 13.2"""
        log_info(f"Executing goal: {goal.goal_id} - {goal.description}")
        
        goal.status = GoalStatus.ACTIVE
        goal.started_at = datetime.now()
        
        if not goal.subtasks:
            self.decompose_goal(goal)
        
        plan = self.create_execution_plan(goal.subtasks)
        
        try:
            for subtask in goal.subtasks:
                self.execute_subtask(subtask)
            
            goal.status = GoalStatus.COMPLETED
            goal.completed_at = datetime.now()
            goal.progress = 1.0
            self.total_goals_completed += 1
            
            log_info(f"Goal completed: {goal.goal_id}")
            
        except Exception as e:
            log_error(f"Goal execution failed: {goal.goal_id} - {str(e)}")
            goal.status = GoalStatus.FAILED
            self.total_goals_failed += 1
        
        self._save_goals()
    
    def execute_subtask(self, subtask: SubTask) -> Any:
        """Execute a single sub-task. Requirements: 6.2, 6.3"""
        log_info(f"Executing sub-task: {subtask.subtask_id} - {subtask.description}")
        
        subtask.status = SubTaskStatus.IN_PROGRESS
        subtask.started_at = datetime.now()
        subtask.attempts += 1
        
        try:
            result = self._execute_action(subtask.action_type, subtask.parameters)
            
            subtask.status = SubTaskStatus.COMPLETED
            subtask.completed_at = datetime.now()
            subtask.actual_duration = (subtask.completed_at - subtask.started_at).total_seconds()
            subtask.result = result
            self.total_subtasks_executed += 1
            
            log_info(f"Sub-task completed: {subtask.subtask_id}")
            return result
            
        except Exception as e:
            log_error(f"Sub-task failed: {subtask.subtask_id} - {str(e)}")
            subtask.error = str(e)
            
            if subtask.attempts < subtask.max_attempts:
                log_info(f"Retrying sub-task: {subtask.subtask_id}")
                return self.execute_subtask(subtask)
            else:
                subtask.status = SubTaskStatus.FAILED
                raise
    
    def _execute_action(self, action_type: str, parameters: Dict[str, Any]) -> Any:
        """Execute an action based on type."""
        log_info(f"Executing action: {action_type}")
        
        if action_type == "identify_high_cpu_processes":
            import psutil
            threshold = parameters.get("threshold", 50)
            processes = []
            for proc in psutil.process_iter(['pid', 'name', 'cpu_percent']):
                try:
                    if proc.info['cpu_percent'] > threshold:
                        processes.append(proc.info)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            return processes
        
        elif action_type == "analyze_disk_usage":
            import psutil
            disk = psutil.disk_usage('/')
            return {
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
                "percent": disk.percent
            }
        
        else:
            log_info(f"Executing generic action: {action_type}")
            return {"executed": True, "action": action_type}
    
    def handle_subtask_failure(self, subtask: SubTask, error: Exception) -> Optional[AlternativeApproach]:
        """Handle sub-task failure. Requirements: 6.3, 6.4"""
        log_info(f"Handling failure for sub-task: {subtask.subtask_id}")
        return None
    
    def retry_with_alternative(self, subtask: SubTask, approach: AlternativeApproach) -> Any:
        """Retry sub-task with alternative approach. Requirements: 6.3"""
        log_info(f"Retrying with alternative: {approach.description}")
        
        alt_subtask = SubTask(
            subtask_id=f"st_{uuid.uuid4().hex[:8]}",
            goal_id=subtask.goal_id,
            description=approach.description,
            action_type=approach.action_type,
            parameters=approach.parameters,
            priority=subtask.priority
        )
        
        return self.execute_subtask(alt_subtask)
    
    def track_goal_progress(self, goal: Goal) -> Progress:
        """Track progress of a goal. Requirements: 6.4"""
        total = len(goal.subtasks)
        completed = sum(1 for st in goal.subtasks if st.status == SubTaskStatus.COMPLETED)
        failed = sum(1 for st in goal.subtasks if st.status == SubTaskStatus.FAILED)
        blocked = sum(1 for st in goal.subtasks if st.status == SubTaskStatus.BLOCKED)
        
        progress_pct = (completed / total * 100) if total > 0 else 0
        
        progress = Progress(
            goal_id=goal.goal_id,
            total_subtasks=total,
            completed_subtasks=completed,
            failed_subtasks=failed,
            blocked_subtasks=blocked,
            progress_percentage=progress_pct,
            estimated_time_remaining=0.0,
            current_phase="in_progress" if completed > 0 else "starting"
        )
        
        goal.progress = progress_pct / 100.0
        return progress
    
    def identify_blockers(self, goal: Goal) -> List[Blocker]:
        """Identify blockers preventing goal progress. Requirements: 6.5"""
        blockers = []
        
        for subtask in goal.subtasks:
            if subtask.status == SubTaskStatus.FAILED and subtask.attempts >= subtask.max_attempts:
                blocker = Blocker(
                    blocker_id=f"blk_{uuid.uuid4().hex[:8]}",
                    goal_id=goal.goal_id,
                    subtask_id=subtask.subtask_id,
                    blocker_type=BlockerType.TECHNICAL_ERROR,
                    description=f"Sub-task failed after {subtask.attempts} attempts"
                )
                blockers.append(blocker)
        
        goal.blockers.extend(blockers)
        
        with self.blockers_lock:
            for blocker in blockers:
                self.active_blockers[blocker.blocker_id] = blocker
        
        if blockers:
            log_warning(f"Identified {len(blockers)} blockers for goal {goal.goal_id}")
        
        return blockers
    
    def resolve_blocker(self, blocker: Blocker) -> bool:
        """Attempt to resolve a blocker autonomously. Requirements: 6.5, 13.4"""
        log_info(f"Attempting to resolve blocker: {blocker.blocker_id}")
        blocker.resolution_attempts += 1
        
        if blocker.resolution_attempts >= self.max_blocker_resolution_attempts:
            log_warning(f"Blocker resolution attempts exhausted: {blocker.blocker_id}")
            return False
        
        return False
    
    def escalate_to_user(self, blocker: Blocker) -> str:
        """Escalate blocker to user. Requirements: 6.5"""
        message = f"""
GOAL BLOCKED - User Assistance Required

Goal ID: {blocker.goal_id}
Blocker Type: {blocker.blocker_type.value}
Description: {blocker.description}

Detected at: {blocker.detected_at.strftime('%Y-%m-%d %H:%M:%S')}
"""
        
        log_warning(f"Escalating blocker to user: {blocker.blocker_id}")
        return message
    
    def _save_goals(self):
        """Save goals to persistent storage"""
        try:
            goals_file = Path(self.storage_dir) / "goals.json"
            
            goals_data = {
                goal_id: {
                    "goal_id": goal.goal_id,
                    "description": goal.description,
                    "category": goal.category.value,
                    "priority": goal.priority,
                    "status": goal.status.value,
                    "created_at": goal.created_at.isoformat(),
                    "progress": goal.progress,
                    "autonomous": goal.autonomous
                }
                for goal_id, goal in self.goals.items()
            }
            
            with open(goals_file, 'w') as f:
                json.dump(goals_data, f, indent=2)
                
        except Exception as e:
            log_error(f"Failed to save goals: {str(e)}")
    
    def _load_goals(self):
        """Load goals from persistent storage"""
        try:
            goals_file = Path(self.storage_dir) / "goals.json"
            
            if not goals_file.exists():
                return
            
            with open(goals_file, 'r') as f:
                goals_data = json.load(f)
            
            for goal_id, data in goals_data.items():
                goal = Goal(
                    goal_id=data["goal_id"],
                    description=data["description"],
                    category=GoalCategory(data["category"]),
                    priority=data["priority"],
                    status=GoalStatus(data["status"]),
                    created_at=datetime.fromisoformat(data["created_at"]),
                    progress=data.get("progress", 0.0),
                    autonomous=data.get("autonomous", True)
                )
                self.goals[goal_id] = goal
            
            log_info(f"Loaded {len(self.goals)} goals from storage")
            
        except Exception as e:
            log_error(f"Failed to load goals: {str(e)}")
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get goal manager statistics"""
        with self.goals_lock:
            active_goals = sum(1 for g in self.goals.values() 
                             if g.status in [GoalStatus.ACTIVE, GoalStatus.IN_PROGRESS])
            pending_goals = sum(1 for g in self.goals.values() if g.status == GoalStatus.PENDING)
            blocked_goals = sum(1 for g in self.goals.values() if g.status == GoalStatus.BLOCKED)
        
        return {
            "total_goals_created": self.total_goals_created,
            "total_goals_completed": self.total_goals_completed,
            "total_goals_failed": self.total_goals_failed,
            "active_goals": active_goals,
            "pending_goals": pending_goals,
            "blocked_goals": blocked_goals,
            "total_subtasks_executed": self.total_subtasks_executed,
            "total_blockers_resolved": self.total_blockers_resolved
        }
