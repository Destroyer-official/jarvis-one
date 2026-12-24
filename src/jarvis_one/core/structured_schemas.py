"""
Structured Schemas for Agent Communication

IRONMAN+ Phase 4: Validated, type-safe data structures for agent inputs and outputs 
using Pydantic. Replaces fragile regex/JSON parsing.
"""

from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional, Literal


class ATIFStepRecord(BaseModel):
    """Validated immutable ATIF step-trace record."""

    run_id: str = Field(min_length=1)
    step_id: int = Field(ge=0)
    observation: str = ""
    tool: str = Field(min_length=1)
    arguments: Dict[str, Any] = Field(default_factory=dict)
    latency_ms: float = Field(default=0.0, ge=0.0)
    exit_code: Optional[int] = None
    verifier_result: str = ""

class SubTaskSchema(BaseModel):
    """A decomposed subtask from the supervisor."""
    id: int
    description: str
    assigned_role: str
    dependencies: List[int] = []

class TaskDecomposition(BaseModel):
    """Supervisor's task decomposition output."""
    subtasks: List[SubTaskSchema]
    reasoning: str
    estimated_complexity: int = Field(ge=1, le=10)

class ToolCallRequest(BaseModel):
    """Validated tool invocation request."""
    tool_name: str
    parameters: Dict[str, Any]
    confidence: float = Field(ge=0.0, le=1.0)
    
class AgentResponse(BaseModel):
    """Standardized agent response format."""
    success: bool
    output: str
    evidence: List[str] = []
    confidence: float
    tokens_used: int = 0
    
class MemoryFact(BaseModel):
    """Validated memory fact for storage."""
    key: str
    value: str
    scope: str
    confidence: float
    decision: str  # ADD/UPDATE/DELETE/NOOP
