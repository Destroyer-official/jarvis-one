"""
Agentic Loop Manager v2.0 — IRONMAN+ Phase 4
DAG-based execution loop using the new StateGraph engine.
Replaces the old linear task loop with a robust, recoverable state machine.
"""

from typing import Dict, Any, List, Optional
import time

from jarvis_one.core.state_graph import StateGraph, GraphState
from jarvis_one.core.task_planner import TaskPlanner
from jarvis_one.core.react_planner import AdvancedReasoningEngine
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.ui.ui_feedback import get_ui_feedback
from jarvis_one.core.errors import get_logger

logger = get_logger()

class AgenticLoop:
    """
    DAG-based Agentic Loop Executor.
    Uses StateGraph to orchestrate planning, execution, and synthesis.
    """
    def __init__(self, llm_agent: LLMAgent, reasoning_engine: AdvancedReasoningEngine):
        self.llm = llm_agent
        self.planner = TaskPlanner(self.llm)
        self.reasoning = reasoning_engine
        self.ui = get_ui_feedback()
        self.graph = self._build_graph()

    def _build_graph(self) -> StateGraph:
        """Construct the DAG for autonomous task execution."""
        graph = StateGraph("AgenticLoop")

        # Define Nodes
        graph.add_node("plan", self._node_plan, description="Generate HTN Plan")
        graph.add_node("execute_step", self._node_execute_step, description="Execute next sub-task")
        graph.add_node("synthesize", self._node_synthesize, description="Synthesize final output")

        # Define Edges
        graph.set_entry_point("plan")
        graph.add_edge("plan", "execute_step")
        
        # Conditional routing from execute_step
        def route_after_step(state: GraphState) -> str:
            plan = state.data.get("plan", [])
            current_idx = state.data.get("current_step", 0)
            if current_idx < len(plan):
                return "execute_step" # Loop back for next step
            return "synthesize"       # Done, go to synthesis

        graph.add_conditional_edges("execute_step", route_after_step)
        graph.add_edge("synthesize", StateGraph.END)

        return graph.compile()

    # ─────────────────────────────────────────────
    # NODE IMPLEMENTATIONS
    # ─────────────────────────────────────────────

    def _node_plan(self, state: GraphState) -> Dict[str, Any]:
        """Node: Generate the execution plan."""
        goal = state.data.get("goal", "")
        context = state.data.get("context", "")
        
        self.ui.agentic_loop_step(0, 1, "🧠 Decomposing goal into sub-tasks...")
        plan = self.planner.generate_plan(goal, context)
        
        return {
            "plan": plan,
            "current_step": 0,
            "results": [],
            "errors": []
        }

    def _node_execute_step(self, state: GraphState) -> Dict[str, Any]:
        """Node: Execute a single sub-task."""
        plan = state.data.get("plan", [])
        current_idx = state.data.get("current_step", 0)
        results = state.data.get("results", [])
        errors = state.data.get("errors", [])
        context = state.data.get("context", "")

        if current_idx >= len(plan):
            return {} # Should not happen due to routing

        task = plan[current_idx]
        task_desc = task.get("description", "")
        persona = task.get("agent_persona", "brain")

        self.ui.agentic_loop_step(current_idx + 1, len(plan), f"Executing: {task_desc[:50]} [{persona}]")
        logger.info(f"[AgenticLoop] Step {current_idx+1}/{len(plan)}: {task_desc}")

        # Build cumulative context
        step_context = f"Original Goal: {state.data.get('goal')}\n"
        if context:
            step_context += f"System Context:\n{context}\n"
        if results:
            step_context += "\nPrevious Step Results:\n"
            for i, res in enumerate(results):
                step_context += f"Step {i+1}: {res[:200]}...\n"

        # Load appropriate persona
        old_role = self.llm.current_role
        try:
            self.llm.load(persona)
        except Exception:
            pass # fallback to current

        # Execute using AdvancedReasoningEngine (ReAct/ToT)
        res = self.reasoning.execute(task_desc, step_context, strategy="auto")
        
        self.llm.load(old_role) # Restore

        # Handle result
        success = res.get("success", False)
        output = res.get("final_answer", str(res.get("error", "Unknown error")))

        new_results = list(results)
        new_results.append(output)
        
        new_errors = list(errors)
        if not success:
            new_errors.append(f"Step {current_idx+1} failed: {output}")

        return {
            "results": new_results,
            "errors": new_errors,
            "current_step": current_idx + 1
        }

    def _node_synthesize(self, state: GraphState) -> Dict[str, Any]:
        """Node: Synthesize all results into a final answer."""
        self.ui.agentic_loop_step(1, 1, "Synthesizing final output...")
        
        goal = state.data.get("goal", "")
        results = state.data.get("results", [])
        
        if not results:
            return {"final_output": "No tasks were completed.", "success": False}

        prompt = "Synthesize the following task results into a comprehensive response for the user:\n\n"
        prompt += f"USER GOAL: {goal}\n\n"
        for i, res in enumerate(results):
            prompt += f"--- Step {i+1} Result ---\n{res}\n\n"
            
        old_role = self.llm.current_role
        self.llm.load("friend")
        final_output = self.llm.chat_silent([{"role": "user", "content": prompt}])
        self.llm.load(old_role)

        success = len(state.data.get("errors", [])) == 0

        return {
            "final_output": final_output,
            "success": success
        }

    # ─────────────────────────────────────────────
    # PUBLIC API
    # ─────────────────────────────────────────────

    def execute_goal(self, goal: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Entry point to execute a goal through the DAG."""
        context_str = json.dumps(context) if context else ""
        
        initial_state = {
            "goal": goal,
            "context": context_str,
        }
        
        try:
            start_time = time.time()
            final_state = self.graph.invoke(initial_state)
            execution_time = time.time() - start_time
            
            return {
                "success": final_state.get("success", False),
                "final_output": final_state.get("final_output", "Execution failed."),
                "execution_time": execution_time,
                "errors": final_state.get("errors", []),
                "plan": final_state.get("plan", [])
            }
        except Exception as e:
            logger.error(f"Agentic Loop execution failed: {e}")
            return {
                "success": False,
                "final_output": f"Fatal orchestration error: {e}",
                "execution_time": 0.0,
                "errors": [str(e)],
                "plan": []
            }
