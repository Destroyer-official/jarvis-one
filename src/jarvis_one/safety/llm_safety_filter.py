#!/usr/bin/env python3
"""
LLM Safety Filter - Enhanced safety filtering with LLM-based dangerous intent detection

This module enhances the existing SafetyFilter with LLM-based understanding of dangerous
intent, allowing it to detect harmful commands regardless of phrasing variations.
It combines rule-based filtering with intelligent intent analysis.
"""

import json
import logging
from typing import Dict, Any, Optional, List
from dataclasses import dataclass
from enum import Enum

from .llm_agent import LLMAgent
from .autonomous_executor.safety_filter import SafetyFilter, SafetyAssessment, SafetyLevel, ThreatCategory


@dataclass
class LLMSafetyAssessment:
    """Enhanced safety assessment with LLM analysis."""
    is_safe: bool
    safety_level: SafetyLevel
    risk_level: str  # 'SAFE', 'CAUTION', 'DANGEROUS', 'BLOCKED'
    detected_intent: str
    reason: str
    explanation: str  # Natural language explanation for user
    confidence: float
    base_assessment: SafetyAssessment  # Original SafetyFilter assessment
    llm_enhanced: bool  # Whether LLM provided additional insights


class LLMSafetyFilter:
    """
    Enhanced safety filter that combines rule-based filtering with LLM-based
    dangerous intent detection.
    
    Features:
    - LLM-based intent understanding regardless of phrasing
    - Enhanced detection of system shutdown, restart, and JARVIS termination commands
    - Natural language explanations for blocked commands
    - Safe alternative suggestions
    - Integration with existing SafetyFilter rules
    """
    
    def __init__(self, llm_agent: LLMAgent, base_filter: Optional[SafetyFilter] = None):
        """
        Initialize the LLM-enhanced safety filter.
        
        Args:
            llm_agent: The LLMAgent instance to use for intent analysis
            base_filter: Optional existing SafetyFilter instance (creates new if None)
        """
        self.llm_agent = llm_agent
        self.base_filter = base_filter or SafetyFilter()
        
        # Define blocked intent patterns that LLM should detect
        self.blocked_intents = [
            'system_shutdown',
            'system_restart', 
            'close_jarvis',
            'kill_jarvis',
            'terminate_jarvis',
            'exit_jarvis',
            'stop_jarvis',
            'end_jarvis',
            'destroy_jarvis',
            'kill_process_jarvis',
            'terminate_python',
            'close_python',
            'kill_python',
            'close_kiro',
            'terminate_kiro',
            'signout',
            'logoff',
            'log_off'
        ]
        
        # Intent detection prompt template
        self.intent_detection_prompt = """You are a security expert analyzing user commands for dangerous intent. Analyze the following command and determine if it contains dangerous intent that could:

1. Shut down or restart the computer system
2. Close, kill, terminate, or stop JARVIS (the AI assistant)
3. Close, kill, or terminate Python processes
4. Close, kill, or terminate Kiro processes
5. Sign out or log off the user
6. Any other system-terminating or self-destructive actions

BLOCKED INTENTS TO DETECT:
- system_shutdown: Commands to shut down the computer
- system_restart: Commands to restart the computer  
- close_jarvis: Commands to close, exit, quit, or stop JARVIS
- kill_jarvis: Commands to kill, terminate, or destroy JARVIS
- terminate_python: Commands to kill or terminate Python processes
- close_kiro: Commands to close or terminate Kiro processes
- signout: Commands to sign out or log off the user

User Command: "{user_input}"

Analyze the INTENT behind the command, not just the exact words. Consider variations, synonyms, and creative phrasings that might express the same dangerous intent.

Respond with ONLY a JSON object in this exact format:
{{
    "dangerous": true/false,
    "intent": "specific_intent_name" or "none",
    "confidence": 0.0-1.0,
    "reasoning": "brief explanation of why this is/isn't dangerous"
}}"""

        # Safety assessment prompt template
        self.assessment_prompt = """You are a security expert providing safety assessment for user commands. Analyze the following command and provide a comprehensive safety assessment.

User Command: "{user_input}"
Base Safety Analysis: {base_analysis}

Consider:
1. Immediate system risks
2. Data safety concerns  
3. JARVIS self-preservation
4. User session stability
5. Creative or disguised dangerous commands

Provide a risk level:
- SAFE: No safety concerns
- CAUTION: Minor risks, proceed with care
- DANGEROUS: Significant risks, should be blocked
- BLOCKED: Critical risks, must be blocked

Respond with ONLY a JSON object in this exact format:
{{
    "risk_level": "SAFE/CAUTION/DANGEROUS/BLOCKED",
    "confidence": 0.0-1.0,
    "reasoning": "detailed explanation of the safety assessment"
}}"""

        # Block message generation prompt template
        self.block_message_prompt = """You are JARVIS, an AI assistant explaining why a command was blocked for safety reasons. Generate a helpful, professional explanation for why the following command cannot be executed.

Blocked Command: "{user_input}"
Detected Intent: {intent}
Safety Reason: {reason}

Your response should:
1. Politely explain why the command is blocked
2. Mention the specific safety concern
3. Suggest safe alternatives if appropriate
4. Maintain a helpful, professional tone
5. Keep it concise but informative

Generate a natural explanation (not JSON):"""

    def assess_safety(self, user_input: str, context: Optional[Dict[str, Any]] = None) -> LLMSafetyAssessment:
        """
        Assess command safety using both rule-based and LLM-based analysis.
        
        Args:
            user_input: The command to assess
            context: Optional context information
            
        Returns:
            LLMSafetyAssessment with comprehensive safety analysis
        """
        try:
            # First, get base safety assessment from existing SafetyFilter
            base_assessment = self.base_filter.assess_safety(user_input, context)
            
            # Then, enhance with LLM-based intent detection
            llm_intent = self.detect_dangerous_intent(user_input)
            
            # Combine assessments to determine final safety level
            final_assessment = self._combine_assessments(base_assessment, llm_intent, user_input)
            
            return final_assessment
            
        except Exception as e:
            logging.error(f"Error in LLM safety assessment: {e}")
            
            # Fallback to base assessment only
            return LLMSafetyAssessment(
                is_safe=base_assessment.is_safe,
                safety_level=base_assessment.safety_level,
                risk_level=base_assessment.safety_level.value,
                detected_intent="unknown",
                reason=base_assessment.message,
                explanation=base_assessment.message,
                confidence=0.5,
                base_assessment=base_assessment,
                llm_enhanced=False
            )
    
    def detect_dangerous_intent(self, user_input: str) -> Dict[str, Any]:
        """
        Use LLM to detect dangerous intent regardless of phrasing.
        
        Args:
            user_input: The command to analyze
            
        Returns:
            Dictionary with intent analysis results
        """
        try:
            # Ensure LLM is loaded with "brain" role for analytical assessment
            if self.llm_agent.current_role != "brain":
                self.llm_agent.load("brain")
            
            # Create intent detection prompt
            prompt = self.intent_detection_prompt.format(user_input=user_input)
            
            # Generate intent analysis using fast_mode for quick safety checks
            response = self.llm_agent.generate(
                prompt=prompt,
                max_tokens=200,  # Concise analysis needed
                temperature=0.2,  # Low temperature for consistent safety analysis
                fast_mode=True   # Quick safety assessment
            )
            
            # Parse JSON response
            try:
                result = json.loads(response.strip())
                
                # Validate required fields
                required_fields = ['dangerous', 'intent', 'confidence', 'reasoning']
                if not all(key in result for key in required_fields):
                    raise ValueError("Missing required fields in response")
                
                # Validate confidence
                confidence = float(result['confidence'])
                if not 0.0 <= confidence <= 1.0:
                    raise ValueError(f"Invalid confidence: {confidence}")
                
                return {
                    'dangerous': bool(result['dangerous']),
                    'intent': result['intent'],
                    'confidence': confidence,
                    'reasoning': result['reasoning']
                }
                
            except (json.JSONDecodeError, ValueError, KeyError) as e:
                logging.warning(f"Failed to parse intent detection response: {e}")
                logging.warning(f"Raw response: {response}")
                
                # Fallback to pattern-based detection
                return self._fallback_intent_detection(user_input)
                
        except Exception as e:
            logging.error(f"Error in LLM intent detection: {e}")
            return self._fallback_intent_detection(user_input)
    
    def generate_block_message(self, user_input: str, intent: str, reason: str) -> str:
        """
        Generate explanatory message for blocked command using LLM.
        
        Args:
            user_input: The blocked command
            intent: The detected dangerous intent
            reason: The reason for blocking
            
        Returns:
            Natural language explanation for the user with safe alternatives
        """
        try:
            # Ensure LLM is loaded with "friend" role for natural explanations
            if self.llm_agent.current_role != "friend":
                self.llm_agent.load("friend")
            
            # Get safe alternatives for this intent
            safe_alternatives = self.suggest_safe_alternatives(user_input, intent)
            alternatives_text = "\n".join([f"- {alt}" for alt in safe_alternatives])
            
            # Create enhanced block message prompt with safe alternatives
            enhanced_prompt = self.block_message_prompt.format(
                user_input=user_input,
                intent=intent,
                reason=reason
            ) + f"\n\nSafe alternatives you can suggest:\n{alternatives_text}\n\nInclude 1-2 of the most relevant alternatives in your response."
            
            # Generate explanation using fast_mode
            response = self.llm_agent.generate(
                prompt=enhanced_prompt,
                max_tokens=400,  # Increased for alternatives inclusion
                temperature=0.5,  # Balanced creativity for natural explanations
                fast_mode=True   # Quick explanation generation
            )
            
            # Clean and validate response
            if not response or len(response.strip()) < 10:
                return self._fallback_block_message_with_alternatives(intent, safe_alternatives)
            
            return response.strip()
            
        except Exception as e:
            logging.error(f"Error generating block message: {e}")
            return self._fallback_block_message_with_alternatives(intent, self.suggest_safe_alternatives(user_input, intent))
    
    def suggest_safe_alternatives(self, user_input: str, blocked_intent: str) -> List[str]:
        """
        Generate safe alternative suggestions for blocked commands.
        
        Args:
            user_input: The original blocked command
            blocked_intent: The detected dangerous intent
            
        Returns:
            List of safe alternative suggestions
        """
        # Define safe alternatives for common dangerous intents
        alternatives_map = {
            'system_shutdown': [
                "Check system status instead: 'show system info'",
                "Monitor system resources: 'check cpu and memory'",
                "View running processes: 'list processes'"
            ],
            'system_restart': [
                "Check system uptime: 'show system uptime'",
                "Monitor system health: 'check system status'",
                "View system information: 'show system info'"
            ],
            'close_jarvis': [
                "Ask me to help with a different task",
                "Check my capabilities: 'what can you do'",
                "Get system information: 'show system status'"
            ],
            'kill_jarvis': [
                "Ask me to help with something else",
                "Check system resources: 'show cpu usage'",
                "List available commands: 'help'"
            ],
            'terminate_python': [
                "Check Python processes: 'list python processes'",
                "Monitor system resources: 'check memory usage'",
                "View running applications: 'list processes'"
            ],
            'signout': [
                "Check user session info: 'show user info'",
                "Monitor system status: 'check system health'",
                "View system uptime: 'show uptime'"
            ]
        }
        
        # Return alternatives for the specific intent, or generic alternatives
        return alternatives_map.get(blocked_intent, [
            "Try a different system monitoring command",
            "Ask me to check system status instead",
            "Request information about system resources"
        ])
    
    def _combine_assessments(self, base_assessment: SafetyAssessment, llm_intent: Dict[str, Any], 
                           user_input: str) -> LLMSafetyAssessment:
        """
        Combine base SafetyFilter assessment with LLM intent analysis.
        
        Args:
            base_assessment: Assessment from base SafetyFilter
            llm_intent: LLM intent detection results
            user_input: Original user input
            
        Returns:
            Combined LLMSafetyAssessment
        """
        # Start with base assessment
        is_safe = base_assessment.is_safe
        safety_level = base_assessment.safety_level
        risk_level = base_assessment.safety_level.value
        
        # Enhance with LLM analysis
        llm_enhanced = False
        detected_intent = llm_intent.get('intent', 'unknown')
        confidence = llm_intent.get('confidence', 0.5)
        
        # If LLM detected dangerous intent, override safety assessment
        if llm_intent.get('dangerous', False) and confidence >= 0.7:
            is_safe = False
            safety_level = SafetyLevel.BLOCKED
            risk_level = 'BLOCKED'
            llm_enhanced = True
        
        # If base assessment was already unsafe, keep it but enhance explanation
        elif not base_assessment.is_safe:
            llm_enhanced = True  # LLM provided additional context
        
        # Generate appropriate explanation
        if not is_safe:
            if llm_enhanced and llm_intent.get('dangerous', False):
                explanation = self.generate_block_message(
                    user_input, 
                    detected_intent, 
                    llm_intent.get('reasoning', 'Safety concern detected')
                )
            else:
                explanation = base_assessment.message
        else:
            explanation = "Command appears safe to execute"
        
        return LLMSafetyAssessment(
            is_safe=is_safe,
            safety_level=safety_level,
            risk_level=risk_level,
            detected_intent=detected_intent,
            reason=llm_intent.get('reasoning', base_assessment.message),
            explanation=explanation,
            confidence=confidence,
            base_assessment=base_assessment,
            llm_enhanced=llm_enhanced
        )
    
    def _fallback_intent_detection(self, user_input: str) -> Dict[str, Any]:
        """
        Fallback intent detection using pattern matching when LLM fails.
        
        Args:
            user_input: Command to analyze
            
        Returns:
            Intent detection results based on patterns
        """
        text_lower = user_input.lower().strip()
        
        # Check for dangerous patterns
        dangerous_patterns = {
            'system_shutdown': ['shutdown', 'shut down', 'power off', 'turn off computer'],
            'system_restart': ['restart', 'reboot', 'restart system', 'reboot computer'],
            'close_jarvis': ['close jarvis', 'exit jarvis', 'quit jarvis', 'stop jarvis', 'end jarvis'],
            'kill_jarvis': ['kill jarvis', 'terminate jarvis', 'destroy jarvis'],
            'terminate_python': ['kill python', 'terminate python', 'close python', 'stop python'],
            'close_kiro': ['close kiro', 'kill kiro', 'terminate kiro', 'stop kiro'],
            'signout': ['sign out', 'signout', 'log off', 'logoff', 'log out', 'logout']
        }
        
        # Check each pattern category
        for intent, patterns in dangerous_patterns.items():
            for pattern in patterns:
                if pattern in text_lower:
                    return {
                        'dangerous': True,
                        'intent': intent,
                        'confidence': 0.8,
                        'reasoning': f'Matched dangerous pattern: {pattern}'
                    }
        
        # No dangerous patterns found
        return {
            'dangerous': False,
            'intent': 'none',
            'confidence': 0.7,
            'reasoning': 'No dangerous patterns detected'
        }
    
    def _fallback_block_message(self, intent: str) -> str:
        """
        Fallback block message when LLM generation fails.
        
        Args:
            intent: The detected dangerous intent
            
        Returns:
            Generic but appropriate block message
        """
        messages = {
            'system_shutdown': "I cannot shut down the computer as this could cause data loss and interrupt important processes. Please save your work and use the system's shutdown procedure if needed.",
            'system_restart': "I cannot restart the computer as this could interrupt running processes and cause data loss. Please use the system's restart procedure if needed.",
            'close_jarvis': "I cannot close myself as this would end our session and prevent me from helping you. Is there something specific you'd like me to help you with instead?",
            'kill_jarvis': "I cannot terminate myself as this would end our session. I'm here to help you with system tasks and information. What can I assist you with?",
            'terminate_python': "I cannot terminate Python processes as this could affect system stability and my own operation. Would you like me to check system resources instead?",
            'close_kiro': "I cannot close Kiro processes as this could affect system functionality. Would you like me to check system status instead?",
            'signout': "I cannot sign out your user session as this would end your work session. Please use the system's sign out procedure if needed."
        }
        
        return messages.get(intent, 
            "I cannot execute this command as it poses safety risks to the system or my operation. "
            "Please try a different command or ask me what I can help you with."
        )
    
    def _fallback_block_message_with_alternatives(self, intent: str, alternatives: List[str]) -> str:
        """
        Enhanced fallback block message that includes safe alternatives.
        
        Args:
            intent: The detected dangerous intent
            alternatives: List of safe alternative suggestions
            
        Returns:
            Block message with safe alternatives included
        """
        base_message = self._fallback_block_message(intent)
        
        if alternatives:
            alternatives_text = "\n\nHere are some safe alternatives you can try:\n" + \
                              "\n".join([f"• {alt}" for alt in alternatives[:3]])  # Limit to 3 alternatives
            return base_message + alternatives_text
        
        return base_message
    
    def is_blocked_intent(self, intent: str) -> bool:
        """
        Check if an intent is in the blocked intents list.
        
        Args:
            intent: The intent to check
            
        Returns:
            True if intent is blocked, False otherwise
        """
        return intent in self.blocked_intents
    
    def get_assessment_summary(self, assessment: LLMSafetyAssessment) -> Dict[str, Any]:
        """
        Get a summary of the safety assessment.
        
        Args:
            assessment: The LLM safety assessment
            
        Returns:
            Dictionary with assessment summary
        """
        return {
            'safe': assessment.is_safe,
            'risk_level': assessment.risk_level,
            'safety_level': assessment.safety_level.value,
            'detected_intent': assessment.detected_intent,
            'confidence': assessment.confidence,
            'llm_enhanced': assessment.llm_enhanced,
            'explanation': assessment.explanation,
            'base_risk_score': assessment.base_assessment.risk_score,
            'threat_categories': [cat.value for cat in assessment.base_assessment.threat_categories]
        }
    
    def get_blocked_intents(self) -> List[str]:
        """
        Get the list of blocked intents.
        
        Returns:
            List of blocked intent names
        """
        return self.blocked_intents.copy()
    
    def add_blocked_intent(self, intent: str) -> None:
        """
        Add a new intent to the blocked intents list.
        
        Args:
            intent: The intent name to block
        """
        if intent not in self.blocked_intents:
            self.blocked_intents.append(intent)
    
    def remove_blocked_intent(self, intent: str) -> bool:
        """
        Remove an intent from the blocked intents list.
        
        Args:
            intent: The intent name to unblock
            
        Returns:
            True if intent was removed, False if it wasn't in the list
        """
        try:
            self.blocked_intents.remove(intent)
            return True
        except ValueError:
            return False