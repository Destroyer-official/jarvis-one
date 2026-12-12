"""
Skill-to-Agent Mapping System

Maps skills to appropriate worker agent types based on category and complexity.

Requirements: 23.19, 23.20
"""

import logging
from typing import Dict, Optional
from enum import Enum
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class AgentType(str, Enum):
    """Worker agent types"""
    CODER = "coder"
    THINKER = "thinker"
    RESEARCH = "research"
    VISION = "vision"
    GENERAL = "general"


class ModelComplexity(str, Enum):
    """Model complexity levels"""
    SIMPLE = "simple"
    MEDIUM = "medium"
    COMPLEX = "complex"


@dataclass
class AgentMapping:
    """Agent mapping result"""
    agent_type: AgentType
    model_name: str
    complexity: ModelComplexity


class SkillToAgentMapper:
    """
    Maps skills to appropriate worker agents.
    
    Requirements: 23.19, 23.20
    """
    
    # Category to agent type mapping
    CATEGORY_MAPPING = {
        "Development": AgentType.CODER,
        "Architecture": AgentType.THINKER,
        "Security": AgentType.CODER,
        "Testing": AgentType.CODER,
        "Infrastructure": AgentType.CODER,
        "Data & AI": AgentType.THINKER,
        "Business": AgentType.RESEARCH,
        "Workflow": AgentType.GENERAL
    }
    
    # Model selection by complexity
    MODELS = {
        AgentType.CODER: {
            ModelComplexity.SIMPLE: "qwen2.5-coder:3b-instruct-q4_K_M",
            ModelComplexity.MEDIUM: "qwen2.5-coder:3b-instruct-q4_K_M",
            ModelComplexity.COMPLEX: "qwen2.5-coder:3b-instruct-q4_K_M"
        },
        AgentType.THINKER: {
            ModelComplexity.SIMPLE: "deepseek-r1:1.5b-qwen-distill-q4_K_M",
            ModelComplexity.MEDIUM: "deepseek-r1:1.5b-qwen-distill-q4_K_M",
            ModelComplexity.COMPLEX: "deepseek-r1:1.5b-qwen-distill-q4_K_M"
        },
        AgentType.RESEARCH: {
            ModelComplexity.SIMPLE: "qwen3:1.7b-instruct-q4_K_M",
            ModelComplexity.MEDIUM: "qwen3:1.7b-instruct-q4_K_M",
            ModelComplexity.COMPLEX: "qwen3:1.7b-instruct-q4_K_M"
        },
        AgentType.VISION: {
            ModelComplexity.SIMPLE: "qwen2-vl:2b-instruct-q4_K_M",
            ModelComplexity.MEDIUM: "qwen2-vl:2b-instruct-q4_K_M",
            ModelComplexity.COMPLEX: "qwen2-vl:2b-instruct-q4_K_M"
        },
        AgentType.GENERAL: {
            ModelComplexity.SIMPLE: "qwen3:1.7b-instruct-q4_K_M",
            ModelComplexity.MEDIUM: "qwen3:1.7b-instruct-q4_K_M",
            ModelComplexity.COMPLEX: "qwen3:1.7b-instruct-q4_K_M"
        }
    }
    
    def __init__(self):
        """Initialize mapper."""
        logger.info("Skill-to-Agent Mapper initialized")
    
    def map_skill_to_agent(self, skill_category: str, skill_tags: list = None) -> AgentMapping:
        """
        Map skill to appropriate agent type.
        
        Args:
            skill_category: Skill category
            skill_tags: Optional skill tags for refinement
            
        Returns:
            AgentMapping with agent type and model
        """
        # Map category to agent type
        agent_type = self.CATEGORY_MAPPING.get(skill_category, AgentType.GENERAL)
        
        # Refine based on tags if provided
        if skill_tags:
            agent_type = self._refine_by_tags(agent_type, skill_tags)
        
        # Determine complexity
        complexity = self._determine_complexity(skill_tags or [])
        
        # Get optimal model
        model_name = self.get_optimal_model(agent_type, complexity)
        
        return AgentMapping(
            agent_type=agent_type,
            model_name=model_name,
            complexity=complexity
        )
    
    def _refine_by_tags(self, agent_type: AgentType, tags: list) -> AgentType:
        """Refine agent type based on tags."""
        tags_lower = [t.lower() for t in tags]
        
        # Check for specific tag patterns
        if any(t in tags_lower for t in ["code", "programming", "implementation"]):
            return AgentType.CODER
        elif any(t in tags_lower for t in ["research", "analysis", "investigation"]):
            return AgentType.RESEARCH
        elif any(t in tags_lower for t in ["design", "architecture", "planning"]):
            return AgentType.THINKER
        elif any(t in tags_lower for t in ["image", "vision", "visual"]):
            return AgentType.VISION
        
        return agent_type
    
    def _determine_complexity(self, tags: list) -> ModelComplexity:
        """Determine skill complexity from tags."""
        tags_lower = [t.lower() for t in tags]
        
        # Simple complexity indicators
        if any(t in tags_lower for t in ["simple", "basic", "quick"]):
            return ModelComplexity.SIMPLE
        
        # Complex complexity indicators
        if any(t in tags_lower for t in ["complex", "advanced", "enterprise"]):
            return ModelComplexity.COMPLEX
        
        # Default to medium
        return ModelComplexity.MEDIUM
    
    def get_optimal_model(self, agent_type: AgentType, complexity: ModelComplexity) -> str:
        """Get optimal model for agent type and complexity."""
        return self.MODELS[agent_type][complexity]
