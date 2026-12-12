"""
Advanced Reasoning Engine (ReAct + ToT + Reflexion)

IRONMAN+ Phase 2: Upgrades the simple ReAct loop into a multi-strategy reasoning engine.
Capable of auto-selecting between ReAct (simple), Tree-of-Thought (complex),
and injecting a Critic/Verifier for robust error checking.

Phase 1 Upgrades:
  - GAP 3: Memory context injected into every ReAct system prompt
  - GAP 5: Reflexion insights persisted to ReflexionMemory DB
  - GAP 8: Full tool catalog injected so LLM can autonomously call tools
"""

from typing import Dict, Any, List, Optional
import json
import time
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.agents.router_agent import RouterAgent
from jarvis_one.skills.tool_system import UnifiedToolSystem
from jarvis_one.core.external_verifier import ExternalVerifier
from jarvis_one.core.errors import get_logger

logger = get_logger()

class AdvancedReasoningEngine:
    def __init__(
        self, 
        llm_agent: LLMAgent, 
        router_agent: RouterAgent, 
        tool_system: UnifiedToolSystem,
        verifier: Optional[ExternalVerifier] = None,
        memory=None,
        reflexion_memory=None
    ):
        self.llm = llm_agent
        self.router = router_agent
        self.tool_system = tool_system
        self.verifier = verifier
        self.memory = memory              # UnifiedMemory for context injection
        self.reflexion_memory = reflexion_memory  # ReflexionMemory for learning from failures
        self.max_iterations = 5   # Reduced from 10; prevents timeouts on low-end HW
        self._tool_catalog_cache = None
        self._tool_catalog_time = 0

    def execute(self, task: str, context: str = "", strategy: str = "auto") -> Dict[str, Any]:
        """Executes a task using the selected or auto-determined strategy."""
        
        if strategy == "auto":
            complexity = self._assess_complexity(task)
            if complexity <= 4:
                strategy = "react"
                logger.info(f"Auto-selected strategy: ReAct (Complexity: {complexity})")
            else:
                strategy = "tot"
                logger.info(f"Auto-selected strategy: Tree-of-Thought (Complexity: {complexity})")
                
        if strategy == "react":
            result = self._react_loop(task, context)
        else:
            result = self._tree_of_thought(task, context)
            
        # Post-execution Reflexion processing if failed
        if not result.get("success"):
            self._reflexion_store(task, result.get("logs", []), result.get("error", "Unknown error"))
            
        return result

    def _assess_complexity(self, task: str) -> int:
        """Heuristically assign a complexity score 1-10 based on task text."""
        # Simple heuristic, ideally replace with smaller LLM call if latency allows
        score = 2
        complex_keywords = ["analyze", "compare", "research", "build", "pipeline", "debug", "multi", "optimize"]
        for word in complex_keywords:
            if word in task.lower():
                score += 2
        
        if "and" in task or "then" in task:
            score += 1
            
        return min(max(int(score), 1), 10)

    def _build_tool_catalog(self, task: str = "") -> str:
        """Build a FILTERED tool catalog for the system prompt.
        
        Instead of injecting all 34 tools (which overwhelms small 1.5-3B models),
        we filter to only the most relevant tools based on task keywords.
        This dramatically improves tool selection accuracy.
        """
        # Keyword → tool name mapping for smart filtering
        TOOL_GROUPS = {
            "file": ["read_file", "write_file", "append_file", "list_directory",
                     "delete_file", "move_file", "copy_file", "file_info", "search_files"],
            "folder": ["list_directory", "search_files", "write_file", "delete_file",
                       "move_file", "copy_file"],
            "web": ["duckduckgo_search", "fetch_url", "download_file", "extract_links"],
            "search": ["duckduckgo_search", "fetch_url", "search_files", "search_memory"],
            "code": ["run_python", "analyze_python_file", "lint_python", "diff_files",
                     "run_pip", "write_file", "read_file"],
            "system": ["get_system_info", "execute_command", "execute_powershell",
                       "get_environment_variable"],
            "shell": ["execute_command", "execute_powershell", "get_system_info"],
            "memory": ["search_memory", "store_fact", "store_skill", "get_memory_stats"],
            "download": ["download_file", "fetch_url", "duckduckgo_search"],
            "script": ["run_python", "write_file", "read_file", "execute_command"],
            "create": ["write_file", "execute_command", "run_python"],
            "delete": ["delete_file", "execute_command"],
            "move": ["move_file", "copy_file"],
            "info": ["get_system_info", "file_info", "get_environment_variable"],
        }
        
        # Always include these essential tools
        ALWAYS_INCLUDE = {"read_file", "write_file", "list_directory",
                          "execute_command", "get_system_info", "duckduckgo_search", "run_python"}
        
        # Determine which tools to include based on task keywords
        relevant_tools = set(ALWAYS_INCLUDE)
        task_lower = task.lower()
        for keyword, tools in TOOL_GROUPS.items():
            if keyword in task_lower:
                relevant_tools.update(tools)
        
        catalog_lines = []
        try:
            schemas = self.tool_system.get_all_tool_schemas()
            for s in schemas:
                name = s.get('name', '')
                # Only include relevant tools
                if name not in relevant_tools:
                    continue
                desc = s.get('description', '').split('\n')[0][:80]
                params = s.get('parameters', {})
                param_names = list(params.get('properties', {}).keys()) if isinstance(params, dict) else []
                param_str = ', '.join(param_names[:4])
                catalog_lines.append(f"  - {name}({param_str}): {desc}")
        except Exception as e:
            logger.warning(f"Could not build tool catalog: {e}")

        result = '\n'.join(catalog_lines) if catalog_lines else '  (no tools available)'
        return result

    def _get_memory_context(self, task: str) -> str:
        """Retrieve relevant memory context for a task."""
        if not self.memory:
            return ""
        try:
            ctx = self.memory.get_context_window(task)
            return ctx.strip() if ctx else ""
        except Exception as e:
            logger.warning(f"Memory context retrieval failed: {e}")
            return ""

    def _get_reflexion_context(self, task: str) -> str:
        """Retrieve past failure insights relevant to this task."""
        if not self.reflexion_memory:
            return ""
        try:
            keywords = task.split()[:3]  # Use first few words as search
            keyword = ' '.join(keywords)
            failures = self.reflexion_memory.get_past_failures(keyword)
            if not failures:
                return ""
            lines = ["[PAST FAILURE LESSONS - Do NOT repeat these mistakes]:"]
            for f in failures[:3]:
                lines.append(f"  - Task: {f['task'][:60]}")
                lines.append(f"    Lesson: {f['lesson'][:100]}")
            return '\n'.join(lines)
        except Exception as e:
            logger.warning(f"Reflexion retrieval failed: {e}")
            return ""

    def _react_loop(self, task: str, context: str) -> Dict[str, Any]:
        """Standard interleaving of THOUGHT, ACTION, OBSERVATION.
        
        PERFORMANCE FIX: Model is pinned for the entire loop.
        No smart_routing inside the loop — prevents model swap on every iteration.
        The coder model is loaded ONCE before the loop starts.
        """
        logger.info(f"Starting ReAct loop for task: {task[:50]}...")

        # PIN MODEL: Load coder once for the entire ReAct loop
        # This prevents the catastrophic FRIEND→CODER→BRAIN swap cycle
        # that was eating 40-60s per request on Ryzen 3 hardware.
        self.llm.load("coder")

        # Build FILTERED tool catalog (only relevant tools, not all 34)
        tool_catalog = self._build_tool_catalog(task)

        # Build memory + reflexion context
        memory_ctx = self._get_memory_context(task)
        reflexion_ctx = self._get_reflexion_context(task)

        instructions = (
            "You are JARVIS, an autonomous ReAct agent with full system control.\n"
            "Solve the task by interleaving THOUGHT and ACTION.\n\n"
            "IMPORTANT: You MUST use ONLY the tools listed below. Do NOT invent tool names.\n\n"
            "AVAILABLE TOOLS:\n" + tool_catalog + "\n\n"
            "FORMAT your response EXACTLY like this:\n"
            "THOUGHT: (your reasoning about what to do next)\n"
            'ACTION: {"tool": "EXACT_TOOL_NAME_FROM_LIST_ABOVE", "parameters": {"param": "value"}}\n'
            "\nAfter receiving an OBSERVATION, continue with the next THOUGHT+ACTION.\n"
            "When the task is COMPLETE, output:\n"
            "FINAL ANSWER: (comprehensive final response to the user)\n"
        )

        # Add memory context
        if memory_ctx:
            instructions += f"\n[MEMORY CONTEXT]:\n{memory_ctx}\n"

        # Add reflexion context
        if reflexion_ctx:
            instructions += f"\n{reflexion_ctx}\n"

        history = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": f"Task: {task}\nAdditional Context: {context}"}
        ]

        iterations = 0
        final_answer = None
        logs = []

        while iterations < self.max_iterations:
            iterations += 1
            # CRITICAL: use_smart_routing=False — model is already pinned
            response = self.llm.chat_silent(history, use_smart_routing=False).strip()
            history.append({"role": "assistant", "content": response})
            
            thought, action_code, final_text = self._parse_react_response(response)
            logs.append({"iteration": iterations, "thought": thought, "action": action_code, "raw_response": response})
            
            if "FINAL ANSWER:" in response or final_text:
                final_answer = final_text if final_text else response.split("FINAL ANSWER:")[-1].strip()
                
                # Apply Critic Verification if available
                if self.verifier:
                    verification = self.verifier.verify(task, final_answer, context)
                    if not verification.success:
                        # Critic rejected the answer. We inject the critic feedback and continue.
                        logger.warning(f"Critic rejected answer. Reason: {verification.reason}")
                        feedback = f"OBSERVATION: CRITIC REJECTED your answer.\nReason: {verification.reason}\nPlease rethink your approach and TRY AGAIN."
                        history.append({"role": "user", "content": feedback})
                        final_answer = None # Reset
                        continue
                
                break # Success!

            if "ACTION:" in response and not final_text:
                action_str = response.split("ACTION:")[-1].strip()
                result_str = self._execute_action_string(action_str)
                history.append({"role": "user", "content": f"OBSERVATION: {result_str}"})
            else:
                history.append({"role": "user", "content": "OBSERVATION: You must provide an ACTION or a FINAL ANSWER following the format."})

        return {
            "success": final_answer is not None,
            "final_answer": final_answer if final_answer else "Exceeded maximum iterations.",
            "iterations": iterations,
            "logs": logs,
            "strategy": "react"
        }

    def _tree_of_thought(self, task: str, context: str, branches: int = 3) -> Dict[str, Any]:
        """Tree-of-Thought (ToT) loop exploring multiple parallel reasoning paths."""
        logger.info(f"Starting Tree_of_Thought loop for task: {task[:50]}...")
        
        # 1. Generate Multiple Plans (Thoughts)
        plan_prompt = (
            f"You are a strategic planner. Generate {branches} distinctly different step-by-step plans "
            f"to accomplish this task: '{task}'. Context: {context}\n"
            f"Output as JSON array of strings, where each string is a different plan."
        )
        
        # Load thinker
        old_role = self.llm.current_role
        self.llm.load("thinker")
        raw_plans = self.llm.chat_silent([{"role": "system", "content": "You are a master planner."}, {"role": "user", "content": plan_prompt}], use_smart_routing=True)
        
        plans = self._extract_json_array(raw_plans)
        if not plans or not isinstance(plans, list):
            # Fallback to single ReAct if planning fails badly
            logger.warning("ToT planning failed to yield JSON array. Falling back to ReAct.")
            self.llm.load(old_role)
            return self._react_loop(task, context)
            
        plans = plans[:branches]
        logger.info(f"Generated {len(plans)} ToT plan branches.")
        
        # 2. Evaluate and Score Plans
        eval_prompt = (
            "Evaluate the following plans for completing the task and score them from 1 to 10 based on "
            "efficiency, likelihood of success, and completeness.\n"
            f"Task: {task}\nPlans:\n"
        )
        for i, plan in enumerate(plans):
            eval_prompt += f"[{i+1}] {plan}\n"
        eval_prompt += "\nOutput a JSON array of integers, representing the scores for plans 1, 2, ..., N in order."
        
        raw_scores = self.llm.chat_silent([{"role": "user", "content": eval_prompt}], use_smart_routing=True)
        scores = self._extract_json_array(raw_scores)
        
        self.llm.load(old_role) # Restore role
        
        if not scores or len(scores) != len(plans):
            best_plan = plans[0] # Fallback
        else:
            try:
                best_idx = scores.index(max(scores))
                best_plan = plans[best_idx]
                logger.info(f"Selected ToT branch {best_idx+1} with score {scores[best_idx]}")
            except Exception:
                best_plan = plans[0]
                
        # 3. Execute the best plan as a ReAct loop with the explicit plan in context
        enhanced_context = f"{context}\n\nFOLLOW THIS PLAN EXACTLY:\n{best_plan}"
        res = self._react_loop(task, enhanced_context)
        res["strategy"] = "tot"
        res["tot_plan_used"] = best_plan
        return res

    def _reflexion_store(self, task: str, logs: List[Dict], error: str):
        """Analyze a failed trajectory and PERSIST the lesson to ReflexionMemory."""
        logger.info("[Reflexion] Analyzing failed trajectory...")
        prompt = (
            f"Task failed: {task}\n"
            f"Error/Outcome: {error}\n"
            f"Trajectory: {json.dumps(logs[-3:])}\n"
            "What went wrong, and what should the agent do differently next time? Keep it to one sentence."
        )
        try:
            insight = self.llm.chat_silent(
                [{"role": "user", "content": prompt}],
                use_smart_routing=False  # Use current model, don't swap
            )
            logger.info(f"Reflexion insight learned: {insight}")

            # PERSIST to ReflexionMemory DB (GAP 5 fix)
            if self.reflexion_memory and insight:
                strategy = logs[-1].get('action', 'unknown') if logs else 'unknown'
                self.reflexion_memory.log_failure(
                    task=task[:200],
                    failed_strategy=str(strategy)[:200],
                    error=error[:200],
                    corrective_action=insight[:300]
                )
                logger.info("[Reflexion] Insight persisted to ReflexionMemory DB")
        except Exception as e:
            logger.warning(f"Reflexion analysis failed: {e}")

    # -- Helper Methods -- 
    def _parse_react_response(self, response: str):
        thought = ""
        action_code = ""
        final_text = ""
        for line in response.split('\n'):
            if line.startswith("THOUGHT:"):
                thought = line.replace("THOUGHT:", "").strip()
            elif line.startswith("ACTION:"):
                action_code = line.replace("ACTION:", "").strip()
            elif line.startswith("FINAL ANSWER:"):
                final_text = line.replace("FINAL ANSWER:", "").strip()
        return thought, action_code, final_text

    def _execute_action_string(self, action_str: str) -> str:
        if "```json" in action_str:
            action_str = action_str.split("```json")[-1].split("```")[0].strip()
        try:
            if action_str and action_str.upper() != "NONE":
                action_spec = json.loads(action_str)
                from jarvis_one.agents.router_agent import FunctionCall
                func_call = FunctionCall(
                    function_name=action_spec.get("tool", action_spec.get("name", "unknown")),
                    parameters=action_spec.get("parameters", action_spec.get("arguments", {})),
                    confidence=1.0
                )
                logger.info(f"ReAct Action: {func_call.function_name}")
                result = self.tool_system.execute_function(func_call)
                # Attempt to format
                if hasattr(self.tool_system, "format_result"):
                    return str(self.tool_system.format_result(result))
                return str(result)
            return "No valid tool provided."
        except Exception as e:
            return f"Tool execution failed: {e}. Please ensure your ACTION is a valid JSON dictionary."

    def _extract_json_array(self, raw: str) -> List[Any]:
        import re
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r'\[.*\]', raw.strip(), re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except Exception:
                    return []
        return []

# Backwards compatibility wrapper for code that still imports ReActPlanner
class ReActPlanner(AdvancedReasoningEngine):
    pass
