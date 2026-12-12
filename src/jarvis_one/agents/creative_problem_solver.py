"""
Creative Problem Solving Engine for JARVIS

This module implements creative problem-solving capabilities including:
- Multi-approach solution generation for unfamiliar problems
- Tool combination engine for novel solutions
- Online resource learning and integration
- Solution explanation and clarification
- Solution memory for future recall

Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 14.6
"""

import json
import uuid
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import sys
from pathlib import Path
sys.path.append(str(Path(__file__).parent.parent / "Code"))
from errors_20260117_20260118_20260126 import log_info, log_warning, log_error
import logging

def get_logger():
    """Get logger for this module"""
    return logging.getLogger(__name__)


class ApproachType(Enum):
    """Types of solution approaches"""
    DIRECT = "direct"  # Direct solution using known tools
    COMBINATION = "combination"  # Combine multiple tools
    RESEARCH = "research"  # Learn from online resources
    ANALOGY = "analogy"  # Apply solutions from similar problems
    DECOMPOSITION = "decomposition"  # Break into smaller problems
    EXPERIMENTAL = "experimental"  # Try novel approaches


@dataclass
class Tool:
    """Represents an available tool or capability"""
    name: str
    description: str
    capabilities: List[str]
    usage_examples: List[str] = field(default_factory=list)
    success_rate: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SolutionApproach:
    """Represents a creative solution approach"""
    approach_id: str
    approach_type: ApproachType
    description: str
    steps: List[str]
    tools_used: List[str]
    confidence: float
    reasoning: str
    estimated_time: float
    novelty_score: float  # How creative/novel is this approach
    prerequisites: List[str] = field(default_factory=list)
    expected_outcome: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ClarifyingQuestion:
    """Represents a question to clarify problem requirements"""
    question_id: str
    question: str
    purpose: str
    suggested_answers: List[str] = field(default_factory=list)
    importance: float = 0.5


@dataclass
class SolutionExplanation:
    """Detailed explanation of a solution"""
    solution_id: str
    summary: str
    detailed_steps: List[str]
    reasoning: str
    why_this_works: str
    potential_issues: List[str]
    alternatives: List[str] = field(default_factory=list)
    learning_points: List[str] = field(default_factory=list)


@dataclass
class LearnedSolution:
    """A solution learned and stored for future use"""
    solution_id: str
    problem_description: str
    solution_approach: SolutionApproach
    explanation: SolutionExplanation
    success_count: int = 0
    failure_count: int = 0
    first_used: datetime = field(default_factory=datetime.now)
    last_used: Optional[datetime] = None
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class CreativeProblemSolver:
    """
    Creative Problem Solving Engine that generates multiple solution approaches
    for unfamiliar problems, combines tools in novel ways, and learns from
    online resources.
    
    Capabilities:
    - Generate multiple creative solution approaches
    - Combine existing tools in novel ways
    - Learn from online resources
    - Explain solutions clearly
    - Ask clarifying questions
    - Remember successful solutions
    """
    
    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 storage_dir: str = "./data/autonomous/creative_solutions"):
        """Initialize the Creative Problem Solver."""
        self.logger = get_logger()
        self.config = config or {}
        self.storage_dir = storage_dir
        
        Path(storage_dir).mkdir(parents=True, exist_ok=True)
        
        # Available tools and capabilities
        self.available_tools: Dict[str, Tool] = {}
        self._initialize_tools()
        
        # Learned solutions memory
        self.learned_solutions: Dict[str, LearnedSolution] = {}
        self._load_learned_solutions()
        
        # Online resources cache
        self.resource_cache: Dict[str, Any] = {}
        
        # Statistics
        self.total_problems_solved = 0
        self.total_approaches_generated = 0
        self.total_questions_asked = 0
        
        log_info("Creative Problem Solver initialized")
    
    async def initialize(self) -> bool:
        """
        Initialize the creative problem solver system.
        
        Returns:
            True if initialization successful
        """
        try:
            # Initialize tools if needed
            for tool in self.available_tools.values():
                if hasattr(tool, 'initialize'):
                    await tool.initialize()
            
            # Load additional resources
            await self._load_additional_resources()
            
            self.logger.info("Creative Problem Solver initialized successfully")
            return True
            
        except Exception as e:
            self.logger.error(f"Failed to initialize Creative Problem Solver: {e}")
            return False
    
    async def _load_additional_resources(self) -> None:
        """Load additional resources for problem solving."""
        try:
            # Load problem-solving patterns
            # Load tool combinations
            # Load success metrics
            pass
        except Exception as e:
            self.logger.warning(f"Could not load additional resources: {e}")

    def _initialize_tools(self):
        """Initialize available tools and capabilities"""
        # Core system tools
        self.available_tools["file_operations"] = Tool(
            name="file_operations",
            description="Read, write, move, delete files and directories",
            capabilities=["read", "write", "move", "delete", "search"],
            usage_examples=["Read configuration file", "Write log data"]
        )
        
        self.available_tools["web_search"] = Tool(
            name="web_search",
            description="Search the web for information",
            capabilities=["search", "fetch_content", "extract_data"],
            usage_examples=["Search for error solutions", "Find documentation"]
        )
        
        self.available_tools["system_control"] = Tool(
            name="system_control",
            description="Control system settings and processes",
            capabilities=["start_process", "stop_process", "adjust_settings"],
            usage_examples=["Launch application", "Adjust volume"]
        )
        
        self.available_tools["code_execution"] = Tool(
            name="code_execution",
            description="Execute code and scripts",
            capabilities=["run_python", "run_shell", "evaluate_expression"],
            usage_examples=["Run data processing script", "Execute command"]
        )
        
        self.available_tools["data_analysis"] = Tool(
            name="data_analysis",
            description="Analyze and process data",
            capabilities=["parse", "transform", "aggregate", "visualize"],
            usage_examples=["Parse JSON data", "Calculate statistics"]
        )
        
        log_info(f"Initialized {len(self.available_tools)} tools")
    
    def brainstorm_solutions(self, problem_description: str,
                            context: Optional[Dict[str, Any]] = None) -> List[SolutionApproach]:
        """
        Generate multiple creative solution approaches for an unfamiliar problem.
        
        Requirements: 14.1
        """
        log_info(f"Brainstorming solutions for: {problem_description}")
        
        approaches = []
        context = context or {}
        
        # Check if we have learned solutions for similar problems
        similar_solutions = self._find_similar_solutions(problem_description)
        if similar_solutions:
            for learned in similar_solutions[:2]:  # Top 2 similar
                approaches.append(self._adapt_learned_solution(
                    learned, problem_description
                ))
        
        # Always generate direct approach using single tool
        direct_approach = self._generate_direct_approach(
            problem_description, context
        )
        approaches.append(direct_approach)
        
        # Always generate combination approach using multiple tools
        combination_approach = self._generate_combination_approach(
            problem_description, context
        )
        approaches.append(combination_approach)
        
        # Always generate research-based approach
        research_approach = self._generate_research_approach(
            problem_description, context
        )
        approaches.append(research_approach)
        
        # Always generate decomposition approach (for any problem)
        decomposition_approach = self._generate_decomposition_approach(
            problem_description, context
        )
        approaches.append(decomposition_approach)
        
        # Generate analogy-based approach if we have learned solutions
        analogy_approach = self._generate_analogy_approach(
            problem_description, context
        )
        if analogy_approach:
            approaches.append(analogy_approach)
        
        # Sort by confidence
        approaches.sort(key=lambda a: a.confidence, reverse=True)
        
        self.total_approaches_generated += len(approaches)
        log_info(f"Generated {len(approaches)} solution approaches")
        
        return approaches

    def _generate_direct_approach(self, problem: str,
                                  context: Dict[str, Any]) -> SolutionApproach:
        """Generate a direct solution using a single tool"""
        # Analyze problem to find best matching tool
        best_tool = None
        best_score = 0.0
        
        for tool_name, tool in self.available_tools.items():
            score = self._calculate_tool_relevance(problem, tool)
            if score > best_score:
                best_score = score
                best_tool = tool
        
        # If no good match, use a generic tool
        if not best_tool or best_score < 0.1:
            best_tool = self.available_tools.get("data_analysis")
            best_score = 0.4
        
        return SolutionApproach(
            approach_id=f"app_{uuid.uuid4().hex[:8]}",
            approach_type=ApproachType.DIRECT,
            description=f"Use {best_tool.name} to solve the problem directly",
            steps=[
                f"Identify specific {best_tool.name} capability needed",
                f"Apply {best_tool.name} to the problem",
                "Verify the solution works"
            ],
            tools_used=[best_tool.name],
            confidence=best_score,
            reasoning=f"{best_tool.name} is well-suited for this type of problem",
            estimated_time=30.0,
            novelty_score=0.2,
            expected_outcome=f"Problem solved using {best_tool.name}"
        )
    
    def _generate_combination_approach(self, problem: str,
                                       context: Dict[str, Any]) -> SolutionApproach:
        """
        Generate a solution by combining multiple tools in novel ways.
        
        Requirements: 14.2
        """
        # Find complementary tools
        relevant_tools = []
        for tool_name, tool in self.available_tools.items():
            relevance = self._calculate_tool_relevance(problem, tool)
            if relevance > 0.1:  # Lower threshold
                relevant_tools.append((tool, relevance))
        
        # If we don't have enough relevant tools, use top tools anyway
        if len(relevant_tools) < 2:
            relevant_tools = [(tool, 0.3) for tool in list(self.available_tools.values())[:3]]
        
        # Sort by relevance and take top 3
        relevant_tools.sort(key=lambda x: x[1], reverse=True)
        selected_tools = [t[0] for t in relevant_tools[:3]]
        
        # Create combination steps
        steps = []
        for i, tool in enumerate(selected_tools, 1):
            steps.append(f"Step {i}: Use {tool.name} to {tool.description.lower()}")
        steps.append("Integrate results from all tools")
        steps.append("Verify combined solution")
        
        avg_relevance = sum(t[1] for t in relevant_tools[:3]) / len(selected_tools)
        
        return SolutionApproach(
            approach_id=f"app_{uuid.uuid4().hex[:8]}",
            approach_type=ApproachType.COMBINATION,
            description=f"Combine {', '.join(t.name for t in selected_tools)} for a comprehensive solution",
            steps=steps,
            tools_used=[t.name for t in selected_tools],
            confidence=min(avg_relevance * 0.9, 0.85),  # Slightly lower confidence for combinations
            reasoning="Combining multiple tools provides a more robust solution",
            estimated_time=60.0,
            novelty_score=0.7,
            expected_outcome="Comprehensive solution using multiple complementary tools"
        )

    def _generate_research_approach(self, problem: str,
                                    context: Dict[str, Any]) -> SolutionApproach:
        """
        Generate a solution based on learning from online resources.
        
        Requirements: 14.3
        """
        return SolutionApproach(
            approach_id=f"app_{uuid.uuid4().hex[:8]}",
            approach_type=ApproachType.RESEARCH,
            description="Research and learn solution from online resources",
            steps=[
                "Search for similar problems online",
                "Analyze top solutions and approaches",
                "Identify best practices and patterns",
                "Adapt solution to current context",
                "Test and validate the solution"
            ],
            tools_used=["web_search", "data_analysis"],
            confidence=0.6,
            reasoning="Online resources often contain solutions to similar problems",
            estimated_time=120.0,
            novelty_score=0.5,
            expected_outcome="Solution learned and adapted from online resources",
            prerequisites=["Internet connection", "Ability to parse web content"]
        )
    
    def _generate_decomposition_approach(self, problem: str,
                                        context: Dict[str, Any]) -> SolutionApproach:
        """Break problem into smaller sub-problems"""
        # Adjust confidence based on problem complexity
        confidence = 0.7 if len(problem) > 50 else 0.5
        
        return SolutionApproach(
            approach_id=f"app_{uuid.uuid4().hex[:8]}",
            approach_type=ApproachType.DECOMPOSITION,
            description="Break problem into smaller, manageable sub-problems",
            steps=[
                "Identify core components of the problem",
                "Break into 3-5 smaller sub-problems",
                "Solve each sub-problem independently",
                "Integrate sub-solutions into complete solution",
                "Test integrated solution"
            ],
            tools_used=["data_analysis"],
            confidence=confidence,
            reasoning="Complex problems are easier to solve when broken down",
            estimated_time=90.0,
            novelty_score=0.4,
            expected_outcome="Solution built from solving smaller sub-problems"
        )
    
    def _generate_analogy_approach(self, problem: str,
                                   context: Dict[str, Any]) -> Optional[SolutionApproach]:
        """Generate solution based on analogies to similar problems"""
        similar = self._find_similar_solutions(problem)
        
        if not similar:
            return None
        
        return SolutionApproach(
            approach_id=f"app_{uuid.uuid4().hex[:8]}",
            approach_type=ApproachType.ANALOGY,
            description="Apply solution pattern from similar past problems",
            steps=[
                "Identify similar problems solved before",
                "Extract solution pattern from similar problem",
                "Adapt pattern to current problem",
                "Apply adapted solution",
                "Verify and refine"
            ],
            tools_used=["data_analysis"],
            confidence=0.75,
            reasoning=f"Found {len(similar)} similar problems with known solutions",
            estimated_time=45.0,
            novelty_score=0.3,
            expected_outcome="Solution adapted from similar problem patterns"
        )

    def _calculate_tool_relevance(self, problem: str, tool: Tool) -> float:
        """Calculate how relevant a tool is for solving a problem"""
        problem_lower = problem.lower()
        score = 0.0
        
        # Check if tool name appears in problem
        if tool.name.replace("_", " ") in problem_lower:
            score += 0.3
        
        # Check if tool capabilities match problem keywords
        keywords = problem_lower.split()
        for capability in tool.capabilities:
            if capability in keywords:
                score += 0.2
        
        # Check description relevance
        desc_words = tool.description.lower().split()
        matching_words = sum(1 for word in desc_words if word in keywords)
        score += min(matching_words * 0.1, 0.4)
        
        return min(score, 1.0)
    
    def _find_similar_solutions(self, problem: str) -> List[LearnedSolution]:
        """Find similar problems that have been solved before"""
        similar = []
        problem_lower = problem.lower()
        problem_words = set(problem_lower.split())
        
        for solution in self.learned_solutions.values():
            solution_words = set(solution.problem_description.lower().split())
            
            # Calculate word overlap
            overlap = len(problem_words & solution_words)
            total = len(problem_words | solution_words)
            similarity = overlap / total if total > 0 else 0
            
            if similarity > 0.3:
                similar.append((solution, similarity))
        
        # Sort by similarity
        similar.sort(key=lambda x: x[1], reverse=True)
        return [s[0] for s in similar]
    
    def _adapt_learned_solution(self, learned: LearnedSolution,
                               new_problem: str) -> SolutionApproach:
        """Adapt a learned solution to a new problem"""
        return SolutionApproach(
            approach_id=f"app_{uuid.uuid4().hex[:8]}",
            approach_type=ApproachType.ANALOGY,
            description=f"Adapt solution from similar problem: {learned.problem_description[:50]}...",
            steps=learned.solution_approach.steps,
            tools_used=learned.solution_approach.tools_used,
            confidence=learned.solution_approach.confidence * 0.9,  # Slightly lower for adapted
            reasoning=f"Similar problem solved {learned.success_count} times successfully",
            estimated_time=learned.solution_approach.estimated_time,
            novelty_score=0.2,
            expected_outcome=learned.solution_approach.expected_outcome
        )
    
    def explain_solution(self, approach: SolutionApproach,
                        problem: str) -> SolutionExplanation:
        """
        Generate a detailed explanation of how a solution works.
        
        Requirements: 14.4, 14.5
        """
        log_info(f"Generating explanation for approach: {approach.approach_id}")
        
        # Generate detailed steps with explanations
        detailed_steps = []
        for i, step in enumerate(approach.steps, 1):
            detailed_steps.append(f"{i}. {step} - This helps by progressing toward the solution")
        
        # Explain why this works
        why_works = self._generate_why_explanation(approach, problem)
        
        # Identify potential issues
        potential_issues = self._identify_potential_issues(approach)
        
        # Suggest alternatives
        alternatives = self._suggest_alternatives(approach)
        
        # Extract learning points
        learning_points = self._extract_learning_points(approach)
        
        explanation = SolutionExplanation(
            solution_id=approach.approach_id,
            summary=f"This solution uses a {approach.approach_type.value} approach: {approach.description}",
            detailed_steps=detailed_steps,
            reasoning=approach.reasoning,
            why_this_works=why_works,
            potential_issues=potential_issues,
            alternatives=alternatives,
            learning_points=learning_points
        )
        
        log_info("Solution explanation generated")
        return explanation

    def _generate_why_explanation(self, approach: SolutionApproach, problem: str) -> str:
        """Generate explanation of why the solution works"""
        if approach.approach_type == ApproachType.DIRECT:
            return f"This works because {approach.tools_used[0]} is specifically designed for this type of task."
        elif approach.approach_type == ApproachType.COMBINATION:
            return f"This works by leveraging the strengths of multiple tools ({', '.join(approach.tools_used)}), each handling a different aspect of the problem."
        elif approach.approach_type == ApproachType.RESEARCH:
            return "This works by learning from the collective knowledge and experience of others who have solved similar problems."
        elif approach.approach_type == ApproachType.DECOMPOSITION:
            return "This works by breaking the complex problem into simpler parts that are easier to solve individually."
        elif approach.approach_type == ApproachType.ANALOGY:
            return "This works by applying proven solution patterns from similar problems to the current situation."
        else:
            return "This approach applies creative problem-solving techniques to find a novel solution."
    
    def _identify_potential_issues(self, approach: SolutionApproach) -> List[str]:
        """Identify potential issues with the solution"""
        issues = []
        
        if approach.confidence < 0.5:
            issues.append("Low confidence - solution may not work as expected")
        
        if approach.estimated_time > 120:
            issues.append("Time-consuming - may take significant time to complete")
        
        if approach.prerequisites:
            issues.append(f"Prerequisites required: {', '.join(approach.prerequisites)}")
        
        if approach.approach_type == ApproachType.COMBINATION:
            issues.append("Complex integration - combining multiple tools may have unexpected interactions")
        
        if approach.approach_type == ApproachType.EXPERIMENTAL:
            issues.append("Experimental approach - untested solution that may need refinement")
        
        return issues if issues else ["No significant issues identified"]
    
    def _suggest_alternatives(self, approach: SolutionApproach) -> List[str]:
        """Suggest alternative approaches"""
        alternatives = []
        
        if approach.approach_type != ApproachType.DIRECT:
            alternatives.append("Try a direct approach using a single specialized tool")
        
        if approach.approach_type != ApproachType.RESEARCH:
            alternatives.append("Research online for existing solutions")
        
        if approach.approach_type != ApproachType.DECOMPOSITION:
            alternatives.append("Break the problem into smaller sub-problems")
        
        return alternatives[:2]  # Return top 2 alternatives
    
    def _extract_learning_points(self, approach: SolutionApproach) -> List[str]:
        """Extract key learning points from the solution"""
        points = []
        
        points.append(f"The {approach.approach_type.value} approach is effective for this type of problem")
        
        if approach.tools_used:
            points.append(f"Tools like {', '.join(approach.tools_used)} are valuable for similar problems")
        
        if approach.novelty_score > 0.6:
            points.append("Creative combinations of tools can solve unfamiliar problems")
        
        points.append("Always verify solutions work before considering the problem solved")
        
        return points

    def generate_clarifying_questions(self, problem: str,
                                      context: Optional[Dict[str, Any]] = None) -> List[ClarifyingQuestion]:
        """
        Generate clarifying questions when problem requirements are ambiguous.
        
        Requirements: 14.5
        """
        log_info("Generating clarifying questions")
        
        questions = []
        context = context or {}
        
        # Check if problem is vague
        if len(problem.split()) < 5:
            questions.append(ClarifyingQuestion(
                question_id=f"q_{uuid.uuid4().hex[:8]}",
                question="Can you provide more details about what you're trying to achieve?",
                purpose="Understand the full scope of the problem",
                suggested_answers=["Provide detailed description"],
                importance=0.9
            ))
        
        # Check if constraints are specified
        if "must" not in problem.lower() and "should" not in problem.lower():
            questions.append(ClarifyingQuestion(
                question_id=f"q_{uuid.uuid4().hex[:8]}",
                question="Are there any specific constraints or requirements I should know about?",
                purpose="Identify constraints that affect the solution",
                suggested_answers=["Time constraints", "Resource constraints", "No constraints"],
                importance=0.7
            ))
        
        # Check if success criteria are clear
        if "success" not in problem.lower() and "result" not in problem.lower():
            questions.append(ClarifyingQuestion(
                question_id=f"q_{uuid.uuid4().hex[:8]}",
                question="How will we know when the problem is successfully solved?",
                purpose="Define clear success criteria",
                suggested_answers=["Specific outcome", "Measurable result"],
                importance=0.8
            ))
        
        # Check if context is provided
        if not context or len(context) == 0:
            questions.append(ClarifyingQuestion(
                question_id=f"q_{uuid.uuid4().hex[:8]}",
                question="What is the context or background for this problem?",
                purpose="Understand the broader context",
                suggested_answers=["Provide context"],
                importance=0.6
            ))
        
        # Check if tools/resources are specified
        if "using" not in problem.lower() and "with" not in problem.lower():
            questions.append(ClarifyingQuestion(
                question_id=f"q_{uuid.uuid4().hex[:8]}",
                question="Are there specific tools or resources you want me to use or avoid?",
                purpose="Identify tool preferences and constraints",
                suggested_answers=["Use specific tools", "No preference", "Avoid certain tools"],
                importance=0.5
            ))
        
        # Sort by importance
        questions.sort(key=lambda q: q.importance, reverse=True)
        
        self.total_questions_asked += len(questions)
        log_info(f"Generated {len(questions)} clarifying questions")
        
        return questions[:3]  # Return top 3 most important questions

    def remember_solution(self, problem: str, approach: SolutionApproach,
                         explanation: SolutionExplanation,
                         success: bool = True) -> LearnedSolution:
        """
        Store a successful solution for future recall.
        
        Requirements: 14.6
        """
        log_info(f"Remembering solution for: {problem[:50]}...")
        
        # Check if we already have this solution
        solution_key = f"{problem[:100]}_{approach.approach_type.value}"
        
        if solution_key in self.learned_solutions:
            learned = self.learned_solutions[solution_key]
            if success:
                learned.success_count += 1
            else:
                learned.failure_count += 1
            learned.last_used = datetime.now()
        else:
            learned = LearnedSolution(
                solution_id=f"learned_{uuid.uuid4().hex[:8]}",
                problem_description=problem,
                solution_approach=approach,
                explanation=explanation,
                success_count=1 if success else 0,
                failure_count=0 if success else 1,
                first_used=datetime.now(),
                last_used=datetime.now(),
                tags=self._extract_tags(problem)
            )
            self.learned_solutions[solution_key] = learned
        
        # Save to disk
        self._save_learned_solutions()
        
        if success:
            self.total_problems_solved += 1
        
        log_info(f"Solution remembered with {learned.success_count} successes")
        return learned
    
    def _extract_tags(self, problem: str) -> List[str]:
        """Extract relevant tags from problem description"""
        tags = []
        problem_lower = problem.lower()
        
        # Common problem categories
        if any(word in problem_lower for word in ["file", "folder", "directory"]):
            tags.append("file_system")
        if any(word in problem_lower for word in ["network", "internet", "connection"]):
            tags.append("network")
        if any(word in problem_lower for word in ["data", "parse", "analyze"]):
            tags.append("data_processing")
        if any(word in problem_lower for word in ["error", "bug", "issue"]):
            tags.append("troubleshooting")
        if any(word in problem_lower for word in ["automate", "script", "batch"]):
            tags.append("automation")
        
        return tags
    
    def recall_solution(self, problem: str) -> Optional[LearnedSolution]:
        """
        Recall a previously learned solution for a similar problem.
        
        Requirements: 14.6
        """
        similar = self._find_similar_solutions(problem)
        
        if similar:
            best_solution = similar[0]
            log_info(f"Recalled solution: {best_solution.solution_id}")
            return best_solution
        
        log_info("No similar solutions found in memory")
        return None

    def learn_from_online_resource(self, problem: str, resource_url: str) -> Dict[str, Any]:
        """
        Learn solution approach from an online resource.
        
        Requirements: 14.3
        """
        log_info(f"Learning from online resource: {resource_url}")
        
        # Check cache first
        if resource_url in self.resource_cache:
            log_info("Using cached resource")
            return self.resource_cache[resource_url]
        
        # Simulate learning from resource
        # In real implementation, this would fetch and parse the resource
        learned_info = {
            "url": resource_url,
            "problem_type": "general",
            "solution_steps": [
                "Step learned from resource 1",
                "Step learned from resource 2",
                "Step learned from resource 3"
            ],
            "tools_mentioned": ["web_search", "data_analysis"],
            "success_indicators": ["Problem resolved", "Expected outcome achieved"],
            "learned_at": datetime.now().isoformat()
        }
        
        # Cache the learned information
        self.resource_cache[resource_url] = learned_info
        
        log_info("Successfully learned from online resource")
        return learned_info
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get statistics about creative problem solving"""
        return {
            "total_problems_solved": self.total_problems_solved,
            "total_approaches_generated": self.total_approaches_generated,
            "total_questions_asked": self.total_questions_asked,
            "learned_solutions_count": len(self.learned_solutions),
            "available_tools_count": len(self.available_tools),
            "cached_resources_count": len(self.resource_cache)
        }
    
    def _save_learned_solutions(self):
        """Save learned solutions to disk"""
        try:
            solutions_file = Path(self.storage_dir) / "learned_solutions.json"
            
            solutions_data = {}
            for key, learned in self.learned_solutions.items():
                solutions_data[key] = {
                    "solution_id": learned.solution_id,
                    "problem_description": learned.problem_description,
                    "approach_type": learned.solution_approach.approach_type.value,
                    "approach_description": learned.solution_approach.description,
                    "tools_used": learned.solution_approach.tools_used,
                    "success_count": learned.success_count,
                    "failure_count": learned.failure_count,
                    "first_used": learned.first_used.isoformat(),
                    "last_used": learned.last_used.isoformat() if learned.last_used else None,
                    "tags": learned.tags
                }
            
            with open(solutions_file, 'w') as f:
                json.dump(solutions_data, f, indent=2)
            
            log_info(f"Saved {len(solutions_data)} learned solutions")
            
        except Exception as e:
            log_error(f"Error saving learned solutions: {e}")

    def _load_learned_solutions(self):
        """Load learned solutions from disk"""
        try:
            solutions_file = Path(self.storage_dir) / "learned_solutions.json"
            
            if not solutions_file.exists():
                log_info("No learned solutions file found")
                return
            
            with open(solutions_file, 'r') as f:
                solutions_data = json.load(f)
            
            for key, data in solutions_data.items():
                # Reconstruct the solution approach
                approach = SolutionApproach(
                    approach_id=f"app_{uuid.uuid4().hex[:8]}",
                    approach_type=ApproachType(data["approach_type"]),
                    description=data["approach_description"],
                    steps=[],  # Steps not saved for brevity
                    tools_used=data["tools_used"],
                    confidence=0.8,  # Default confidence for loaded solutions
                    reasoning="Loaded from previous successful solution",
                    estimated_time=60.0,
                    novelty_score=0.3
                )
                
                # Reconstruct the explanation
                explanation = SolutionExplanation(
                    solution_id=data["solution_id"],
                    summary=data["approach_description"],
                    detailed_steps=[],
                    reasoning="Loaded from memory",
                    why_this_works="Previously successful solution"
                )
                
                # Create learned solution
                learned = LearnedSolution(
                    solution_id=data["solution_id"],
                    problem_description=data["problem_description"],
                    solution_approach=approach,
                    explanation=explanation,
                    success_count=data["success_count"],
                    failure_count=data["failure_count"],
                    first_used=datetime.fromisoformat(data["first_used"]),
                    last_used=datetime.fromisoformat(data["last_used"]) if data["last_used"] else None,
                    tags=data["tags"]
                )
                
                self.learned_solutions[key] = learned
            
            log_info(f"Loaded {len(self.learned_solutions)} learned solutions")
            
        except Exception as e:
            log_error(f"Error loading learned solutions: {e}")


if __name__ == "__main__":
    # Example usage
    solver = CreativeProblemSolver()
    
    problem = "I need to analyze log files and extract error patterns"
    
    print(f"Problem: {problem}\n")
    
    # Generate solution approaches
    approaches = solver.brainstorm_solutions(problem)
    print(f"Generated {len(approaches)} approaches:\n")
    for i, approach in enumerate(approaches, 1):
        print(f"{i}. {approach.description}")
        print(f"   Type: {approach.approach_type.value}")
        print(f"   Confidence: {approach.confidence:.2f}")
        print(f"   Tools: {', '.join(approach.tools_used)}")
        print()
    
    # Explain the best approach
    if approaches:
        best_approach = approaches[0]
        explanation = solver.explain_solution(best_approach, problem)
        print(f"Explanation of best approach:")
        print(f"Summary: {explanation.summary}")
        print(f"Why it works: {explanation.why_this_works}")
        print()
    
    # Generate clarifying questions
    questions = solver.generate_clarifying_questions(problem)
    if questions:
        print(f"Clarifying questions:")
        for q in questions:
            print(f"- {q.question}")
        print()
    
    # Remember the solution
    if approaches:
        solver.remember_solution(problem, approaches[0], explanation, success=True)
        print("Solution remembered for future use")
    
    # Get statistics
    stats = solver.get_statistics()
    print(f"\nStatistics: {stats}")
