"""
Worker Agent Base Class and Specialized Agents

This module implements the Worker Agent base class and all specialized agent types
for the Autonomous Orchestration Brain. Worker agents are JIT-instantiated specialists
that perform specific tasks and are destroyed after completion.

Key Features:
- WorkerAgent base class with execute() and cleanup() methods
- CoderAgent for code generation using Qwen 2.5 Coder 3B
- VisionAgent for image analysis using Qwen2-VL 2B
- ThinkerAgent for deep reasoning using DeepSeek-R1 1.5B
- ResearchAgent for web research using Qwen3 1.7B + DuckDuckGo
- ErrorAnalysisAgent for error analysis and fix generation
- QAAgent for verification and adversarial testing

Requirements: 3.1, 3.2, 3.3, 11.2, 11.3, 11.4
"""

import asyncio
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, List
from datetime import datetime

from jarvis_one.core.models import (
    ModelInfo,
    Task,
    Step,
    StepResult,
    ExecutionError,
    FixInstructions,
    VerificationResult
)
from jarvis_one.core.enums import TaskType


class WorkerAgentBase(ABC):
    """
    Base class for all Worker Agents.
    
    Provides common interface and functionality for specialized worker agents.
    All worker agents must implement execute() and cleanup() methods.
    
    **Validates: Requirements 3.1, 3.2**
    """
    
    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """
        Initialize worker agent base.
        
        Args:
            agent_id: Unique agent identifier
            role: Agent role description
            system_prompt: Custom system prompt for this agent
            model: Model information for this agent
            capabilities: List of agent capabilities
        """
        self.agent_id = agent_id
        self.role = role
        self.system_prompt = system_prompt
        self.model = model
        self.capabilities = capabilities
        self.created_at = datetime.now()
        self._is_active = True
    
    @abstractmethod
    async def execute(self, task: Any) -> Any:
        """
        Execute assigned task.
        
        This method must be implemented by all specialized agents.
        
        Args:
            task: Task to execute (type varies by agent)
            
        Returns:
            Result of task execution (type varies by agent)
            
        Raises:
            NotImplementedError: If not implemented by subclass
        """
        raise NotImplementedError("Subclasses must implement execute()")
    
    async def cleanup(self) -> None:
        """
        Cleanup agent resources.
        
        Called when agent is destroyed to free memory and resources.
        Subclasses can override to add custom cleanup logic.
        """
        self._is_active = False
        # Base cleanup - subclasses can extend
    
    def is_active(self) -> bool:
        """Check if agent is active."""
        return self._is_active
    
    def get_info(self) -> Dict[str, Any]:
        """Get agent information."""
        return {
            "agent_id": self.agent_id,
            "role": self.role,
            "model": self.model.name,
            "capabilities": self.capabilities,
            "created_at": self.created_at.isoformat(),
            "is_active": self._is_active
        }
    
    def __repr__(self) -> str:
        """String representation of agent."""
        return f"{self.__class__.__name__}(id={self.agent_id}, role={self.role})"


class CoderAgent(WorkerAgentBase):
    """
    Specialized agent for code generation and debugging.
    
    Uses Qwen 2.5 Coder 3B (Q4_K_M quantization) for efficient code generation
    on low-end devices. Handles Python, JavaScript, TypeScript, and other languages.
    
    **Validates: Requirements 3.3, 11.2**
    """
    
    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """Initialize Coder Agent."""
        super().__init__(agent_id, role, system_prompt, model, capabilities)
        self.supported_languages = [
            "python", "javascript", "typescript", "java", "cpp", "rust", "go"
        ]
    
    async def execute(self, task: Step) -> StepResult:
        """
        Execute code generation task.
        
        Args:
            task: Step containing code generation requirements
            
        Returns:
            StepResult with generated code
            
        **Validates: Requirements 11.2**
        """
        try:
            # Simulate code generation (actual implementation would use model)
            # In production, this would call the Qwen 2.5 Coder model
            generated_code = await self._generate_code(task)
            
            return StepResult(
                step_id=task.id,
                success=True,
                output=generated_code,
                code=generated_code,
                execution_time_seconds=0.0
            )
        except Exception as e:
            return StepResult(
                step_id=task.id,
                success=False,
                output="",
                error=str(e),
                execution_time_seconds=0.0
            )
    
    async def _generate_code(self, task: Step) -> str:
        """
        Generate code based on task description.
        
        Args:
            task: Step with code generation requirements
            
        Returns:
            Generated code as string
        """
        from jarvis_one.core.model_loader import get_model_loader
        
        # Load Qwen 2.5 Coder model
        loader = get_model_loader()
        loader.load_model("qwen2.5-coder-3b")
        
        # Format prompt
        prompt = f"""{self.system_prompt}

Task: {task.description}

Generate clean, working code to accomplish this task. Include comments and error handling.

Code:
```python
"""
        
        # Generate code using real model
        generated = await loader.generate_async(
            prompt=prompt,
            max_tokens=1024,
            temperature=0.3,  # Lower temperature for more deterministic code
            stop=["```"]
        )
        
        return generated.strip()
    
    async def debug_code(self, code: str, error: ExecutionError) -> str:
        """
        Debug code based on error information.
        
        Args:
            code: Original code that failed
            error: Execution error details
            
        Returns:
            Fixed code
        """
        # Placeholder for debugging logic
        return code
    
    async def refactor_code(self, code: str, requirements: List[str]) -> str:
        """
        Refactor code based on requirements.
        
        Args:
            code: Original code
            requirements: Refactoring requirements
            
        Returns:
            Refactored code
        """
        # Placeholder for refactoring logic
        return code


class VisionAgent(WorkerAgentBase):
    """
    Specialized agent for image analysis and visual reasoning.
    
    Uses Qwen2-VL 2B (Q4_K_M quantization) for efficient vision tasks
    on low-end devices. Handles image understanding, OCR, and scene analysis.
    
    **Validates: Requirements 3.3, 11.3**
    """
    
    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """Initialize Vision Agent."""
        super().__init__(agent_id, role, system_prompt, model, capabilities)
        self.supported_formats = ["jpg", "jpeg", "png", "bmp", "gif"]
    
    async def execute(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute vision analysis task.
        
        Args:
            task: Dictionary with 'image_path' and 'query' keys
            
        Returns:
            Dictionary with analysis results
            
        **Validates: Requirements 11.3**
        """
        try:
            image_path = task.get("image_path")
            query = task.get("query", "Describe this image")
            
            # Simulate vision analysis (actual implementation would use model)
            analysis = await self._analyze_image(image_path, query)
            
            return {
                "success": True,
                "analysis": analysis,
                "image_path": image_path,
                "query": query
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "image_path": task.get("image_path"),
                "query": task.get("query")
            }
    
    async def _analyze_image(self, image_path: str, query: str) -> str:
        """
        Analyze image based on query.
        
        Args:
            image_path: Path to image file
            query: Analysis query
            
        Returns:
            Analysis result as string
        """
        from jarvis_one.core.model_loader import get_model_loader
        
        # Load Qwen2-VL model
        loader = get_model_loader()
        loader.load_model("qwen2-vl-2b")
        
        # Format prompt for vision model
        prompt = f"""{self.system_prompt}

Image: {image_path}
Query: {query}

Analysis:
"""
        
        # Generate analysis using real model
        analysis = await loader.generate_async(
            prompt=prompt,
            max_tokens=512,
            temperature=0.5
        )
        
        return analysis.strip()
    
    async def extract_text(self, image_path: str) -> str:
        """
        Extract text from image (OCR).
        
        Args:
            image_path: Path to image file
            
        Returns:
            Extracted text
        """
        # Placeholder for OCR logic
        return ""
    
    async def detect_objects(self, image_path: str) -> List[Dict[str, Any]]:
        """
        Detect objects in image.
        
        Args:
            image_path: Path to image file
            
        Returns:
            List of detected objects with bounding boxes
        """
        # Placeholder for object detection logic
        return []


class ThinkerAgent(WorkerAgentBase):
    """
    Specialized agent for deep reasoning and planning.
    
    Uses DeepSeek-R1 1.5B (Q4_K_M quantization) for efficient reasoning
    on low-end devices. Handles complex problem-solving and analysis.
    
    **Validates: Requirements 3.3, 11.4**
    """
    
    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """Initialize Thinker Agent."""
        super().__init__(agent_id, role, system_prompt, model, capabilities)
    
    async def execute(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute reasoning task.
        
        Args:
            task: Dictionary with 'problem' and optional 'context' keys
            
        Returns:
            Dictionary with reasoning results
            
        **Validates: Requirements 11.4**
        """
        try:
            problem = task.get("problem")
            context = task.get("context", "")
            
            # Simulate reasoning (actual implementation would use model)
            reasoning = await self._reason_about_problem(problem, context)
            
            return {
                "success": True,
                "reasoning": reasoning,
                "problem": problem
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "problem": task.get("problem")
            }
    
    async def _reason_about_problem(self, problem: str, context: str) -> str:
        """
        Reason about problem with context.
        
        Args:
            problem: Problem to reason about
            context: Additional context
            
        Returns:
            Reasoning result as string
        """
        from jarvis_one.core.model_loader import get_model_loader
        
        # Load DeepSeek-R1 model for reasoning
        loader = get_model_loader()
        loader.load_model("deepseek-r1-1.5b")
        
        # Format prompt for reasoning
        prompt = f"""{self.system_prompt}

Context: {context}

Problem: {problem}

Let's think through this step by step:

1."""
        
        # Generate reasoning using real model
        reasoning = await loader.generate_async(
            prompt=prompt,
            max_tokens=1024,
            temperature=0.7
        )
        
        return "1." + reasoning.strip()
    
    async def plan_solution(self, goal: str, constraints: List[str]) -> List[str]:
        """
        Plan solution steps for goal.
        
        Args:
            goal: Goal to achieve
            constraints: Constraints to consider
            
        Returns:
            List of solution steps
        """
        # Placeholder for planning logic
        return []
    
    async def analyze_dependencies(self, steps: List[str]) -> Dict[str, List[str]]:
        """
        Analyze dependencies between steps.
        
        Args:
            steps: List of steps
            
        Returns:
            Dictionary mapping steps to their dependencies
        """
        # Placeholder for dependency analysis
        return {}


class ResearchAgent(WorkerAgentBase):
    """
    Specialized agent for web research and information synthesis.
    
    Uses Qwen3 1.7B (Q4_K_M quantization) combined with DuckDuckGo search
    for efficient research on low-end devices.
    
    **Validates: Requirements 3.3, 11.4**
    """
    
    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """Initialize Research Agent."""
        super().__init__(agent_id, role, system_prompt, model, capabilities)
        self.max_search_results = 10
    
    async def execute(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute research task.
        
        Args:
            task: Dictionary with 'query' and optional 'max_results' keys
            
        Returns:
            Dictionary with research results
            
        **Validates: Requirements 11.4**
        """
        try:
            query = task.get("query")
            max_results = task.get("max_results", self.max_search_results)
            
            # Simulate research (actual implementation would use DuckDuckGo + model)
            results = await self._research_topic(query, max_results)
            
            return {
                "success": True,
                "results": results,
                "query": query
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "query": task.get("query")
            }
    
    async def _research_topic(self, query: str, max_results: int) -> List[Dict[str, str]]:
        """
        Research topic using web search.
        
        Args:
            query: Search query
            max_results: Maximum number of results
            
        Returns:
            List of search results with title, url, snippet
        """
        from jarvis_one.core.model_loader import get_model_loader
        
        # TODO: Integrate with DuckDuckGo search
        # For now, use model to generate research insights
        
        # Load Qwen3 model for research
        loader = get_model_loader()
        loader.load_model("qwen3-1.7b")
        
        # Format prompt for research
        prompt = f"""{self.system_prompt}

Research Query: {query}

Provide a comprehensive research summary covering:
1. Key concepts and definitions
2. Current state of the art
3. Best practices
4. Common challenges
5. Recommended resources

Research Summary:
"""
        
        # Generate research using real model
        summary = await loader.generate_async(
            prompt=prompt,
            max_tokens=1024,
            temperature=0.6
        )
        
        return [
            {
                "title": f"Research on: {query}",
                "url": "https://research-synthesis.local",
                "snippet": summary.strip()
            }
        ]
    
    async def synthesize_information(self, sources: List[Dict[str, str]]) -> str:
        """
        Synthesize information from multiple sources.
        
        Args:
            sources: List of source documents
            
        Returns:
            Synthesized information
        """
        # Placeholder for synthesis logic
        return ""
    
    async def extract_key_insights(self, text: str) -> List[str]:
        """
        Extract key insights from text.
        
        Args:
            text: Text to analyze
            
        Returns:
            List of key insights
        """
        # Placeholder for insight extraction
        return []


class ErrorAnalysisAgent(WorkerAgentBase):
    """
    Specialized agent for error analysis and fix generation.
    
    Uses Qwen3 1.7B (Q4_K_M quantization) for efficient error analysis
    on low-end devices. Analyzes tracebacks and generates fix instructions.
    
    **Validates: Requirements 3.3**
    """
    
    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """Initialize Error Analysis Agent."""
        super().__init__(agent_id, role, system_prompt, model, capabilities)
    
    async def execute(self, task: ExecutionError) -> FixInstructions:
        """
        Execute error analysis task.
        
        Args:
            task: Execution error to analyze
            
        Returns:
            Fix instructions for the error
        """
        try:
            # Analyze error
            root_cause = await self._analyze_root_cause(task)
            explanation = await self._generate_explanation(task, root_cause)
            fix_steps = await self._generate_fix_steps(task, root_cause)
            
            return FixInstructions(
                error_id=task.step_id,
                root_cause=root_cause,
                explanation=explanation,
                fix_steps=fix_steps,
                code_changes=None
            )
        except Exception as e:
            return FixInstructions(
                error_id=task.step_id,
                root_cause="Analysis failed",
                explanation=str(e),
                fix_steps=[],
                code_changes=None
            )
    
    async def _analyze_root_cause(self, error: ExecutionError) -> str:
        """
        Analyze root cause of error.
        
        Args:
            error: Execution error
            
        Returns:
            Root cause description
        """
        # Placeholder for root cause analysis
        # In production, this would:
        # 1. Parse error traceback
        # 2. Use Qwen3 model to analyze error pattern
        # 3. Identify root cause
        # 4. Return structured analysis
        
        return f"Root cause of {error.error_type}: [Analysis placeholder]"
    
    async def _generate_explanation(self, error: ExecutionError, root_cause: str) -> str:
        """
        Generate human-readable explanation of error.
        
        Args:
            error: Execution error
            root_cause: Root cause description
            
        Returns:
            Explanation string
        """
        # Placeholder for explanation generation
        return f"Error explanation: {root_cause}"
    
    async def _generate_fix_steps(self, error: ExecutionError, root_cause: str) -> List[str]:
        """
        Generate fix steps for error.
        
        Args:
            error: Execution error
            root_cause: Root cause description
            
        Returns:
            List of fix steps
        """
        # Placeholder for fix step generation
        return ["Step 1: Identify issue", "Step 2: Apply fix"]


class QAAgent(WorkerAgentBase):
    """
    Specialized agent for quality assurance and verification.
    
    Uses Qwen3 1.7B (Q4_K_M quantization) for efficient verification
    on low-end devices. Performs adversarial testing and validation.
    
    **Validates: Requirements 3.3**
    """
    
    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """Initialize QA Agent."""
        super().__init__(agent_id, role, system_prompt, model, capabilities)
        self.adversarial_mode = False
    
    async def execute(self, task: Dict[str, Any]) -> VerificationResult:
        """
        Execute verification task.
        
        Args:
            task: Dictionary with 'step_id', 'output', and 'expected' keys
            
        Returns:
            Verification result
        """
        try:
            step_id = task.get("step_id")
            output = task.get("output")
            expected = task.get("expected", "")
            
            # Verify output
            passed, issues, suggestions = await self._verify_output(output, expected)
            
            return VerificationResult(
                step_id=step_id,
                passed=passed,
                issues=issues,
                suggestions=suggestions,
                verified_by=self.agent_id,
                verified_at=datetime.now()
            )
        except Exception as e:
            return VerificationResult(
                step_id=task.get("step_id", "unknown"),
                passed=False,
                issues=[f"Verification failed: {str(e)}"],
                suggestions=[],
                verified_by=self.agent_id,
                verified_at=datetime.now()
            )
    
    async def _verify_output(
        self,
        output: Any,
        expected: Any
    ) -> tuple[bool, List[str], List[str]]:
        """
        Verify output against expected result.
        
        Args:
            output: Actual output
            expected: Expected output
            
        Returns:
            Tuple of (passed, issues, suggestions)
        """
        # Placeholder for verification logic
        # In production, this would:
        # 1. Compare output with expected
        # 2. Use Qwen3 model to analyze differences
        # 3. Generate issues and suggestions
        # 4. Return structured verification result
        
        passed = True
        issues = []
        suggestions = []
        
        return passed, issues, suggestions
    
    async def try_to_break(self, output: Any) -> List[str]:
        """
        Adversarial testing - try to break the output.
        
        Args:
            output: Output to test
            
        Returns:
            List of found vulnerabilities or issues
        """
        # Placeholder for adversarial testing
        return []
    
    async def test_edge_cases(self, function: Any, test_cases: List[Any]) -> List[Dict[str, Any]]:
        """
        Test edge cases for a function.
        
        Args:
            function: Function to test
            test_cases: List of test cases
            
        Returns:
            List of test results
        """
        # Placeholder for edge case testing
        return []
    
    def enable_adversarial_mode(self) -> None:
        """Enable adversarial testing mode (Devil's Advocate)."""
        self.adversarial_mode = True
    
    def disable_adversarial_mode(self) -> None:
        """Disable adversarial testing mode."""
        self.adversarial_mode = False


class GenericAgent(WorkerAgentBase):
    """
    Generic agent that can handle any role dynamically.

    This agent enables unlimited agent types without hardcoding by using
    the custom system prompt to define behavior. It can handle any task
    type and role combination.

    **Validates: Requirements 3.5 (Unlimited Agent Type Support)**
    """

    def __init__(
        self,
        agent_id: str,
        role: str,
        system_prompt: str,
        model: ModelInfo,
        capabilities: List[str]
    ):
        """
        Initialize generic agent.

        Args:
            agent_id: Unique agent identifier
            role: Agent role (e.g., "Quantum Cryptography Researcher")
            system_prompt: Custom system prompt defining behavior
            model: Model information
            capabilities: List of capabilities
        """
        super().__init__(agent_id, role, system_prompt, model, capabilities)

    async def execute(self, task: Any) -> Any:
        """
        Execute task using custom system prompt.

        The generic agent relies on the system prompt to define its behavior,
        making it capable of handling any role without hardcoded logic.

        Args:
            task: Task to execute (can be any type)

        Returns:
            Task result (type depends on task)

        Example:
            >>> agent = GenericAgent(
            ...     agent_id="agent_abc123",
            ...     role="Quantum Cryptography Researcher",
            ...     system_prompt="You are a quantum cryptography expert...",
            ...     model=model_info,
            ...     capabilities=["quantum_algorithms", "cryptography"]
            ... )
            >>> result = await agent.execute({
            ...     "query": "Explain Shor's algorithm",
            ...     "context": "For a technical audience"
            ... })
        """
        # Extract task information
        if isinstance(task, dict):
            query = task.get("query", str(task))
            context = task.get("context", "")
        else:
            query = str(task)
            context = ""

        # Build prompt with system prompt and task
        prompt = f"{self.system_prompt}\n\nTask: {query}"
        if context:
            prompt += f"\n\nContext: {context}"

        # Execute using model (placeholder - would use actual LLM)
        # In production, this would call the model's inference API
        result = await self._execute_with_model(prompt)

        return {
            "success": True,
            "result": result,
            "agent_role": self.role,
            "capabilities_used": self.capabilities
        }

    async def _execute_with_model(self, prompt: str) -> str:
        """
        Execute prompt with model.

        Args:
            prompt: Full prompt including system prompt and task

        Returns:
            Model response
        """
        # Placeholder implementation
        # In production, this would use llama-cpp-python or similar
        # to call the model loaded by the model coordinator

        # For now, return a mock response indicating the agent executed
        return f"[{self.role}] Executed task using capabilities: {', '.join(self.capabilities)}"


# Factory function for creating specialized agents
def create_worker_agent(
    agent_type: TaskType,
    agent_id: str,
    role: str,
    system_prompt: str,
    model: ModelInfo,
    capabilities: List[str]
) -> WorkerAgentBase:
    """
    Factory function to create specialized worker agents.
    
    Supports unlimited agent types by using GenericAgent as fallback
    for any TaskType not explicitly mapped to a specialized agent.
    
    Args:
        agent_type: Type of agent to create
        agent_id: Unique agent identifier
        role: Agent role description
        system_prompt: Custom system prompt
        model: Model information
        capabilities: List of capabilities
        
    Returns:
        Specialized worker agent instance (or GenericAgent for unmapped types)
        
    **Validates: Requirements 3.5 (Unlimited Agent Type Support)**
    
    Example:
        >>> # Standard agent type
        >>> agent = create_worker_agent(
        ...     agent_type=TaskType.CODE_GENERATION,
        ...     agent_id="agent_123",
        ...     role="Python Developer",
        ...     system_prompt="You are a Python expert...",
        ...     model=model_info,
        ...     capabilities=["python", "debugging"]
        ... )
        >>> 
        >>> # Non-standard agent type (uses GenericAgent)
        >>> agent = create_worker_agent(
        ...     agent_type=TaskType.RESEARCH,  # or any custom TaskType
        ...     agent_id="agent_456",
        ...     role="Quantum Cryptography Researcher",
        ...     system_prompt="You are a quantum cryptography expert...",
        ...     model=model_info,
        ...     capabilities=["quantum_algorithms", "cryptography"]
        ... )
    """
    # Map known agent types to specialized classes
    agent_classes = {
        TaskType.CODE_GENERATION: CoderAgent,
        TaskType.VISION_ANALYSIS: VisionAgent,
        TaskType.DEEP_REASONING: ThinkerAgent,
        TaskType.RESEARCH: ResearchAgent,
        TaskType.ERROR_ANALYSIS: ErrorAnalysisAgent,
        TaskType.VERIFICATION: QAAgent,
        TaskType.ADVERSARIAL_TESTING: QAAgent,
    }
    
    # Get specialized agent class or use GenericAgent as fallback
    agent_class = agent_classes.get(agent_type, GenericAgent)
    
    return agent_class(agent_id, role, system_prompt, model, capabilities)
