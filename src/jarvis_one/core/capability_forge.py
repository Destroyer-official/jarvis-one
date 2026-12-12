"""
Capability Forge (Self-Coding Pipeline)
Allows JARVIS to invent new tools in response to user requests, test them
in the sandbox, and add them dynamically to its capability registry.
"""

from typing import Dict, Any, List
import json
import os
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.skills.sandbox_executor import SandboxExecutor
from jarvis_one.core.errors import get_logger

logger = get_logger()

class CapabilityForge:
    def __init__(self, llm_agent: LLMAgent, install_dir: str = "src/tools/dynamic"):
        self.llm = llm_agent
        self.sandbox = SandboxExecutor(timeout_seconds=20)
        self.install_dir = install_dir
        self.max_retries = 3
        os.makedirs(self.install_dir, exist_ok=True)

    def forge_tool(self, description: str, tool_name: str) -> Dict[str, Any]:
        """
        Synthesizes a new Python tool from a given description, tests it,
        and saves it if successful.
        """
        logger.info(f"Capability Forge started for tool: {tool_name}")
        
        system_prompt = (
            "You are an expert Python engineer generating a capability for an autonomous AI. "
            "Write a completely self-contained python script with a function named `execute()`. "
            "It must accept a dictionary `params` and return a standard dictionary: "
            "`{'success': bool, 'output': str}`.\n"
            "Include a simple mock test block at the end (e.g. `if __name__ == '__main__': print(execute({}))`) "
            "so the sandbox can verify it works.\n"
            "Return ONLY the raw python code in a Markdown ```python ... ``` block."
        )

        user_prompt = f"Write the capability '{tool_name}' that does the following: {description}"
        history = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ]

        attempt = 0
        last_error = ""

        while attempt < self.max_retries:
            attempt += 1
            logger.info(f"Forge attempt {attempt}/{self.max_retries}...")
            
            # Step 1: Generate Code (Using smartest model)
            response = self.llm.chat_silent(history, use_smart_routing=True).strip()
            code = self._extract_code(response)
            
            if not code:
                history.append({"role": "user", "content": "Failed to extract python block. Try again."})
                continue
                
            # Step 2: Sandbox Testing
            logger.info("Testing generated code in sandbox...")
            sandbox_result = self.sandbox.execute_safely(code)
            
            if sandbox_result["success"]:
                logger.info(f"Tool {tool_name} successfully tested!")
                
                # Step 3: Hot-Swap / Disk Persistence
                save_path = os.path.join(self.install_dir, f"{tool_name}.py")
                with open(save_path, "w", encoding="utf-8") as f:
                    f.write(code)
                    
                # In Phase 5 deployment, this is dynamically loaded into memory
                return {
                    "success": True,
                    "tool": tool_name,
                    "path": save_path,
                    "logs": sandbox_result["stdout"]
                }
            else:
                last_error = sandbox_result["error"] or sandbox_result["stderr"]
                logger.warning(f"Sandbox test failed: {last_error}")
                # Provide feedback loop to LLM to self-heal
                history.append({"role": "assistant", "content": response})
                history.append({"role": "user", "content": f"The code failed with error:\n{last_error}\nPlease fix the bug and rewrite the entire python block."})

        logger.error(f"Failed to forge tool {tool_name} after {self.max_retries} attempts.")
        return {
            "success": False,
            "tool": tool_name,
            "error": f"Max retries reached. Last error: {last_error}"
        }

    def _extract_code(self, response: str) -> str:
        """Parses the python code block from the LLM response."""
        if "```python" in response:
            return response.split("```python")[1].split("```")[0].strip()
        elif "```" in response:
            return response.split("```")[1].split("```")[0].strip()
        return ""

    def forge_and_register(self, description: str, tool_name: str, tool_system: Any) -> Dict[str, Any]:
        """Forge + sandbox test + register in one atomic operation."""
        result = self.forge_tool(description, tool_name)
        if result["success"]:
            registered = tool_system.register_dynamic_tool(
                name=f"forge_{tool_name}",
                module_path=result["path"],
                description=description
            )
            result["registered"] = registered
        return result
