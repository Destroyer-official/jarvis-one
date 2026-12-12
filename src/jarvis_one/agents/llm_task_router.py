#!/usr/bin/env python3
"""
LLM Task Router - Intelligent task routing using LLM function calling

This module replaces massive if-else chains with LLM-based function calling for task routing.
It maintains a registry of available handlers and uses LLM intelligence to route tasks to
the most appropriate handler based on intent and handler descriptions.
"""

import json
import logging
from typing import Dict, Any, Optional, List, Callable
from dataclasses import dataclass
from enum import Enum

from .llm_agent import LLMAgent, Function, FunctionCall, Response


@dataclass
class HandlerRegistration:
    """Represents a registered task handler."""
    name: str
    description: str  # For LLM context
    function: Callable
    parameters_schema: Dict[str, Any]
    task_level: int
    examples: List[str]  # Example user inputs that map to this handler
    category: str = "general"  # Handler category for organization


@dataclass
class RoutingDecision:
    """Represents the result of task routing."""
    handler_name: str
    handler_function: Callable
    parameters: Dict[str, Any]
    confidence: float
    reasoning: str  # LLM's reasoning for selection
    alternatives: List[str] = None  # Alternative handlers considered


class RoutingResult(Enum):
    """Possible routing results."""
    SUCCESS = "success"
    NO_MATCH = "no_match"
    AMBIGUOUS = "ambiguous"
    ERROR = "error"


class LLMTaskRouter:
    """
    Routes tasks to appropriate handlers using LLM-based function calling.
    
    Replaces massive if-else chains with intelligent routing based on:
    - Task intent understanding
    - Handler descriptions and capabilities
    - Function calling with parameter extraction
    - Confidence-based routing decisions
    """
    
    def __init__(self, llm_agent: LLMAgent):
        """
        Initialize the task router with an LLMAgent instance.
        
        Args:
            llm_agent: The LLMAgent instance to use for routing decisions
        """
        self.llm_agent = llm_agent
        self.handler_registry: Dict[str, HandlerRegistration] = {}
        
        # Routing prompt template
        self.routing_prompt = """You are an expert task router for JARVIS, an AI assistant. Your job is to analyze user requests and route them to the most appropriate handler function.

Available Handlers:
{handler_descriptions}

User Request: "{user_input}"
Task Intent: {task_intent}

Analyze the user's request and select the BEST handler function to execute this task. Consider:
1. The specific intent and requirements
2. Handler capabilities and descriptions
3. Parameter requirements
4. Task complexity level

If multiple handlers could work, choose the most specific and appropriate one.
If no handler is suitable, explain why and suggest alternatives.

To call a handler function, respond with: FUNCTION_CALL: handler_name(param1=value1, param2=value2)

If you cannot find a suitable handler, respond with: NO_MATCH: [explanation and suggestions]"""

        # Suggestion prompt template
        self.suggestion_prompt = """The user requested a task that doesn't match any available handlers.

User Request: "{user_input}"
Available Handlers: {handler_list}

Generate helpful suggestions for:
1. Similar tasks that ARE available
2. How to rephrase their request
3. Alternative approaches to accomplish their goal

Be specific and actionable in your suggestions."""

    def register_handler(self, name: str, description: str, handler_func: Callable, 
                        parameters_schema: Dict[str, Any], task_level: int = 2,
                        examples: List[str] = None, category: str = "general") -> None:
        """
        Register a task handler with description for LLM context.
        
        Args:
            name: Unique handler name
            description: Description of what the handler does (for LLM context)
            handler_func: The actual handler function to execute
            parameters_schema: Schema describing expected parameters
            task_level: Task complexity level (1-4)
            examples: Example user inputs that map to this handler
            category: Handler category for organization
        """
        registration = HandlerRegistration(
            name=name,
            description=description,
            function=handler_func,
            parameters_schema=parameters_schema,
            task_level=task_level,
            examples=examples or [],
            category=category
        )
        
        self.handler_registry[name] = registration
        logging.info(f"Registered handler: {name} (Level {task_level}, Category: {category})")
    
    def route_task(self, task_intent: str, user_input: str, context: Optional[Dict[str, Any]] = None) -> RoutingDecision:
        """
        Route task to appropriate handler using LLM function calling.
        
        Args:
            task_intent: The extracted task intent (e.g., 'cpu_monitoring', 'file_cleanup')
            user_input: Original user input
            context: Optional context information
            
        Returns:
            RoutingDecision with handler selection and parameters
        """
        try:
            # Ensure LLM is loaded with "brain" role for analytical routing
            if self.llm_agent.current_role != "brain":
                self.llm_agent.load("brain")
            
            # Convert handler registry to Function objects for LLM
            functions = self._create_function_objects()
            
            if not functions:
                return RoutingDecision(
                    handler_name="",
                    handler_function=None,
                    parameters={},
                    confidence=0.0,
                    reasoning="No handlers registered",
                    alternatives=[]
                )
            
            # Create routing prompt with handler descriptions
            handler_descriptions = self._format_handler_descriptions()
            prompt = self.routing_prompt.format(
                handler_descriptions=handler_descriptions,
                user_input=user_input,
                task_intent=task_intent
            )
            
            # Use LLM function calling for routing
            history = [{"role": "user", "content": prompt}]
            
            # Use fast_mode for quick routing decisions
            response = self.llm_agent.chat_with_functions(
                history=history,
                functions=functions,
                memory_context=None  # No memory context needed for routing
            )
            
            # Parse routing decision
            return self._parse_routing_response(response, user_input)
            
        except Exception as e:
            logging.error(f"Error in task routing: {e}")
            return RoutingDecision(
                handler_name="",
                handler_function=None,
                parameters={},
                confidence=0.0,
                reasoning=f"Routing error: {str(e)}",
                alternatives=[]
            )
    
    def execute_routed_task(self, routing_decision: RoutingDecision, 
                           context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Execute the handler function selected by LLM routing.
        
        Args:
            routing_decision: The routing decision from route_task()
            context: Optional execution context
            
        Returns:
            Dictionary with execution results
        """
        if not routing_decision.handler_function:
            return {
                "success": False,
                "error": "No handler function to execute",
                "result": None
            }
        
        try:
            # Execute the selected handler with parameters
            if routing_decision.parameters:
                result = routing_decision.handler_function(**routing_decision.parameters)
            else:
                result = routing_decision.handler_function()
            
            return {
                "success": True,
                "handler": routing_decision.handler_name,
                "parameters": routing_decision.parameters,
                "result": result,
                "confidence": routing_decision.confidence,
                "reasoning": routing_decision.reasoning
            }
            
        except Exception as e:
            logging.error(f"Error executing handler {routing_decision.handler_name}: {e}")
            return {
                "success": False,
                "error": str(e),
                "handler": routing_decision.handler_name,
                "parameters": routing_decision.parameters,
                "result": None
            }
    
    def suggest_alternatives(self, user_input: str, failed_intent: str = "") -> str:
        """
        Generate alternative task suggestions when no handler matches.
        
        Args:
            user_input: The original user input that couldn't be routed
            failed_intent: The intent that failed to match (optional)
            
        Returns:
            LLM-generated suggestions for alternative tasks
        """
        try:
            # Ensure LLM is loaded with "friend" role for helpful suggestions
            if self.llm_agent.current_role != "friend":
                self.llm_agent.load("friend")
            
            # Create handler list for suggestions
            handler_list = [f"• {name}: {reg.description}" for name, reg in self.handler_registry.items()]
            handler_list_text = "\n".join(handler_list[:10])  # Limit to top 10 for context
            
            # Create suggestion prompt
            prompt = self.suggestion_prompt.format(
                user_input=user_input,
                handler_list=handler_list_text
            )
            
            # Generate suggestions using fast_mode
            suggestions = self.llm_agent.generate(
                prompt=prompt,
                max_tokens=400,  # Reasonable length for suggestions
                temperature=0.6,  # Balanced creativity for helpful suggestions
                fast_mode=True   # Quick suggestion generation
            )
            
            return suggestions.strip() if suggestions else "I'm not sure how to help with that request. Please try rephrasing or ask what I can do."
            
        except Exception as e:
            logging.error(f"Error generating suggestions: {e}")
            return "I'm having trouble generating suggestions right now. Please try rephrasing your request or ask what tasks I can help with."
    
    def _create_function_objects(self) -> List[Function]:
        """
        Convert handler registry to Function objects for LLM function calling.
        
        Returns:
            List of Function objects for LLM
        """
        functions = []
        
        for name, registration in self.handler_registry.items():
            function = Function(
                name=name,
                description=f"{registration.description} (Level {registration.task_level})",
                parameters=registration.parameters_schema
            )
            functions.append(function)
        
        return functions
    
    def _format_handler_descriptions(self) -> str:
        """
        Format handler descriptions for LLM context.
        
        Returns:
            Formatted string with all handler descriptions
        """
        descriptions = []
        
        # Group handlers by category
        categories = {}
        for name, reg in self.handler_registry.items():
            if reg.category not in categories:
                categories[reg.category] = []
            categories[reg.category].append((name, reg))
        
        # Format by category
        for category, handlers in categories.items():
            descriptions.append(f"\n{category.upper()} HANDLERS:")
            for name, reg in handlers:
                examples_text = f" Examples: {', '.join(reg.examples[:3])}" if reg.examples else ""
                descriptions.append(f"• {name}: {reg.description} (Level {reg.task_level}){examples_text}")
        
        return "\n".join(descriptions)
    
    def _parse_routing_response(self, response: Response, user_input: str) -> RoutingDecision:
        """
        Parse LLM routing response into RoutingDecision.
        
        Args:
            response: Response from LLM function calling
            user_input: Original user input
            
        Returns:
            RoutingDecision with parsed results
        """
        # Check if LLM made a function call
        if response.function_call:
            handler_name = response.function_call.name
            parameters = response.function_call.arguments
            
            # Validate handler exists
            if handler_name in self.handler_registry:
                return RoutingDecision(
                    handler_name=handler_name,
                    handler_function=self.handler_registry[handler_name].function,
                    parameters=parameters,
                    confidence=0.8,  # High confidence for successful function call
                    reasoning=f"LLM selected {handler_name} via function calling"
                )
            else:
                return RoutingDecision(
                    handler_name="",
                    handler_function=None,
                    parameters={},
                    confidence=0.0,
                    reasoning=f"LLM selected unknown handler: {handler_name}",
                    alternatives=[]
                )
        
        # Check if LLM indicated no match
        if "NO_MATCH:" in response.content:
            explanation = response.content.split("NO_MATCH:")[1].strip()
            return RoutingDecision(
                handler_name="",
                handler_function=None,
                parameters={},
                confidence=0.0,
                reasoning=f"No matching handler: {explanation}",
                alternatives=[]
            )
        
        # Fallback: try to parse function call from content
        function_call = self._parse_function_call_from_text(response.content)
        if function_call and function_call.name in self.handler_registry:
            return RoutingDecision(
                handler_name=function_call.name,
                handler_function=self.handler_registry[function_call.name].function,
                parameters=function_call.arguments,
                confidence=0.6,  # Lower confidence for text parsing
                reasoning="Parsed function call from LLM text response"
            )
        
        # No valid routing found
        return RoutingDecision(
            handler_name="",
            handler_function=None,
            parameters={},
            confidence=0.0,
            reasoning="Could not parse valid routing decision from LLM response",
            alternatives=[]
        )
    
    def _parse_function_call_from_text(self, text: str) -> Optional[FunctionCall]:
        """
        Parse function call from text response as fallback.
        
        Args:
            text: LLM text response
            
        Returns:
            FunctionCall object if found, None otherwise
        """
        try:
            # Look for FUNCTION_CALL: pattern
            if "FUNCTION_CALL:" not in text:
                return None
            
            # Extract function call line
            lines = text.split("\n")
            for line in lines:
                if "FUNCTION_CALL:" in line:
                    call_str = line.split("FUNCTION_CALL:")[1].strip()
                    
                    # Parse function name and arguments
                    if "(" in call_str and ")" in call_str:
                        func_name = call_str.split("(")[0].strip()
                        args_str = call_str.split("(")[1].split(")")[0]
                        
                        # Parse arguments
                        arguments = {}
                        if args_str:
                            for arg in args_str.split(","):
                                if "=" in arg:
                                    key, value = arg.split("=", 1)
                                    arguments[key.strip()] = value.strip().strip("'\"")
                        
                        return FunctionCall(name=func_name, arguments=arguments)
            
        except Exception as e:
            logging.warning(f"Error parsing function call from text: {e}")
        
        return None
    
    def get_registered_handlers(self) -> Dict[str, Dict[str, Any]]:
        """
        Get information about all registered handlers.
        
        Returns:
            Dictionary with handler information
        """
        handlers_info = {}
        
        for name, reg in self.handler_registry.items():
            handlers_info[name] = {
                "description": reg.description,
                "task_level": reg.task_level,
                "category": reg.category,
                "examples": reg.examples,
                "parameters_schema": reg.parameters_schema
            }
        
        return handlers_info
    
    def get_handlers_by_category(self, category: str) -> List[str]:
        """
        Get handlers in a specific category.
        
        Args:
            category: Category name to filter by
            
        Returns:
            List of handler names in the category
        """
        return [name for name, reg in self.handler_registry.items() if reg.category == category]
    
    def get_handlers_by_level(self, task_level: int) -> List[str]:
        """
        Get handlers for a specific task level.
        
        Args:
            task_level: Task level to filter by (1-4)
            
        Returns:
            List of handler names for the task level
        """
        return [name for name, reg in self.handler_registry.items() if reg.task_level == task_level]
    
    def unregister_handler(self, name: str) -> bool:
        """
        Remove a handler from the registry.
        
        Args:
            name: Handler name to remove
            
        Returns:
            True if handler was removed, False if not found
        """
        if name in self.handler_registry:
            del self.handler_registry[name]
            logging.info(f"Unregistered handler: {name}")
            return True
        return False
    
    def clear_handlers(self) -> None:
        """Clear all registered handlers."""
        self.handler_registry.clear()
        logging.info("Cleared all registered handlers")
    
    def get_routing_statistics(self) -> Dict[str, Any]:
        """
        Get statistics about the routing system.
        
        Returns:
            Dictionary with routing statistics
        """
        total_handlers = len(self.handler_registry)
        categories = {}
        levels = {}
        
        for reg in self.handler_registry.values():
            # Count by category
            categories[reg.category] = categories.get(reg.category, 0) + 1
            
            # Count by level
            levels[reg.task_level] = levels.get(reg.task_level, 0) + 1
        
        return {
            "total_handlers": total_handlers,
            "categories": categories,
            "task_levels": levels,
            "handler_names": list(self.handler_registry.keys())
        }