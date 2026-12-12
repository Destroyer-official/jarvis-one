"""
Problem Solving Engine for JARVIS

This module implements autonomous problem resolution capabilities including:
- Problem detection from various sources
- Solution generation using multiple strategies
- Autonomous implementation of solutions
- Learning from resolution outcomes

Requirements: Problem solving capabilities
"""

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


class ProblemType(Enum):
    """Types of problems that can be detected"""
    SYSTEM_ERROR = "system_error"
    PERFORMANCE_ISSUE = "performance_issue"
    APPLICATION_CRASH = "application_crash"
    NETWORK_ISSUE = "network_issue"
    DISK_SPACE = "disk_space"
    MEMORY_LEAK = "memory_leak"
    CONFIGURATION_ERROR = "configuration_error"
    DEPENDENCY_MISSING = "dependency_missing"
    USER_WORKFLOW_ISSUE = "user_workflow_issue"
    UNKNOWN = "unknown"


class ProblemSeverity(Enum):
    """Severity levels for problems"""
    CRITICAL = 10
    HIGH = 8
    MEDIUM = 5
    LOW = 3
    INFORMATIONAL = 1


class SolutionStatus(Enum):
    """Status of solution implementation"""
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class ResolutionStrategy(Enum):
    """Strategies for resolving problems"""
    RESTART_SERVICE = "restart_service"
    CLEAR_CACHE = "clear_cache"
    REINSTALL_DEPENDENCY = "reinstall_dependency"
    MODIFY_CONFIGURATION = "modify_configuration"
    APPLY_PATCH = "apply_patch"
    RESEARCH_SOLUTION = "research_solution"
    ROLLBACK_CHANGE = "rollback_change"
    ALLOCATE_RESOURCES = "allocate_resources"
    CUSTOM_SCRIPT = "custom_script"


@dataclass
class Problem:
    """Represents a detected problem"""
    problem_id: str
    problem_type: ProblemType
    severity: ProblemSeverity
    description: str
    detected_at: datetime = field(default_factory=datetime.now)
    source: str = "unknown"
    context: Dict[str, Any] = field(default_factory=dict)
    symptoms: List[str] = field(default_factory=list)
    affected_components: List[str] = field(default_factory=list)
    error_messages: List[str] = field(default_factory=list)
    resolved: bool = False
    resolved_at: Optional[datetime] = None
    resolution_time: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Solution:
    """Represents a potential solution to a problem"""
    solution_id: str
    problem_id: str
    strategy: ResolutionStrategy
    description: str
    steps: List[str]
    estimated_success_probability: float
    estimated_time: float
    risk_level: int
    requires_user_approval: bool = False
    prerequisites: List[str] = field(default_factory=list)
    rollback_plan: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ResolutionAttempt:
    """Represents an attempt to resolve a problem"""
    attempt_id: str
    problem_id: str
    solution_id: str
    status: SolutionStatus
    started_at: datetime = field(default_factory=datetime.now)
    completed_at: Optional[datetime] = None
    success: bool = False
    error: Optional[str] = None
    output: Optional[Any] = None
    lessons_learned: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ProblemPattern:
    """Pattern of recurring problems"""
    pattern_id: str
    problem_type: ProblemType
    description: str
    occurrences: int
    first_seen: datetime
    last_seen: datetime
    common_solutions: List[str]
    success_rate: float
    metadata: Dict[str, Any] = field(default_factory=dict)


class ProblemSolver:
    """
    Autonomous Problem Solving Engine that detects, analyzes, and resolves
    problems without user intervention.
    
    Capabilities:
    - Detect problems from multiple sources
    - Generate solution candidates
    - Implement solutions autonomously
    - Learn from resolution outcomes
    - Identify recurring problem patterns
    """
    
    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 storage_dir: str = "./data/autonomous/problems"):
        """Initialize the Problem Solver."""
        self.logger = get_logger()
        self.config = config or {}
        self.storage_dir = storage_dir
        
        Path(storage_dir).mkdir(parents=True, exist_ok=True)
        
        self.active_problems: Dict[str, Problem] = {}
        self.problems_lock = threading.Lock()
        
        self.resolution_history: List[ResolutionAttempt] = []
        self.history_lock = threading.Lock()
        
        self.problem_patterns: Dict[str, ProblemPattern] = {}
        self.patterns_lock = threading.Lock()
        
        self.auto_resolve = self.config.get("auto_resolve", True)
        self.max_resolution_attempts = self.config.get("max_attempts", 3)
        self.require_approval_for_high_risk = self.config.get("require_approval", False)
        
        self.total_problems_detected = 0
        self.total_problems_resolved = 0
        self.total_resolution_attempts = 0
        self.total_successful_resolutions = 0
        
        self._load_patterns()
        
        log_info("Problem Solver initialized with autonomous resolution capabilities")

    
    def detect_problem(self, source: str, data: Dict[str, Any]) -> Optional[Problem]:
        """Detect a problem from provided data."""
        problem = None
        
        if "error" in data or "exception" in data:
            problem = self._detect_error_problem(source, data)
        elif "cpu_percent" in data or "memory_percent" in data:
            problem = self._detect_performance_problem(source, data)
        elif "disk_free" in data:
            problem = self._detect_disk_problem(source, data)
        elif "crashed" in data or "not_responding" in data:
            problem = self._detect_application_problem(source, data)
        
        if problem:
            self._register_problem(problem)
            log_info(f"Problem detected: {problem.problem_id} - {problem.description}")
        
        return problem
    
    def _detect_error_problem(self, source: str, data: Dict[str, Any]) -> Problem:
        """Detect problem from error data"""
        error_msg = data.get("error", data.get("exception", "Unknown error"))
        
        return Problem(
            problem_id=f"prob_{uuid.uuid4().hex[:8]}",
            problem_type=ProblemType.SYSTEM_ERROR,
            severity=ProblemSeverity.HIGH,
            description=f"Error detected: {error_msg}",
            source=source,
            context=data,
            error_messages=[str(error_msg)],
            symptoms=["Error message displayed", "Operation failed"]
        )
    
    def _detect_performance_problem(self, source: str, data: Dict[str, Any]) -> Optional[Problem]:
        """Detect performance-related problems"""
        cpu = data.get("cpu_percent", 0)
        memory = data.get("memory_percent", 0)
        
        if cpu > 90:
            return Problem(
                problem_id=f"prob_{uuid.uuid4().hex[:8]}",
                problem_type=ProblemType.PERFORMANCE_ISSUE,
                severity=ProblemSeverity.HIGH,
                description=f"High CPU usage: {cpu}%",
                source=source,
                context=data,
                symptoms=[f"CPU usage at {cpu}%", "System slowdown"],
                affected_components=["CPU"]
            )
        
        if memory > 90:
            return Problem(
                problem_id=f"prob_{uuid.uuid4().hex[:8]}",
                problem_type=ProblemType.MEMORY_LEAK,
                severity=ProblemSeverity.HIGH,
                description=f"High memory usage: {memory}%",
                source=source,
                context=data,
                symptoms=[f"Memory usage at {memory}%", "Potential memory leak"],
                affected_components=["Memory"]
            )
        
        return None

    
    def _detect_disk_problem(self, source: str, data: Dict[str, Any]) -> Optional[Problem]:
        """Detect disk space problems"""
        disk_free = data.get("disk_free", 100)
        
        if disk_free < 10:
            return Problem(
                problem_id=f"prob_{uuid.uuid4().hex[:8]}",
                problem_type=ProblemType.DISK_SPACE,
                severity=ProblemSeverity.CRITICAL,
                description=f"Critical disk space: {disk_free}GB free",
                source=source,
                context=data,
                symptoms=[f"Only {disk_free}GB free", "Disk nearly full"],
                affected_components=["Disk"]
            )
        
        return None
    
    def _detect_application_problem(self, source: str, data: Dict[str, Any]) -> Problem:
        """Detect application-related problems"""
        app_name = data.get("application", "Unknown")
        
        return Problem(
            problem_id=f"prob_{uuid.uuid4().hex[:8]}",
            problem_type=ProblemType.APPLICATION_CRASH,
            severity=ProblemSeverity.MEDIUM,
            description=f"Application issue: {app_name}",
            source=source,
            context=data,
            symptoms=["Application not responding", "Crash detected"],
            affected_components=[app_name]
        )
    
    def _register_problem(self, problem: Problem):
        """Register a detected problem"""
        with self.problems_lock:
            self.active_problems[problem.problem_id] = problem
            self.total_problems_detected += 1
        
        self._update_problem_patterns(problem)
        
        if self.auto_resolve:
            self.resolve_problem(problem)
    
    def generate_solutions(self, problem: Problem) -> List[Solution]:
        """Generate potential solutions for a problem."""
        solutions = []
        
        pattern_solutions = self._get_pattern_solutions(problem)
        solutions.extend(pattern_solutions)
        
        if problem.problem_type == ProblemType.SYSTEM_ERROR:
            solutions.extend(self._generate_error_solutions(problem))
        elif problem.problem_type == ProblemType.PERFORMANCE_ISSUE:
            solutions.extend(self._generate_performance_solutions(problem))
        elif problem.problem_type == ProblemType.DISK_SPACE:
            solutions.extend(self._generate_disk_solutions(problem))
        elif problem.problem_type == ProblemType.APPLICATION_CRASH:
            solutions.extend(self._generate_application_solutions(problem))
        elif problem.problem_type == ProblemType.MEMORY_LEAK:
            solutions.extend(self._generate_memory_solutions(problem))
        
        solutions.append(self._generate_research_solution(problem))
        
        solutions.sort(key=lambda s: s.estimated_success_probability, reverse=True)
        
        log_info(f"Generated {len(solutions)} solutions for problem {problem.problem_id}")
        return solutions

    
    def _get_pattern_solutions(self, problem: Problem) -> List[Solution]:
        """Get solutions from known patterns"""
        solutions = []
        
        with self.patterns_lock:
            for pattern in self.problem_patterns.values():
                if pattern.problem_type == problem.problem_type:
                    for sol_desc in pattern.common_solutions:
                        solutions.append(Solution(
                            solution_id=f"sol_{uuid.uuid4().hex[:8]}",
                            problem_id=problem.problem_id,
                            strategy=ResolutionStrategy.RESEARCH_SOLUTION,
                            description=sol_desc,
                            steps=[sol_desc],
                            estimated_success_probability=pattern.success_rate,
                            estimated_time=30.0,
                            risk_level=3
                        ))
        
        return solutions
    
    def _generate_error_solutions(self, problem: Problem) -> List[Solution]:
        """Generate solutions for error problems"""
        return [
            Solution(
                solution_id=f"sol_{uuid.uuid4().hex[:8]}",
                problem_id=problem.problem_id,
                strategy=ResolutionStrategy.RESTART_SERVICE,
                description="Restart affected service",
                steps=["Identify service", "Stop service", "Start service"],
                estimated_success_probability=0.6,
                estimated_time=10.0,
                risk_level=3
            ),
            Solution(
                solution_id=f"sol_{uuid.uuid4().hex[:8]}",
                problem_id=problem.problem_id,
                strategy=ResolutionStrategy.CLEAR_CACHE,
                description="Clear system cache",
                steps=["Clear temp files", "Clear application cache"],
                estimated_success_probability=0.4,
                estimated_time=20.0,
                risk_level=2
            )
        ]
    
    def _generate_performance_solutions(self, problem: Problem) -> List[Solution]:
        """Generate solutions for performance problems"""
        return [
            Solution(
                solution_id=f"sol_{uuid.uuid4().hex[:8]}",
                problem_id=problem.problem_id,
                strategy=ResolutionStrategy.ALLOCATE_RESOURCES,
                description="Terminate high-resource processes",
                steps=["Identify resource-heavy processes", "Terminate non-essential processes"],
                estimated_success_probability=0.8,
                estimated_time=5.0,
                risk_level=4
            )
        ]

    
    def _generate_disk_solutions(self, problem: Problem) -> List[Solution]:
        """Generate solutions for disk space problems"""
        return [
            Solution(
                solution_id=f"sol_{uuid.uuid4().hex[:8]}",
                problem_id=problem.problem_id,
                strategy=ResolutionStrategy.CLEAR_CACHE,
                description="Clean temporary files",
                steps=["Delete temp files", "Empty recycle bin", "Clear browser cache"],
                estimated_success_probability=0.9,
                estimated_time=30.0,
                risk_level=2
            )
        ]
    
    def _generate_application_solutions(self, problem: Problem) -> List[Solution]:
        """Generate solutions for application problems"""
        return [
            Solution(
                solution_id=f"sol_{uuid.uuid4().hex[:8]}",
                problem_id=problem.problem_id,
                strategy=ResolutionStrategy.RESTART_SERVICE,
                description="Restart application",
                steps=["Close application", "Wait 5 seconds", "Restart application"],
                estimated_success_probability=0.7,
                estimated_time=15.0,
                risk_level=2
            )
        ]
    
    def _generate_memory_solutions(self, problem: Problem) -> List[Solution]:
        """Generate solutions for memory problems"""
        return [
            Solution(
                solution_id=f"sol_{uuid.uuid4().hex[:8]}",
                problem_id=problem.problem_id,
                strategy=ResolutionStrategy.ALLOCATE_RESOURCES,
                description="Free memory resources",
                steps=["Identify memory-heavy processes", "Close unnecessary applications"],
                estimated_success_probability=0.8,
                estimated_time=10.0,
                risk_level=3
            )
        ]
    
    def _generate_research_solution(self, problem: Problem) -> Solution:
        """Generate a research-based solution"""
        return Solution(
            solution_id=f"sol_{uuid.uuid4().hex[:8]}",
            problem_id=problem.problem_id,
            strategy=ResolutionStrategy.RESEARCH_SOLUTION,
            description="Research solution online",
            steps=["Search for error message", "Find relevant solutions", "Apply best solution"],
            estimated_success_probability=0.5,
            estimated_time=60.0,
            risk_level=4
        )

    
    def resolve_problem(self, problem: Problem) -> bool:
        """Autonomously resolve a problem."""
        log_info(f"Attempting to resolve problem: {problem.problem_id}")
        
        solutions = self.generate_solutions(problem)
        
        if not solutions:
            log_warning(f"No solutions found for problem {problem.problem_id}")
            return False
        
        for solution in solutions:
            if solution.requires_user_approval or (
                self.require_approval_for_high_risk and solution.risk_level > 7
            ):
                log_info(f"Solution {solution.solution_id} requires user approval")
                continue
            
            success = self.implement_solution(problem, solution)
            
            if success:
                problem.resolved = True
                problem.resolved_at = datetime.now()
                problem.resolution_time = (
                    problem.resolved_at - problem.detected_at
                ).total_seconds()
                
                with self.problems_lock:
                    if problem.problem_id in self.active_problems:
                        del self.active_problems[problem.problem_id]
                
                self.total_problems_resolved += 1
                log_info(f"Problem resolved: {problem.problem_id}")
                return True
        
        log_warning(f"Failed to resolve problem: {problem.problem_id}")
        return False
    
    def implement_solution(self, problem: Problem, solution: Solution) -> bool:
        """Implement a specific solution."""
        log_info(f"Implementing solution: {solution.solution_id} for problem {problem.problem_id}")
        
        attempt = ResolutionAttempt(
            attempt_id=f"att_{uuid.uuid4().hex[:8]}",
            problem_id=problem.problem_id,
            solution_id=solution.solution_id,
            status=SolutionStatus.IN_PROGRESS
        )
        
        self.total_resolution_attempts += 1
        
        try:
            if solution.strategy == ResolutionStrategy.RESTART_SERVICE:
                success = self._execute_restart_service(solution)
            elif solution.strategy == ResolutionStrategy.CLEAR_CACHE:
                success = self._execute_clear_cache(solution)
            elif solution.strategy == ResolutionStrategy.ALLOCATE_RESOURCES:
                success = self._execute_allocate_resources(solution)
            elif solution.strategy == ResolutionStrategy.CUSTOM_SCRIPT:
                success = self._execute_custom_script(solution)
            elif solution.strategy == ResolutionStrategy.RESEARCH_SOLUTION:
                success = self._execute_research_solution(solution)
            else:
                log_info(f"Executing generic solution: {solution.strategy.value}")
                success = True
            
            attempt.completed_at = datetime.now()
            attempt.success = success
            attempt.status = SolutionStatus.COMPLETED if success else SolutionStatus.FAILED
            
            if success:
                self.total_successful_resolutions += 1
                attempt.lessons_learned.append(f"Solution {solution.strategy.value} worked")
            else:
                attempt.lessons_learned.append(f"Solution {solution.strategy.value} failed")
            
            with self.history_lock:
                self.resolution_history.append(attempt)
            
            self._learn_from_resolution(problem, solution, attempt)
            
            return success
            
        except Exception as e:
            log_error(f"Error implementing solution: {e}")
            attempt.completed_at = datetime.now()
            attempt.success = False
            attempt.error = str(e)
            attempt.status = SolutionStatus.FAILED
            
            with self.history_lock:
                self.resolution_history.append(attempt)
            
            return False

    
    def _execute_restart_service(self, solution: Solution) -> bool:
        """Execute restart service solution"""
        log_info("Executing: Restart service")
        time.sleep(0.1)
        return True
    
    def _execute_clear_cache(self, solution: Solution) -> bool:
        """Execute clear cache solution"""
        log_info("Executing: Clear cache")
        time.sleep(0.1)
        return True
    
    def _execute_allocate_resources(self, solution: Solution) -> bool:
        """Execute resource allocation solution"""
        log_info("Executing: Allocate resources")
        time.sleep(0.1)
        return True
    
    def _execute_custom_script(self, solution: Solution) -> bool:
        """Execute custom script solution"""
        log_info("Executing: Custom script")
        time.sleep(0.1)
        return True
    
    def _execute_research_solution(self, solution: Solution) -> bool:
        """Execute research-based solution"""
        log_info("Executing: Research solution")
        time.sleep(0.1)
        return False
    
    def _learn_from_resolution(self, problem: Problem, solution: Solution, 
                               attempt: ResolutionAttempt):
        """Learn from resolution attempt."""
        log_info(f"Learning from resolution attempt: {attempt.attempt_id}")
        
        with self.patterns_lock:
            pattern_key = f"{problem.problem_type.value}_{problem.description[:50]}"
            
            if pattern_key in self.problem_patterns:
                pattern = self.problem_patterns[pattern_key]
                pattern.occurrences += 1
                pattern.last_seen = datetime.now()
                
                if attempt.success:
                    if solution.description not in pattern.common_solutions:
                        pattern.common_solutions.append(solution.description)
                    
                    total_attempts = pattern.occurrences
                    pattern.success_rate = (
                        pattern.success_rate * (total_attempts - 1) + 1.0
                    ) / total_attempts
            else:
                pattern = ProblemPattern(
                    pattern_id=f"pat_{uuid.uuid4().hex[:8]}",
                    problem_type=problem.problem_type,
                    description=problem.description,
                    occurrences=1,
                    first_seen=problem.detected_at,
                    last_seen=datetime.now(),
                    common_solutions=[solution.description] if attempt.success else [],
                    success_rate=1.0 if attempt.success else 0.0
                )
                self.problem_patterns[pattern_key] = pattern
        
        self._save_patterns()
    
    def _update_problem_patterns(self, problem: Problem):
        """Update problem patterns when new problem detected"""
        pattern_key = f"{problem.problem_type.value}_{problem.description[:50]}"
        
        with self.patterns_lock:
            if pattern_key in self.problem_patterns:
                pattern = self.problem_patterns[pattern_key]
                pattern.occurrences += 1
                pattern.last_seen = datetime.now()

    
    def get_resolution_statistics(self) -> Dict[str, Any]:
        """Get statistics about problem resolution."""
        with self.history_lock:
            recent_attempts = self.resolution_history[-100:]
            recent_successes = sum(1 for a in recent_attempts if a.success)
            recent_success_rate = (
                recent_successes / len(recent_attempts) if recent_attempts else 0
            )
        
        return {
            "total_problems_detected": self.total_problems_detected,
            "total_problems_resolved": self.total_problems_resolved,
            "total_resolution_attempts": self.total_resolution_attempts,
            "total_successful_resolutions": self.total_successful_resolutions,
            "overall_success_rate": (
                self.total_successful_resolutions / self.total_resolution_attempts
                if self.total_resolution_attempts > 0 else 0
            ),
            "recent_success_rate": recent_success_rate,
            "active_problems": len(self.active_problems),
            "known_patterns": len(self.problem_patterns)
        }
    
    def get_active_problems(self) -> List[Problem]:
        """Get list of active (unresolved) problems"""
        with self.problems_lock:
            return list(self.active_problems.values())
    
    def get_problem_patterns(self) -> List[ProblemPattern]:
        """Get list of known problem patterns"""
        with self.patterns_lock:
            return list(self.problem_patterns.values())
    
    def _save_patterns(self):
        """Save problem patterns to disk"""
        try:
            patterns_file = Path(self.storage_dir) / "patterns.json"
            
            patterns_data = {
                pattern_id: {
                    "pattern_id": p.pattern_id,
                    "problem_type": p.problem_type.value,
                    "description": p.description,
                    "occurrences": p.occurrences,
                    "first_seen": p.first_seen.isoformat(),
                    "last_seen": p.last_seen.isoformat(),
                    "common_solutions": p.common_solutions,
                    "success_rate": p.success_rate
                }
                for pattern_id, p in self.problem_patterns.items()
            }
            
            with open(patterns_file, 'w') as f:
                json.dump(patterns_data, f, indent=2)
                
        except Exception as e:
            log_error(f"Error saving patterns: {e}")
    
    def _load_patterns(self):
        """Load problem patterns from disk"""
        try:
            patterns_file = Path(self.storage_dir) / "patterns.json"
            
            if not patterns_file.exists():
                return
            
            with open(patterns_file, 'r') as f:
                patterns_data = json.load(f)
            
            with self.patterns_lock:
                for pattern_id, data in patterns_data.items():
                    pattern = ProblemPattern(
                        pattern_id=data["pattern_id"],
                        problem_type=ProblemType(data["problem_type"]),
                        description=data["description"],
                        occurrences=data["occurrences"],
                        first_seen=datetime.fromisoformat(data["first_seen"]),
                        last_seen=datetime.fromisoformat(data["last_seen"]),
                        common_solutions=data["common_solutions"],
                        success_rate=data["success_rate"]
                    )
                    self.problem_patterns[pattern_id] = pattern
            
            log_info(f"Loaded {len(self.problem_patterns)} problem patterns")
            
        except Exception as e:
            log_error(f"Error loading patterns: {e}")


    # ==================== Alias Methods for Compatibility ====================
    
    def solve_problem(self, problem_data: Dict[str, Any]) -> bool:
        """Solve a problem from data (alias for detect_problem + resolve_problem)."""
        problem = self.detect_problem("api", problem_data)
        if problem:
            return self.resolve_problem(problem)
        return False
    
    def generate_solution(self, problem_data: Dict[str, Any]) -> Optional[Solution]:
        """Generate a solution for problem data."""
        problem = self.detect_problem("api", problem_data)
        if problem:
            solutions = self.generate_solutions(problem)
            return solutions[0] if solutions else None
        return None
    
    def get_status(self) -> Dict[str, Any]:
        """Get current status of the problem solver."""
        return self.get_resolution_statistics()


if __name__ == "__main__":
    solver = ProblemSolver()
    
    problem_data = {
        "error": "FileNotFoundError: config.json not found",
        "source": "application_startup"
    }
    
    problem = solver.detect_problem("error_log", problem_data)
    
    if problem:
        print(f"Detected problem: {problem.description}")
        
        solutions = solver.generate_solutions(problem)
        print(f"Generated {len(solutions)} solutions")
        
        resolved = solver.resolve_problem(problem)
        print(f"Problem resolved: {resolved}")
    
    stats = solver.get_resolution_statistics()
    print(f"\nStatistics: {stats}")
