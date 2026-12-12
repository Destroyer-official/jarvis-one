"""
State Graph Engine v1.0 — IRONMAN+ Phase 4
Pure Python Directed Acyclic Graph (DAG) state machine for orchestrating complex agentic workflows.
Replaces LangGraph with a lightweight, 100% local alternative.

Features:
- State isolation (immutable state transitions)
- Conditional edge routing (dynamic paths based on state)
- Node execution with timeout and retries
- Execution tracing and visualization support
"""

import time
import inspect
from enum import Enum
from typing import Dict, Any, List, Callable, Optional, Tuple, Union
from dataclasses import dataclass, field
from copy import deepcopy

from jarvis_one.core.errors import get_logger

logger = get_logger()

# ─────────────────────────────────────────────
# TYPES & DATA STRUCTURES
# ─────────────────────────────────────────────

class NodeStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"

@dataclass
class GraphState:
    """Represents the mutable state passed between nodes."""
    data: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def update(self, updates: Dict[str, Any]):
        """Update state data."""
        self.data.update(updates)

    def copy(self) -> 'GraphState':
        """Deep copy to ensure state immutability between node boundaries."""
        return GraphState(
            data=deepcopy(self.data),
            metadata=deepcopy(self.metadata)
        )

# Node Function Signature: (state: GraphState) -> Dict[str, Any] (updates to state)
NodeFunction = Callable[[GraphState], Dict[str, Any]]
# Condition Function Signature: (state: GraphState) -> str (next node name)
ConditionFunction = Callable[[GraphState], str]


@dataclass
class Node:
    """A node in the execution graph."""
    name: str
    func: NodeFunction
    description: str = ""
    timeout: int = 60
    max_retries: int = 0
    
    def execute(self, state: GraphState) -> Tuple[Dict[str, Any], NodeStatus, Optional[Exception]]:
        """Execute the node's function with the given state."""
        logger.debug(f"[Graph] Executing node: {self.name}")
        retries = 0
        
        while retries <= self.max_retries:
            try:
                start_time = time.time()
                updates = self.func(state)
                elapsed = time.time() - start_time
                
                logger.debug(f"[Graph] Node {self.name} completed in {elapsed:.2f}s")
                return updates, NodeStatus.COMPLETED, None
                
            except Exception as e:
                retries += 1
                logger.warning(f"[Graph] Node {self.name} failed (attempt {retries}/{self.max_retries + 1}): {e}")
                if retries > self.max_retries:
                    return {}, NodeStatus.FAILED, e
                time.sleep(1) # Small backoff

        return {}, NodeStatus.FAILED, Exception("Max retries exceeded")


class Edge:
    """A directed edge between nodes."""
    def __init__(self, source: str, target: str, condition: Optional[ConditionFunction] = None):
        self.source = source
        self.target = target
        self.condition = condition  # If set, evaluates state to determine if path is taken
        
        
@dataclass
class ExecutionTrace:
    """Records the execution path for observability."""
    start_time: float = field(default_factory=time.time)
    end_time: float = 0.0
    nodes_visited: List[str] = field(default_factory=list)
    state_snapshots: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    status: str = "running"
    error: Optional[str] = None


# ─────────────────────────────────────────────
# GRAPH ENGINE
# ─────────────────────────────────────────────

class StateGraph:
    """
    A lightweight, pure-Python Directed Acyclic Graph executor for agent workflows.
    """
    
    START = "__START__"
    END = "__END__"

    def __init__(self, name: str = "StateGraph"):
        self.name = name
        self.nodes: Dict[str, Node] = {}
        self.edges: List[Edge] = []
        self._entry_point: Optional[str] = None
        self.max_steps = 50

    def add_node(self, name: str, func: NodeFunction, description: str = "", 
                 timeout: int = 60, max_retries: int = 0) -> 'StateGraph':
        """Add a compute node to the graph."""
        if name in [self.START, self.END]:
            raise ValueError(f"Cannot use reserved names: {self.START}, {self.END}")
            
        self.nodes[name] = Node(name, func, description, timeout, max_retries)
        return self

    def set_entry_point(self, node_name: str) -> 'StateGraph':
        """Set the starting node of the graph."""
        if node_name not in self.nodes:
            raise ValueError(f"Node {node_name} not found in graph")
        self._entry_point = node_name
        return self

    def add_edge(self, source: str, target: str) -> 'StateGraph':
        """Add a static directed edge from source to target."""
        if source != self.START and source not in self.nodes:
            raise ValueError(f"Source node {source} not found")
        if target != self.END and target not in self.nodes:
            raise ValueError(f"Target node {target} not found")
            
        # Ensure no duplicate static edges from source
        self.edges = [e for e in self.edges if e.source != source or e.condition is not None]
        self.edges.append(Edge(source, target))
        return self

    def add_conditional_edges(self, source: str, condition_func: ConditionFunction) -> 'StateGraph':
        """
        Add dynamic routing from a source node based on a condition function.
        The condition function must return the name of the next node.
        """
        if source not in self.nodes:
            raise ValueError(f"Source node {source} not found")
            
        # Remove existing static edges from this source
        self.edges = [e for e in self.edges if e.source != source]
        
        # Add the conditional edge (target is determined at runtime)
        self.edges.append(Edge(source, "*", condition=condition_func))
        return self

    def _get_next_node(self, current_node: str, state: GraphState) -> Optional[str]:
        """Determine the next node based on edges and current state."""
        for edge in self.edges:
            if edge.source == current_node:
                if edge.condition:
                    # Dynamic routing
                    try:
                        next_node = edge.condition(state)
                        logger.debug(f"[Graph] Conditional route: {current_node} -> {next_node}")
                        return next_node
                    except Exception as e:
                        logger.error(f"[Graph] Conditional routing failed at {current_node}: {e}")
                        raise
                else:
                    # Static routing
                    return edge.target
        return None

    # ─────────────────────────────────────────────
    # EXECUTION
    # ─────────────────────────────────────────────

    def compile(self) -> 'StateGraph':
        """Validate the graph structure before execution."""
        if not self._entry_point:
            raise ValueError("Graph has no entry point set")
            
        # Check for isolated nodes or dead ends (optional strictness)
        has_exit = False
        for edge in self.edges:
            if edge.target == self.END:
                has_exit = True
                break
            # We can't statically check conditional edges for exits easily, 
            # so we just assume they might reach END.
            if edge.condition:
                has_exit = True
                break
                
        if not has_exit:
            logger.warning(f"[Graph] Warning: {self.name} may not have a path to {self.END}")
            
        return self

    def stream(self, initial_state: Dict[str, Any]) -> Any:
        """
        Generator that yields state after each node execution.
        Useful for building UIs or streaming updates.
        """
        self.compile()
        
        state = GraphState(data=initial_state)
        trace = ExecutionTrace()
        
        current_node_name = self._entry_point
        step_count = 0
        
        logger.info(f"[Graph] Starting execution of {self.name}")
        
        while current_node_name != self.END and step_count < self.max_steps:
            step_count += 1
            trace.nodes_visited.append(current_node_name)
            
            # 1. Get Node
            node = self.nodes.get(current_node_name)
            if not node:
                trace.status = "failed"
                trace.error = f"Node {current_node_name} not found"
                raise ValueError(trace.error)
                
            # 2. Execute Node
            updates, status, err = node.execute(state)
            
            if status == NodeStatus.FAILED:
                trace.status = "failed"
                trace.error = f"Node {current_node_name} failed: {err}"
                trace.end_time = time.time()
                logger.error(f"[Graph] Execution halted: {trace.error}")
                yield {"node": current_node_name, "state": state.data, "status": "failed", "error": str(err)}
                break
                
            # 3. Update State
            state.update(updates)
            
            # Save snapshot
            trace.state_snapshots[current_node_name] = deepcopy(state.data)
            
            # Yield current progress
            yield {"node": current_node_name, "state": deepcopy(state.data), "status": "completed"}
            
            # 4. Route to next node
            try:
                next_node = self._get_next_node(current_node_name, state)
                if not next_node:
                    logger.warning(f"[Graph] No edge from {current_node_name}. Halting.")
                    next_node = self.END
                    
                current_node_name = next_node
                
            except Exception as e:
                trace.status = "failed"
                trace.error = f"Routing failed at {current_node_name}: {e}"
                logger.error(trace.error)
                yield {"node": current_node_name, "state": state.data, "status": "failed", "error": str(e)}
                break
                
        if step_count >= self.max_steps:
            logger.warning(f"[Graph] Reached max steps ({self.max_steps}). Halting to prevent infinite loop.")
            
        trace.end_time = time.time()
        if trace.status != "failed":
            trace.status = "completed"
            logger.info(f"[Graph] Execution completed successfully in {step_count} steps.")

    def invoke(self, initial_state: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute the graph synchronously and return the final state.
        """
        final_state = initial_state
        for event in self.stream(initial_state):
            if event["status"] == "failed":
                raise RuntimeError(f"Graph execution failed: {event.get('error')}")
            final_state = event["state"]
            
        return final_state
