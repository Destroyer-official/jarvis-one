"""
Supervisor Orchestrator v2.0 — IRONMAN+ Phase 4
High-level cognitive routing, hierarchy, and delegation.
Wired to use the new pure-Python DAG StateGraph and AgenticLoop.
"""

from typing import Dict, Any
import json

from jarvis_one.core.errors import get_logger
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.agents.router_agent import RouterAgent
from jarvis_one.skills.tool_system import UnifiedToolSystem
from jarvis_one.core.external_verifier import ExternalVerifier
from jarvis_one.core.react_planner import AdvancedReasoningEngine
from jarvis_one.memory.unified_memory import UnifiedMemory
from jarvis_one.core.execution_tracer import ExecutionTracer, StepType
from jarvis_one.core.agentic_loop import AgenticLoop

logger = get_logger()

# ─────────────────────────────────────────────
# CONVERSATIONAL FAST-PATH
# ─────────────────────────────────────────────
_COMPLEX_KEYWORDS = {
    "analyze", "research", "implement", "build", "create", "debug",
    "refactor", "optimize", "design", "plan", "solve", "investigate",
    "compare", "explain", "summarize", "translate", "calculate",
    "write code", "script", "generate", "execute", "run",
    "find out", "search", "deep research",
}

# Keywords that indicate the user wants something done (tool use needed)
_TOOL_KEYWORDS = {
    "file", "folder", "directory", "desktop", "move", "copy", "delete",
    "rename", "open", "list", "show", "download", "install", "screenshot",
    "what files", "what folders", "system info", "process", "kill",
    "search web", "browse", "fetch", "read file", "write file",
    "command", "powershell", "terminal", "path",
}

def _is_conversational(text: str) -> bool:
    """Return True if the input is a simple conversational message bypassing DAG."""
    t = text.strip().lower()
    if len(t) <= 120:
        if not any(kw in t for kw in _COMPLEX_KEYWORDS):
            if not any(kw in t for kw in _TOOL_KEYWORDS):
                return True
    return False

class SupervisorOrchestrator:
    def __init__(
        self,
        brain: LLMAgent,
        router: RouterAgent,
        tool_system: UnifiedToolSystem,
        verifier: ExternalVerifier,
        memory: UnifiedMemory,
        tracer: ExecutionTracer
    ):
        self.brain = brain
        self.router = router
        self.tool_system = tool_system
        self.verifier = verifier
        self.memory = memory
        self.tracer = tracer
        
        # Instantiate worker reasoning engine for delegated execution
        # Pass memory + reflexion for context injection (GAP 3/5 fix)
        reflexion_mem = None
        try:
            from jarvis_one.core.reflexion_memory import ReflexionMemory
            reflexion_mem = ReflexionMemory()
        except Exception:
            pass
        self.reasoning_engine = AdvancedReasoningEngine(
            self.brain, self.router, self.tool_system, self.verifier,
            memory=self.memory, reflexion_memory=reflexion_mem
        )
        # Instantiate the new DAG-based Agentic Loop
        self.agentic_loop = AgenticLoop(self.brain, self.reasoning_engine)
        
    def process_request(self, user_input: str, context: Dict[str, Any] = None) -> Dict[str, Any]:
        """Main entry point: process a user request using Hierarchical Delegation."""
        context_str = json.dumps(context) if context else ""

        # ── FAST PATH ────────────────────────────────────────────────────────
        if _is_conversational(user_input):
            logger.info("[Supervisor] Fast-path: conversational message, skipping full DAG.")
            try:
                self.brain.load("friend")
                history = [
                    {"role": "system", "content": "You are Jarvis, a helpful and witty AI assistant."},
                    {"role": "user", "content": user_input}
                ]
                if self.memory:
                    try:
                        mem_ctx = self.memory.get_context_window(user_input)
                        if mem_ctx.strip():
                            history.insert(1, {"role": "system", "content": f"Relevant Memory:\n{mem_ctx}"})
                    except Exception:
                        pass
                reply = self.brain.chat_silent(history, use_smart_routing=False)
                # NOTE: Do NOT swap back to old_role here.
                # The swap-back was costing 8-15s on low-end hardware for zero benefit.
                # The next request will load whatever model it needs.
                return {"success": True, "output": reply}
            except Exception as e:
                logger.warning(f"Fast-path failed, falling back to full pipeline: {e}")
        # ── END FAST PATH ────────────────────────────────────────────────────

        trace_id = self.tracer.start_trace(user_input)
        
        try:
            # 1. OBSERVE: Gather context from memory
            with self.tracer.trace_step(trace_id, StepType.OBSERVE, "Gather Context"):
                env_context = self._gather_context(user_input)
                full_context = f"Environmental Context:\n{env_context}\nImplicit Context:{context_str}"
                
            # 2. ORIENT: Assess complexity
            with self.tracer.trace_step(trace_id, StepType.ORIENT, "Determine Complexity") as res:
                complexity, is_hierarchical = self._orient(user_input)
                self.tracer._active_traces[trace_id].complexity = complexity
                res["output"] = f"Hierarchical: {is_hierarchical}"
                
            # 3. ACT: Execute based on plan (Delegation)
            with self.tracer.trace_step(trace_id, StepType.ACT, "Execute Strategy") as res: 
                if not is_hierarchical:
                    # Direct ReAct via Reasoning Engine (for medium complexity)
                    exec_result = self.reasoning_engine.execute(user_input, full_context, strategy="auto")
                    final_answer = exec_result.get("final_answer", "")
                    success = exec_result.get("success", False)
                else:
                    # Execute via DAG StateGraph (for high complexity)
                    logger.info("[Supervisor] Dispatching to DAG Agentic Loop...")
                    dag_result = self.agentic_loop.execute_goal(user_input, context={"system_context": full_context})
                    final_answer = dag_result.get("final_output", "")
                    success = dag_result.get("success", False)
                    
                res["output"] = final_answer
                res["success"] = success

            # 4. VERIFY: Final sanity check by verifier
            with self.tracer.trace_step(trace_id, StepType.VERIFY, "Verify Output") as res:
                verification = self.verifier.verify(user_input, final_answer, full_context)
                res["success"] = True # Trace step passes
                if not verification.success:
                    logger.warning(f"Supervisor verification warning: {verification.reason}")

            self.tracer.complete_trace(trace_id, output=final_answer, success=success, category="Supervisor", complexity=complexity)
            return {"success": success, "output": final_answer, "verification": verification.to_dict()}
            
        except Exception as e:
            logger.error(f"Supervisor orchestration failed: {e}")
            self.tracer.complete_trace(trace_id, output=str(e), success=False, error=str(e))
            return {"success": False, "output": f"Fatal orchestration error: {e}"}

    def _gather_context(self, user_input: str) -> str:
        """Fetch memory items related to the query."""
        if not self.memory: return ""
        try:
            return self.memory.get_context_window(user_input)
        except Exception as e:
            logger.warning(f"Failed to gather context: {e}")
        return ""

    def _orient(self, user_input: str) -> tuple[int, bool]:
        """Classify task complexity using FAST HEURISTIC (no LLM call).
        
        Prevents VRAM swap-thrashing on low-end hardware.
        The old approach loaded the THINKER model just to get a score,
        causing BRAIN→THINKER→BRAIN swap loops on every request.
        """
        t = user_input.lower()
        score = 2
        
        # Multi-step indicators
        multi_step_words = ["and then", "after that", "step by step", "first", "finally",
                           "research and", "build and", "analyze and"]
        for phrase in multi_step_words:
            if phrase in t:
                score += 2
                
        # Complexity indicators
        complex_words = ["analyze", "research", "compare", "investigate", "implement",
                        "build", "create", "debug", "refactor", "optimize", "design",
                        "pipeline", "architecture", "system"]
        for word in complex_words:
            if word in t:
                score += 1
                
        # Length-based bonus
        if len(t) > 200:
            score += 1
        if len(t) > 500:
            score += 1
            
        score = min(max(score, 1), 10)
        # Score > 4 triggers full HTN/DAG planning
        return score, score > 4
