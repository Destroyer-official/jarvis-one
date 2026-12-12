"""
JARVIS Component Wrappers for Autonomous Orchestration Brain

This module provides wrapper classes that adapt existing JARVIS agents
to the WorkerAgent interface used by the Autonomous Orchestration Brain.

This enables seamless integration of the 97 existing JARVIS modules with
the new hierarchical orchestration system.

Requirements: 13.1, 13.2, 13.6
"""

import logging
from typing import Dict, Any, Optional, List
from dataclasses import dataclass
from datetime import datetime

# Import existing JARVIS agents
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.skills.vision_agent import VisionAgent
from jarvis_one.ui.voice_agent import VoiceAgent
from jarvis_one.agents.search_agent import SearchAgent

# Import orchestration brain components
from jarvis_one.agents.worker_agents import WorkerAgent
from jarvis_one.core.models import Task, StepResult, AgentSpec
from jarvis_one.core.enums import TaskType

logger = logging.getLogger(__name__)


@dataclass
class JARVISTask:
    """Task format used by JARVIS components."""
    description: str
    task_type: str
    parameters: Dict[str, Any]
    context: Optional[str] = None


class JARVISComponentWrapper(WorkerAgent):
    """
    Base wrapper class for JARVIS components.
    
    Adapts existing JARVIS agents to the WorkerAgent interface,
    enabling them to work within the Autonomous Orchestration Brain.
    
    Attributes:
        jarvis_agent: The underlying JARVIS agent instance
        agent_type: Type of JARVIS agent (llm, vision, voice, search)
    """
    
    def __init__(self, agent_id: str, system_prompt: str, model: Any, 
                 capabilities: List[str], jarvis_agent: Any, agent_type: str):
        """
        Initialize JARVIS component wrapper.
        
        Args:
            agent_id: Unique identifier for this agent
            system_prompt: System prompt for the agent
            model: Model information (for compatibility)
            capabilities: List of agent capabilities
            jarvis_agent: The underlying JARVIS agent instance
            agent_type: Type of JARVIS agent
        """
        super().__init__(agent_id, system_prompt, model, capabilities)
        self.jarvis_agent = jarvis_agent
        self.agent_type = agent_type
        logger.info(f"Initialized JARVIS {agent_type} wrapper: {agent_id}")
    
    def translate_task(self, task: Task) -> JARVISTask:
        """
        Translate orchestration brain Task to JARVIS task format.
        
        Args:
            task: Task from orchestration brain
            
        Returns:
            JARVISTask in format expected by JARVIS components
        """
        return JARVISTask(
            description=task.description,
            task_type=self._map_task_type(task.task_type),
            parameters=task.metadata or {},
            context=task.context
        )
    
    def translate_result(self, jarvis_result: Any, task: Task) -> StepResult:
        """
        Translate JARVIS result to orchestration brain StepResult format.
        
        Args:
            jarvis_result: Result from JARVIS component
            task: Original task
            
        Returns:
            StepResult in orchestration brain format
        """
        # Determine success based on result type
        success = True
        error_message = None
        
        if isinstance(jarvis_result, dict):
            success = jarvis_result.get('success', True)
            error_message = jarvis_result.get('error')
            output = jarvis_result.get('message', str(jarvis_result))
        elif isinstance(jarvis_result, str):
            # Check for error indicators in string
            if jarvis_result.startswith('❌') or 'Error:' in jarvis_result:
                success = False
                error_message = jarvis_result
            output = jarvis_result
        else:
            output = str(jarvis_result)
        
        return StepResult(
            step_id=task.task_id,
            success=success,
            output=output,
            error=error_message,
            metadata={
                'agent_type': self.agent_type,
                'agent_id': self.agent_id,
                'timestamp': datetime.now().isoformat()
            }
        )
    
    def _map_task_type(self, task_type: TaskType) -> str:
        """Map orchestration brain TaskType to JARVIS task type string."""
        mapping = {
            TaskType.CODE_GENERATION: 'code',
            TaskType.VISION_ANALYSIS: 'vision',
            TaskType.DEEP_REASONING: 'reasoning',
            TaskType.WEB_RESEARCH: 'search',
            TaskType.VERIFICATION: 'verification',
            TaskType.ERROR_ANALYSIS: 'error_analysis',
            TaskType.ADVERSARIAL_TESTING: 'testing'
        }
        return mapping.get(task_type, 'general')
    
    async def cleanup(self) -> None:
        """Clean up JARVIS agent resources."""
        try:
            # Most JARVIS agents don't require explicit cleanup
            # but we provide the hook for future use
            logger.info(f"Cleaning up JARVIS {self.agent_type} wrapper: {self.agent_id}")
        except Exception as e:
            logger.error(f"Error cleaning up JARVIS wrapper: {e}")


class LLMAgentWrapper(JARVISComponentWrapper):
    """
    Wrapper for JARVIS LLMAgent.
    
    Adapts the existing LLMAgent to work as a WorkerAgent in the
    orchestration brain, supporting chat, reasoning, and function calling.
    """
    
    def __init__(self, agent_id: str, system_prompt: str, model: Any, 
                 capabilities: List[str], role: str = "friend"):
        """
        Initialize LLM agent wrapper.
        
        Args:
            agent_id: Unique identifier
            system_prompt: System prompt
            model: Model information
            capabilities: Agent capabilities
            role: JARVIS role to load (friend, coder, thinker, etc.)
        """
        jarvis_agent = LLMAgent()
        super().__init__(agent_id, system_prompt, model, capabilities, 
                        jarvis_agent, "llm")
        self.role = role
        
        # Load the specified role
        try:
            self.jarvis_agent.load(role)
            logger.info(f"Loaded LLM agent with role: {role}")
        except Exception as e:
            logger.error(f"Failed to load LLM role {role}: {e}")
    
    async def execute(self, task: Task) -> StepResult:
        """
        Execute task using JARVIS LLMAgent.
        
        Args:
            task: Task to execute
            
        Returns:
            StepResult with execution outcome
        """
        try:
            # Translate task
            jarvis_task = self.translate_task(task)
            
            # Prepare conversation history
            history = [
                {"role": "system", "content": self.system_prompt}
            ]
            
            # Add context if available
            if jarvis_task.context:
                history.append({
                    "role": "system",
                    "content": f"Context: {jarvis_task.context}"
                })
            
            # Add user message
            history.append({
                "role": "user",
                "content": jarvis_task.description
            })
            
            # Execute using JARVIS LLMAgent
            if task.task_type == TaskType.DEEP_REASONING:
                # Use reasoning chain for complex tasks
                response = self.jarvis_agent.reasoning_chain(
                    query=jarvis_task.description,
                    history=history,
                    memory_context=jarvis_task.context
                )
                result = f"Reasoning: {response.final_answer}\nConfidence: {response.confidence}"
            else:
                # Use standard chat
                result = self.jarvis_agent.chat(
                    history=history,
                    memory_context=jarvis_task.context
                )
            
            # Translate result
            return self.translate_result(result, task)
            
        except Exception as e:
            logger.error(f"LLM agent execution failed: {e}")
            return StepResult(
                step_id=task.task_id,
                success=False,
                output="",
                error=str(e),
                metadata={'agent_type': 'llm', 'agent_id': self.agent_id}
            )


class VisionAgentWrapper(JARVISComponentWrapper):
    """
    Wrapper for JARVIS VisionAgent.
    
    Adapts the existing VisionAgent to work as a WorkerAgent,
    supporting image analysis, OCR, and screen capture.
    """
    
    def __init__(self, agent_id: str, system_prompt: str, model: Any, 
                 capabilities: List[str]):
        """Initialize vision agent wrapper."""
        jarvis_agent = VisionAgent()
        super().__init__(agent_id, system_prompt, model, capabilities, 
                        jarvis_agent, "vision")
    
    async def execute(self, task: Task) -> StepResult:
        """
        Execute vision task using JARVIS VisionAgent.
        
        Args:
            task: Task to execute (must include image_path in metadata)
            
        Returns:
            StepResult with analysis outcome
        """
        try:
            # Translate task
            jarvis_task = self.translate_task(task)
            
            # Extract image path from parameters
            image_path = jarvis_task.parameters.get('image_path')
            if not image_path:
                raise ValueError("Vision task requires 'image_path' parameter")
            
            # Determine analysis type
            analysis_type = jarvis_task.parameters.get('analysis_type', 'general')
            
            # Execute appropriate vision method
            if analysis_type == 'ocr':
                result = self.jarvis_agent.extract_text_ocr(image_path)
            elif analysis_type == 'error':
                result = self.jarvis_agent.extract_error_message(image_path)
            elif analysis_type == 'screen':
                focus = jarvis_task.parameters.get('focus', 'general')
                result = self.jarvis_agent.analyze_screen(image_path, focus)
            else:
                # General analysis
                result = self.jarvis_agent.analyze(
                    text=jarvis_task.description,
                    image_path=image_path
                )
            
            # Translate result
            return self.translate_result(result, task)
            
        except Exception as e:
            logger.error(f"Vision agent execution failed: {e}")
            return StepResult(
                step_id=task.task_id,
                success=False,
                output="",
                error=str(e),
                metadata={'agent_type': 'vision', 'agent_id': self.agent_id}
            )


class VoiceAgentWrapper(JARVISComponentWrapper):
    """
    Wrapper for JARVIS VoiceAgent.
    
    Adapts the existing VoiceAgent to work as a WorkerAgent,
    supporting text-to-speech synthesis.
    """
    
    def __init__(self, agent_id: str, system_prompt: str, model: Any, 
                 capabilities: List[str]):
        """Initialize voice agent wrapper."""
        jarvis_agent = VoiceAgent()
        super().__init__(agent_id, system_prompt, model, capabilities, 
                        jarvis_agent, "voice")
    
    async def execute(self, task: Task) -> StepResult:
        """
        Execute voice task using JARVIS VoiceAgent.
        
        Args:
            task: Task to execute (description will be spoken)
            
        Returns:
            StepResult with speech outcome
        """
        try:
            # Translate task
            jarvis_task = self.translate_task(task)
            
            # Get text to speak
            text = jarvis_task.parameters.get('text', jarvis_task.description)
            
            # Determine if streaming is requested
            use_streaming = jarvis_task.parameters.get('streaming', False)
            
            # Execute speech
            if use_streaming:
                # For streaming, we need an iterator
                def text_generator():
                    yield text
                success = self.jarvis_agent.speak_stream(text_generator())
            else:
                success = self.jarvis_agent.speak(text)
            
            # Create result
            result = {
                'success': success,
                'message': f"Spoke: {text[:50]}..." if len(text) > 50 else f"Spoke: {text}"
            }
            
            # Translate result
            return self.translate_result(result, task)
            
        except Exception as e:
            logger.error(f"Voice agent execution failed: {e}")
            return StepResult(
                step_id=task.task_id,
                success=False,
                output="",
                error=str(e),
                metadata={'agent_type': 'voice', 'agent_id': self.agent_id}
            )


class SearchAgentWrapper(JARVISComponentWrapper):
    """
    Wrapper for JARVIS SearchAgent.
    
    Adapts the existing SearchAgent to work as a WorkerAgent,
    supporting web search, content extraction, and summarization.
    """
    
    def __init__(self, agent_id: str, system_prompt: str, model: Any, 
                 capabilities: List[str], llm_agent: Optional[LLMAgent] = None):
        """
        Initialize search agent wrapper.
        
        Args:
            agent_id: Unique identifier
            system_prompt: System prompt
            model: Model information
            capabilities: Agent capabilities
            llm_agent: Optional LLMAgent for summarization
        """
        jarvis_agent = SearchAgent(llm_agent=llm_agent)
        super().__init__(agent_id, system_prompt, model, capabilities, 
                        jarvis_agent, "search")
    
    async def execute(self, task: Task) -> StepResult:
        """
        Execute search task using JARVIS SearchAgent.
        
        Args:
            task: Task to execute (description is search query)
            
        Returns:
            StepResult with search results
        """
        try:
            # Translate task
            jarvis_task = self.translate_task(task)
            
            # Extract search parameters
            query = jarvis_task.parameters.get('query', jarvis_task.description)
            num_results = jarvis_task.parameters.get('num_results', 5)
            extract_content = jarvis_task.parameters.get('extract_content', False)
            summarize = jarvis_task.parameters.get('summarize', True)
            
            # Execute search
            if summarize:
                result = self.jarvis_agent.search_and_summarize(
                    query=query,
                    num_results=num_results,
                    extract_full_content=extract_content
                )
            else:
                results = self.jarvis_agent.search_web(query, num_results)
                result = {
                    'success': True,
                    'results': results,
                    'message': f"Found {len(results)} results for: {query}"
                }
            
            # Translate result
            return self.translate_result(result, task)
            
        except Exception as e:
            logger.error(f"Search agent execution failed: {e}")
            return StepResult(
                step_id=task.task_id,
                success=False,
                output="",
                error=str(e),
                metadata={'agent_type': 'search', 'agent_id': self.agent_id}
            )


def create_jarvis_wrapper(agent_type: str, agent_id: str, 
                         system_prompt: str, model: Any,
                         capabilities: List[str], **kwargs) -> JARVISComponentWrapper:
    """
    Factory function to create appropriate JARVIS wrapper.
    
    Args:
        agent_type: Type of agent ('llm', 'vision', 'voice', 'search')
        agent_id: Unique identifier
        system_prompt: System prompt
        model: Model information
        capabilities: Agent capabilities
        **kwargs: Additional agent-specific parameters
        
    Returns:
        Appropriate JARVISComponentWrapper subclass
        
    Raises:
        ValueError: If agent_type is not recognized
    """
    if agent_type == 'llm':
        role = kwargs.get('role', 'friend')
        return LLMAgentWrapper(agent_id, system_prompt, model, capabilities, role)
    elif agent_type == 'vision':
        return VisionAgentWrapper(agent_id, system_prompt, model, capabilities)
    elif agent_type == 'voice':
        return VoiceAgentWrapper(agent_id, system_prompt, model, capabilities)
    elif agent_type == 'search':
        llm_agent = kwargs.get('llm_agent')
        return SearchAgentWrapper(agent_id, system_prompt, model, capabilities, llm_agent)
    else:
        raise ValueError(f"Unknown JARVIS agent type: {agent_type}")


# Example usage
if __name__ == "__main__":
    import asyncio
    from jarvis_one.core.models import Task
    from jarvis_one.core.enums import TaskType, StepStatus
    
    async def test_wrappers():
        """Test JARVIS component wrappers."""
        print("🧪 Testing JARVIS Component Wrappers\n")
        
        # Test LLM wrapper
        print("1. Testing LLM Agent Wrapper...")
        llm_wrapper = create_jarvis_wrapper(
            agent_type='llm',
            agent_id='llm_test_1',
            system_prompt='You are a helpful assistant.',
            model=None,
            capabilities=['chat', 'reasoning'],
            role='friend'
        )
        
        llm_task = Task(
            task_id='task_1',
            description='What is 2+2?',
            task_type=TaskType.DEEP_REASONING,
            status=StepStatus.PENDING
        )
        
        llm_result = await llm_wrapper.execute(llm_task)
        print(f"   Result: {llm_result.success}")
        print(f"   Output: {llm_result.output[:100]}...\n")
        
        # Test Search wrapper
        print("2. Testing Search Agent Wrapper...")
        search_wrapper = create_jarvis_wrapper(
            agent_type='search',
            agent_id='search_test_1',
            system_prompt='You are a web search assistant.',
            model=None,
            capabilities=['search', 'summarize']
        )
        
        search_task = Task(
            task_id='task_2',
            description='Python programming',
            task_type=TaskType.WEB_RESEARCH,
            status=StepStatus.PENDING,
            metadata={'num_results': 3, 'summarize': False}
        )
        
        search_result = await search_wrapper.execute(search_task)
        print(f"   Result: {search_result.success}")
        print(f"   Output: {search_result.output[:100]}...\n")
        
        print("✅ JARVIS wrapper tests complete!")
    
    # Run tests
    asyncio.run(test_wrappers())
