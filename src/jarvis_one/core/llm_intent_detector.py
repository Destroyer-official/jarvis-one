#!/usr/bin/env python3
"""
LLM Intent Detector - Natural language intent classification and extraction

This module replaces pattern matching with LLM-based intent classification and extraction.
It uses the existing LLMAgent infrastructure to understand user goals from natural language
input and extract task parameters intelligently.
"""

import json
import logging
from typing import Dict, Any, Optional
from dataclasses import dataclass

from .llm_agent import LLMAgent


@dataclass
class IntentClassification:
    """Represents the result of intent classification."""
    intent_type: str  # 'conversation' or 'task'
    confidence: float  # 0.0 to 1.0
    reasoning: str  # LLM's reasoning for the classification


@dataclass
class TaskIntent:
    """Represents extracted task intent and parameters."""
    intent: str  # e.g., 'cpu_monitoring', 'file_cleanup', 'system_info'
    task_level: int  # 1-4 based on complexity
    parameters: Dict[str, Any]  # Extracted parameters
    confidence: float  # 0.0 to 1.0
    reasoning: str  # LLM's reasoning for the extraction


class LLMIntentDetector:
    """
    Detects user intent using LLM-based natural language understanding.
    
    Replaces hardcoded pattern matching with intelligent intent classification
    and task parameter extraction using the existing LLMAgent infrastructure.
    """
    
    def __init__(self, llm_agent: LLMAgent):
        """
        Initialize the intent detector with an LLMAgent instance.
        
        Args:
            llm_agent: The LLMAgent instance to use for intent detection
        """
        self.llm_agent = llm_agent
        
        # Intent classification prompt template
        self.classification_prompt = """You are an expert at understanding user intent. Analyze the following user input and classify it as either 'conversation' or 'task'.

CONVERSATION: Greetings, casual questions, thanks, identity questions, general chat
TASK: Requests to perform system operations, file management, data processing, monitoring, etc.

User Input: "{user_input}"

Respond with ONLY a JSON object in this exact format:
{{
    "type": "conversation" or "task",
    "confidence": 0.0-1.0,
    "reasoning": "brief explanation of your classification"
}}"""

        # Task extraction prompt template
        self.extraction_prompt = """You are an expert at extracting task intent from natural language. Analyze the user's request and extract:

1. INTENT: What the user wants to accomplish (use descriptive names like 'cpu_monitoring', 'file_cleanup', 'system_info')
2. TASK_LEVEL: Complexity level (1=basic info, 2=system operations, 3=file/process management, 4=advanced automation)
3. PARAMETERS: Any specific parameters mentioned (file paths, process names, thresholds, etc.)

User Input: "{user_input}"

TASK LEVEL GUIDELINES:
- Level 1: Basic system information (CPU usage, disk space, time, weather)
- Level 2: System operations (list processes, network info, system stats)
- Level 3: File/process management (find files, kill processes, clean temp files)
- Level 4: Advanced automation (create projects, web scrapers, complex analysis)

Respond with ONLY a JSON object in this exact format:
{{
    "intent": "descriptive_intent_name",
    "task_level": 1-4,
    "parameters": {{"key": "value"}},
    "confidence": 0.0-1.0,
    "reasoning": "brief explanation of your extraction"
}}"""

        # Clarification prompt template
        self.clarification_prompt = """The user's request is ambiguous. Generate a helpful clarifying question to better understand what they want to accomplish.

User Input: "{user_input}"
Ambiguity: {ambiguity}

Generate a natural, helpful question that will clarify their intent. Be specific about what information you need."""

    def classify_input(self, user_input: str) -> IntentClassification:
        """
        Classify if input is conversation or task using LLM.
        
        Args:
            user_input: The user's input to classify
            
        Returns:
            IntentClassification with type, confidence, and reasoning
        """
        try:
            # Ensure LLM is loaded with "brain" role for analytical tasks
            if self.llm_agent.current_role != "brain":
                self.llm_agent.load("brain")
            
            # Create classification prompt
            prompt = self.classification_prompt.format(user_input=user_input)
            
            # Generate classification using fast_mode for quick response
            response = self.llm_agent.generate(
                prompt=prompt,
                max_tokens=200,  # Short response needed
                temperature=0.3,  # Lower temperature for consistent classification
                fast_mode=True   # Quick classification
            )
            
            # Parse JSON response
            try:
                result = json.loads(response.strip())
                
                # Validate required fields
                if not all(key in result for key in ['type', 'confidence', 'reasoning']):
                    raise ValueError("Missing required fields in response")
                
                # Validate type
                if result['type'] not in ['conversation', 'task']:
                    raise ValueError(f"Invalid type: {result['type']}")
                
                # Validate confidence
                confidence = float(result['confidence'])
                if not 0.0 <= confidence <= 1.0:
                    raise ValueError(f"Invalid confidence: {confidence}")
                
                return IntentClassification(
                    intent_type=result['type'],
                    confidence=confidence,
                    reasoning=result['reasoning']
                )
                
            except (json.JSONDecodeError, ValueError, KeyError) as e:
                logging.warning(f"Failed to parse classification response: {e}")
                logging.warning(f"Raw response: {response}")
                
                # Fallback classification based on simple heuristics
                return self._fallback_classification(user_input)
                
        except Exception as e:
            logging.error(f"Error in intent classification: {e}")
            return self._fallback_classification(user_input)
    
    def extract_task_intent(self, user_input: str) -> TaskIntent:
        """
        Extract task intent and parameters from natural language.
        
        Args:
            user_input: The user's task request
            
        Returns:
            TaskIntent with intent, level, parameters, confidence, and reasoning
        """
        try:
            # Ensure LLM is loaded with "brain" role for analytical tasks
            if self.llm_agent.current_role != "brain":
                self.llm_agent.load("brain")
            
            # Create extraction prompt
            prompt = self.extraction_prompt.format(user_input=user_input)
            
            # Generate extraction using fast_mode for quick response
            response = self.llm_agent.generate(
                prompt=prompt,
                max_tokens=300,  # More tokens for detailed extraction
                temperature=0.3,  # Lower temperature for consistent extraction
                fast_mode=True   # Quick extraction
            )
            
            # Parse JSON response
            try:
                result = json.loads(response.strip())
                
                # Validate required fields
                required_fields = ['intent', 'task_level', 'parameters', 'confidence', 'reasoning']
                if not all(key in result for key in required_fields):
                    raise ValueError("Missing required fields in response")
                
                # Validate task_level
                task_level = int(result['task_level'])
                if not 1 <= task_level <= 4:
                    raise ValueError(f"Invalid task_level: {task_level}")
                
                # Validate confidence
                confidence = float(result['confidence'])
                if not 0.0 <= confidence <= 1.0:
                    raise ValueError(f"Invalid confidence: {confidence}")
                
                # Ensure parameters is a dict
                parameters = result['parameters']
                if not isinstance(parameters, dict):
                    parameters = {}
                
                return TaskIntent(
                    intent=result['intent'],
                    task_level=task_level,
                    parameters=parameters,
                    confidence=confidence,
                    reasoning=result['reasoning']
                )
                
            except (json.JSONDecodeError, ValueError, KeyError) as e:
                logging.warning(f"Failed to parse extraction response: {e}")
                logging.warning(f"Raw response: {response}")
                
                # Fallback extraction based on simple heuristics
                return self._fallback_extraction(user_input)
                
        except Exception as e:
            logging.error(f"Error in task intent extraction: {e}")
            return self._fallback_extraction(user_input)
    
    def ask_clarification(self, user_input: str, ambiguity: str) -> str:
        """
        Generate clarifying question when intent is ambiguous.
        
        Args:
            user_input: The ambiguous user input
            ambiguity: Description of what is ambiguous
            
        Returns:
            Clarifying question generated by LLM
        """
        try:
            # Ensure LLM is loaded with "friend" role for natural questions
            if self.llm_agent.current_role != "friend":
                self.llm_agent.load("friend")
            
            # Create clarification prompt
            prompt = self.clarification_prompt.format(
                user_input=user_input,
                ambiguity=ambiguity
            )
            
            # Generate clarification using fast_mode
            response = self.llm_agent.generate(
                prompt=prompt,
                max_tokens=150,  # Concise clarifying question
                temperature=0.5,  # Balanced creativity for natural questions
                fast_mode=True   # Quick clarification
            )
            
            # Clean and validate response
            if not response or len(response.strip()) < 5:
                return f"Could you please clarify what you'd like me to do? {ambiguity}"
            
            return response.strip()
            
        except Exception as e:
            logging.error(f"Error generating clarification: {e}")
            return f"I'm not sure I understand. Could you please be more specific about what you'd like me to do?"
    
    def _fallback_classification(self, user_input: str) -> IntentClassification:
        """
        Fallback classification using simple heuristics when LLM fails.
        
        Args:
            user_input: User input to classify
            
        Returns:
            IntentClassification based on heuristics
        """
        text_lower = user_input.lower().strip()
        
        # Conversational patterns
        conversational_patterns = [
            'hi', 'hello', 'hey', 'greetings', 'good morning', 'good afternoon', 'good evening',
            'how are you', 'how r u', 'whats up', "what's up", 'sup',
            'thank you', 'thanks', 'thx', 'appreciate',
            'who are you', 'what are you', 'introduce yourself',
            'what can you do', 'help me', 'capabilities'
        ]
        
        # Task patterns
        task_patterns = [
            'show', 'check', 'find', 'list', 'get', 'clean', 'delete', 'create',
            'run', 'execute', 'start', 'stop', 'install', 'update', 'monitor',
            'cpu', 'memory', 'disk', 'process', 'file', 'folder', 'system',
            'network', 'status', 'usage', 'space', 'info', 'temp', 'cleanup'
        ]
        
        # Check for conversational patterns
        if any(pattern in text_lower for pattern in conversational_patterns):
            return IntentClassification(
                intent_type='conversation',
                confidence=0.8,
                reasoning='Matched conversational patterns'
            )
        
        # Check for task patterns
        if any(pattern in text_lower for pattern in task_patterns):
            return IntentClassification(
                intent_type='task',
                confidence=0.8,
                reasoning='Matched task patterns'
            )
        
        # Default to conversation for short, unclear inputs
        if len(user_input.split()) <= 3:
            return IntentClassification(
                intent_type='conversation',
                confidence=0.6,
                reasoning='Short input, likely conversational'
            )
        
        # Default to task for longer inputs
        return IntentClassification(
            intent_type='task',
            confidence=0.6,
            reasoning='Longer input, likely task-oriented'
        )
    
    def _fallback_extraction(self, user_input: str) -> TaskIntent:
        """
        Fallback task extraction using simple heuristics when LLM fails.
        
        Args:
            user_input: User input to extract from
            
        Returns:
            TaskIntent based on heuristics
        """
        text_lower = user_input.lower().strip()
        
        # Simple intent mapping based on keywords (order matters - more specific first)
        intent_mapping = [
            # Multi-word patterns first (more specific)
            ('list processes', 'process_management', 2),
            ('list files', 'file_management', 3),
            ('find files', 'search_task', 2),
            ('clean temp', 'cleanup_task', 3),
            ('create project', 'creation_task', 4),
            ('check cpu', 'cpu_monitoring', 1),
            ('check memory', 'memory_monitoring', 1),
            ('check disk', 'disk_monitoring', 1),
            # Single word patterns
            ('find', 'search_task', 2),
            ('clean', 'cleanup_task', 3),
            ('create', 'creation_task', 4),
            ('delete', 'deletion_task', 3),
            ('monitor', 'monitoring_task', 2),
            ('cpu', 'cpu_monitoring', 1),
            ('memory', 'memory_monitoring', 1),
            ('disk', 'disk_monitoring', 1),
            ('process', 'process_management', 2),
            ('file', 'file_management', 3),
            ('folder', 'file_management', 3),
            ('list', 'list_task', 1)
        ]
        
        # Find matching intent (first match wins)
        for pattern, intent, level in intent_mapping:
            if pattern in text_lower:
                return TaskIntent(
                    intent=intent,
                    task_level=level,
                    parameters={'query': user_input},
                    confidence=0.7,
                    reasoning=f'Matched pattern: {pattern}'
                )
        
        # Default generic task
        return TaskIntent(
            intent='generic_task',
            task_level=2,
            parameters={'query': user_input},
            confidence=0.5,
            reasoning='No specific patterns matched, generic task'
        )
    
    def is_high_confidence(self, classification: IntentClassification) -> bool:
        """
        Check if classification confidence is high enough for automatic processing.
        
        Args:
            classification: The intent classification result
            
        Returns:
            True if confidence is above threshold (0.7)
        """
        return classification.confidence >= 0.7
    
    def needs_clarification(self, classification: IntentClassification) -> bool:
        """
        Check if classification needs clarification due to low confidence.
        
        Args:
            classification: The intent classification result
            
        Returns:
            True if confidence is below threshold and clarification is needed
        """
        return classification.confidence < 0.7
    
    def get_classification_summary(self, classification: IntentClassification) -> Dict[str, Any]:
        """
        Get a summary of the classification result.
        
        Args:
            classification: The intent classification result
            
        Returns:
            Dictionary with classification details
        """
        return {
            'type': classification.intent_type,
            'confidence': classification.confidence,
            'confidence_level': 'high' if classification.confidence >= 0.7 else 'low',
            'needs_clarification': classification.confidence < 0.7,
            'reasoning': classification.reasoning
        }
    
    def get_task_summary(self, task_intent: TaskIntent) -> Dict[str, Any]:
        """
        Get a summary of the task intent extraction result.
        
        Args:
            task_intent: The task intent extraction result
            
        Returns:
            Dictionary with task intent details
        """
        return {
            'intent': task_intent.intent,
            'task_level': task_intent.task_level,
            'complexity': ['', 'basic', 'intermediate', 'advanced', 'expert'][task_intent.task_level],
            'parameters': task_intent.parameters,
            'confidence': task_intent.confidence,
            'confidence_level': 'high' if task_intent.confidence >= 0.7 else 'low',
            'needs_clarification': task_intent.confidence < 0.7,
            'reasoning': task_intent.reasoning
        }