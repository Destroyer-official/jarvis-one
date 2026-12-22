try:
    from llama_cpp import Llama
except ImportError:
    Llama = None

import threading
from jarvis_one.core import config
from typing import List, Dict, Iterator, Optional, Any
from dataclasses import dataclass

# Global mutex — only ONE thread may run LLM inference at a time.
# This prevents the autonomous background loop and the main user thread
# from simultaneously accessing the shared Llama model object.
_LLM_LOCK = threading.Lock()

# Import error handling
from jarvis_one.core.errors import ModelLoadError, InferenceError, ModelSwapError, log_error, log_info, log_warning, handle_errors


@dataclass
class Function:
    """Represents a function that can be called by the LLM."""
    name: str
    description: str
    parameters: Dict[str, Any]


@dataclass
class FunctionCall:
    """Represents a detected function call from the LLM."""
    name: str
    arguments: Dict[str, Any]


@dataclass
class Response:
    """Represents a response from the LLM with optional function call."""
    content: str
    function_call: Optional[FunctionCall] = None


@dataclass
class ReasoningStep:
    """Represents a single step in a reasoning chain."""
    step_number: int
    thought: str


@dataclass
class ReasoningResponse:
    """Represents a response with step-by-step reasoning."""
    reasoning_steps: List[ReasoningStep]
    final_answer: str
    confidence: float


class LLMAgent:
    def __init__(self):
        self.current_role = None
        self.model = None  # Unified variable name
        # Per-instance flag: set True while the main user thread is processing
        # input so the autonomous loop can yield the lock quickly.
        self._user_active = threading.Event()

        try:
            from jarvis_one.agents.provider_registry import ProviderRegistry
            from jarvis_one.core.smart_model_router import SmartModelRouter
            self.provider_registry = ProviderRegistry()
            vram_mb = getattr(self.provider_registry, 'available_vram_mb', 2000)
            if not isinstance(vram_mb, int):
                vram_mb = 2000
            self.smart_router = SmartModelRouter(vram_mb)
        except ImportError as e:
            log_warning(f"Could not load provider registry: {e}. Falling back to local only.")
            self.provider_registry = None
            self.smart_router = None

    def load(self, role):
        """Swaps the active model in VRAM."""
        if self.current_role == role:
            return

        print(f"\n🔄 Swapping to {role.upper()} Agent...", end="", flush=True)

        # Unload previous model to free VRAM
        # NOTE: Use direct None assignment, NOT del + reassign.
        # del removes the attribute entirely, causing AttributeError
        # in concurrent threads that check self.model between del and reassign.
        previous_role = self.current_role
        if self.model:
            try:
                old_model = self.model
                self.model = None  # Atomic — other threads see None, not missing attr
                del old_model      # Free VRAM
            except Exception as e:
                log_error(e, context={"operation": "model_unload", "role": previous_role})

        import glob
        from pathlib import Path
        from jarvis_one.platform.paths import MODELS_DIR

        def _find_role_ggufs(role_name: str) -> list[str]:
            candidates: list[str] = []
            for base in (MODELS_DIR / "jarvis" / role_name, Path(f"models/jarvis/{role_name}"), Path(f"my_jarvis_models/{role_name}")):
                if base.is_dir():
                    candidates.extend(str(p) for p in sorted(base.glob("*.gguf")))
            if not candidates and role_name == "friend":
                research_dir = MODELS_DIR / "jarvis" / "research"
                if research_dir.is_dir():
                    candidates.extend(str(p) for p in sorted(research_dir.glob("*.gguf")))
            if not candidates:
                candidates.extend(glob.glob(f"my_jarvis_models/*/archive_old_models/{role_name}/*.gguf"))
                candidates.extend(glob.glob(f"my_jarvis_models/archive_old_models/{role_name}/*.gguf"))
            return candidates

        files = _find_role_ggufs(role)
        if not files:
            error = ModelLoadError(role, str(MODELS_DIR / "jarvis" / role), Exception(f"No GGUF found for {role}"))
            print(f"\n❌ {error.user_message}")
            return False

        # Prefer Q4_K_M when multiple quants exist in a role directory
        files = sorted(files, key=lambda p: (0 if "q4_k_m" in p.lower() else 1, p))
        conf = {"path": files[0], "gpu_layers": 0, "context": 8192 if role in ['coder', 'brain'] else 4096}
        
        try:
            self.model = Llama(
                model_path=conf["path"],
                n_gpu_layers=conf["gpu_layers"],
                n_ctx=conf["context"],
                verbose=False
            )
            self.current_role = role
            log_info(f"Successfully loaded {role} agent")
            print(" Online!")
            return True
        except Exception as e:
            error = ModelLoadError(role, conf["path"], e)
            log_error(error)
            print(f"\n❌ {error.user_message}")
            self.current_role = None
            
            # If we had a previous model and swap failed, try to reload it
            if previous_role and previous_role != role:
                print(f"🔄 Attempting to restore {previous_role} agent...")
                prev_files = _find_role_ggufs(previous_role)
                if prev_files:
                    try:
                        self.model = Llama(
                            model_path=prev_files[0],
                            n_gpu_layers=0,
                            n_ctx=8192 if previous_role in ['coder', 'brain'] else 4096,
                            verbose=False
                        )
                        self.current_role = previous_role
                        print(f"✅ Restored {previous_role} agent")
                    except Exception as restore_error:
                        log_error(restore_error, context={"operation": "model_restore", "role": previous_role})
                        print(f"❌ Could not restore previous agent")

    def chat(self, history: List[Dict[str, str]], memory_context: Optional[str] = None, use_smart_routing: bool = True) -> str:
        """Generates a response based on history with optional memory context injection.
        
        Args:
            history: List of message dictionaries with 'role' and 'content' keys
            memory_context: Optional context from memory to inject before processing
            use_smart_routing: Whether to use intelligent model routing
            
        Returns:
            Complete response text
        """
        # Inject memory context if provided
        if memory_context:
            history = self._inject_memory_context(history, memory_context)

        # Ensure we have a role set
        role = self.current_role or "friend"

        # Use smart routing to select optimal LOCAL model tier
        if use_smart_routing and self.smart_router:
            try:
                prompt = history[-1]["content"] if history else ""
                tier, model_name = self.smart_router.select_model(prompt, history)
                # tier is a ModelTier enum (friend/brain/thinker/coder)
                # Use its value as the role to load the right local GGUF
                optimal_role = tier.value if hasattr(tier, 'value') else str(tier)
                if optimal_role != self.current_role:
                    self.load(optimal_role)
                    role = optimal_role
            except Exception as e:
                log_warning(f"Smart routing failed, using current role '{role}': {e}")

        # Local model execution — acquire global mutex first
        if not self.model:
            error_msg = "No model loaded!"
            print(f"❌ {error_msg}")
            log_error(Exception(error_msg), context={"operation": "chat", "role": self.current_role})
            return ""

        with _LLM_LOCK:
            try:
                output = self.model.create_chat_completion(
                    messages=history,
                    stream=True,
                    temperature=0.7
                )

                print(f"[{role.upper()}]: ", end="", flush=True)
                full_text = ""
                for chunk in output:
                    if "content" in chunk["choices"][0]["delta"]:
                        text = chunk["choices"][0]["delta"]["content"]
                        print(text, end="", flush=True)
                        full_text += text
                print()
                return full_text
            except Exception as e:
                error = InferenceError(self.current_role, str(history[-1].get("content", ""))[:100], e)
                log_error(error)
                print(f"\n❌ {error.user_message}")
                return f"Error: {error.user_message}"

    def chat_with_provider(self, history: List[Dict[str, str]], template: Optional[str] = None) -> str:
        """Executes intelligent model routing based on task complexity with automatic failover."""
        template = template or self.current_role or "friend"
        prompt = history[-1]["content"] if history else ""

        if self.smart_router:
            tier, model_name = self.smart_router.select_model(prompt, history)
            selected_role = tier.value if hasattr(tier, "value") else str(tier)
        else:
            selected_role = template
            model_name = "qwen2.5:3b"

        # Prefer local GGUF for the selected role first; fall back to Ollama.
        if self.load(selected_role) or self.model is not None:
            return self.chat(history, use_smart_routing=False)

        if self.provider_registry:
            try:
                return self.provider_registry.generate_with_fallback(
                    model_name, history, temperature=0.7
                )
            except Exception as fallback_error:
                log_error(fallback_error, context={"provider": "failover_chain"})
        return ""

    def chat_silent(self, history: List[Dict[str, str]], memory_context: Optional[str] = None, use_smart_routing: bool = True) -> str:
        """Generates a response WITHOUT printing to stdout."""
        # Inject memory context if provided
        if memory_context:
            history = self._inject_memory_context(history, memory_context)

        # Smart Routing: select optimal LOCAL model tier
        if use_smart_routing and self.smart_router:
            try:
                prompt = history[-1]["content"] if history else ""
                tier, model_name = self.smart_router.select_model(prompt, history)
                optimal_role = tier.value if hasattr(tier, 'value') else str(tier)
                if optimal_role != self.current_role:
                    self.load(optimal_role)
            except Exception as e:
                log_warning(f"Smart routing failed for silent chat: {e}. Using current role.")
                    
        # Local execution — acquire global mutex first
        if not self.model:
            log_error(Exception("No model loaded!"), context={"operation": "chat_silent", "role": self.current_role})
            return ""

        with _LLM_LOCK:
            try:
                output = self.model.create_chat_completion(
                    messages=history,
                    stream=False,
                    temperature=0.7
                )
                
                content = output["choices"][0]["message"]["content"]
                return content.strip() if content else ""
            except Exception as e:
                error = InferenceError(self.current_role, str(history[-1].get("content", ""))[:100], e)
                log_error(error)
                return ""


    def chat_stream(self, history: List[Dict[str, str]], memory_context: Optional[str] = None) -> Iterator[str]:
        """Generates a streaming response based on history.
        
        Args:
            history: List of message dictionaries with 'role' and 'content' keys
            memory_context: Optional context from memory to inject before processing
            
        Yields:
            Individual text chunks as they are generated
        """
        if not self.model:
            error_msg = "No model loaded!"
            print(f"❌ {error_msg}")
            log_error(Exception(error_msg), context={"operation": "chat_stream", "role": self.current_role})
            yield ""
            return

        # Inject memory context if provided
        if memory_context:
            history = self._inject_memory_context(history, memory_context)

        try:
            output = self.model.create_chat_completion(
                messages=history,
                stream=True,
                temperature=0.7
            )

            for chunk in output:
                if "content" in chunk["choices"][0]["delta"]:
                    text = chunk["choices"][0]["delta"]["content"]
                    yield text
        except Exception as e:
            error = InferenceError(self.current_role, str(history[-1].get("content", ""))[:100], e)
            log_error(error)
            yield f"Error: {error.user_message}"

    def chat_with_functions(self, history: List[Dict[str, str]], functions: List[Function], 
                           memory_context: Optional[str] = None) -> Response:
        """Generates a response with function calling support.
        
        Args:
            history: List of message dictionaries with 'role' and 'content' keys
            functions: List of available functions the LLM can call
            memory_context: Optional context from memory to inject before processing
            
        Returns:
            Response object containing text and optional function call
        """
        if not self.model:
            print("❌ No model loaded!")
            return Response(content="", function_call=None)

        # Inject memory context if provided
        if memory_context:
            history = self._inject_memory_context(history, memory_context)

        # Add function definitions to the system message
        history_with_functions = self._add_function_context(history, functions)

        try:
            output = self.model.create_chat_completion(
                messages=history_with_functions,
                stream=False,
                temperature=0.7
            )

            content = output["choices"][0]["message"]["content"]
            
            # Parse for function calls in the response
            function_call = self._parse_function_call(content, functions)
            
            # Remove function call syntax from content if present
            if function_call:
                content = self._clean_function_call_from_content(content)

            return Response(content=content, function_call=function_call)
        except Exception as e:
            return Response(content=f"Error: {e}", function_call=None)

    def reasoning_chain(self, query: str, history: List[Dict[str, str]], 
                       memory_context: Optional[str] = None) -> ReasoningResponse:
        """Generates a step-by-step reasoning response for complex queries.
        
        Args:
            query: The user's query requiring reasoning
            history: Conversation history
            memory_context: Optional context from memory to inject before processing
            
        Returns:
            ReasoningResponse with reasoning steps, final answer, and confidence
        """
        if not self.model:
            print("❌ No model loaded!")
            return ReasoningResponse(
                reasoning_steps=[],
                final_answer="No model loaded",
                confidence=0.0
            )

        # Inject memory context if provided
        if memory_context:
            history = self._inject_memory_context(history, memory_context)

        # Create reasoning prompt
        reasoning_prompt = self._create_reasoning_prompt(query)
        reasoning_history = history + [{"role": "user", "content": reasoning_prompt}]

        try:
            output = self.model.create_chat_completion(
                messages=reasoning_history,
                stream=False,
                temperature=0.7,
                max_tokens=2048
            )

            content = output["choices"][0]["message"]["content"]
            
            # Parse reasoning steps from the response
            reasoning_steps, final_answer, confidence = self._parse_reasoning_response(content)

            return ReasoningResponse(
                reasoning_steps=reasoning_steps,
                final_answer=final_answer,
                confidence=confidence
            )
        except Exception as e:
            return ReasoningResponse(
                reasoning_steps=[],
                final_answer=f"Error: {e}",
                confidence=0.0
            )

    def _inject_memory_context(self, history: List[Dict[str, str]], memory_context: str) -> List[Dict[str, str]]:
        """Injects memory context into the conversation history.
        
        Args:
            history: Original conversation history
            memory_context: Context to inject
            
        Returns:
            Modified history with memory context
        """
        # Create a copy to avoid modifying the original
        modified_history = history.copy()
        
        # Find the system message or create one
        system_message_index = -1
        for i, msg in enumerate(modified_history):
            if msg["role"] == "system":
                system_message_index = i
                break
        
        context_injection = f"\n\n[Relevant Context from Memory]:\n{memory_context}"
        
        if system_message_index >= 0:
            # Append to existing system message
            modified_history[system_message_index]["content"] += context_injection
        else:
            # Insert new system message at the beginning
            modified_history.insert(0, {
                "role": "system",
                "content": f"You are a helpful AI assistant.{context_injection}"
            })
        
        return modified_history

    def _add_function_context(self, history: List[Dict[str, str]], functions: List[Function]) -> List[Dict[str, str]]:
        """Adds function definitions to the conversation context.
        
        Args:
            history: Original conversation history
            functions: Available functions
            
        Returns:
            Modified history with function context
        """
        # Create function descriptions
        function_descriptions = "\n\n[Available Functions]:\n"
        for func in functions:
            function_descriptions += f"- {func.name}: {func.description}\n"
            function_descriptions += f"  Parameters: {func.parameters}\n"
        
        function_descriptions += "\nTo call a function, respond with: FUNCTION_CALL: function_name(param1=value1, param2=value2)"
        
        # Create a copy and inject function context
        modified_history = history.copy()
        
        # Find or create system message
        system_message_index = -1
        for i, msg in enumerate(modified_history):
            if msg["role"] == "system":
                system_message_index = i
                break
        
        if system_message_index >= 0:
            modified_history[system_message_index]["content"] += function_descriptions
        else:
            modified_history.insert(0, {
                "role": "system",
                "content": f"You are a helpful AI assistant.{function_descriptions}"
            })
        
        return modified_history

    def _parse_function_call(self, content: str, functions: List[Function]) -> Optional[FunctionCall]:
        """Parses function call from LLM response.
        
        Args:
            content: LLM response text
            functions: Available functions
            
        Returns:
            FunctionCall object if detected, None otherwise
        """
        xml_call = self._parse_xml_function_call(content, functions)
        if xml_call is not None:
            return xml_call

        # Look for FUNCTION_CALL: pattern
        if "FUNCTION_CALL:" not in content:
            return None
        
        try:
            # Extract function call line
            lines = content.split("\n")
            for line in lines:
                if "FUNCTION_CALL:" in line:
                    call_str = line.split("FUNCTION_CALL:")[1].strip()
                    
                    # Parse function name and arguments
                    func_name = call_str.split("(")[0].strip()
                    args_str = call_str.split("(")[1].split(")")[0]
                    
                    # Parse arguments
                    arguments = {}
                    if args_str:
                        for arg in args_str.split(","):
                            key, value = arg.split("=")
                            arguments[key.strip()] = value.strip().strip("'\"")
                    
                    return FunctionCall(name=func_name, arguments=arguments)
        except Exception:
            return None
        
        return None

    @staticmethod
    def _parse_xml_function_call(
        content: str,
        functions: List[Function],
    ) -> Optional[FunctionCall]:
        """Parse one allow-listed `<function name="...">` call from local-model output."""
        import json
        import re
        import xml.etree.ElementTree as ET

        match = re.search(
            r"<function\b[^>]*>.*?</function\s*>",
            content,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if match is None:
            return None
        try:
            element = ET.fromstring(match.group(0))
        except ET.ParseError:
            return None
        name = str(element.attrib.get("name") or "").strip()
        if not name or name not in {function.name for function in functions}:
            return None

        arguments: dict[str, Any] = {}
        body = (element.text or "").strip()
        if body:
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                return None
            if not isinstance(parsed, dict):
                return None
            arguments.update(parsed)
        for child in element:
            key = str(child.attrib.get("name") or child.tag).strip()
            value = "".join(child.itertext()).strip()
            if key.lower() == "arguments":
                try:
                    parsed = json.loads(value)
                except json.JSONDecodeError:
                    return None
                if not isinstance(parsed, dict):
                    return None
                arguments.update(parsed)
            elif key:
                arguments[key] = value
        return FunctionCall(name=name, arguments=arguments)

    def _clean_function_call_from_content(self, content: str) -> str:
        """Removes function call syntax from content.
        
        Args:
            content: Original content with function call
            
        Returns:
            Cleaned content
        """
        import re

        without_xml = re.sub(
            r"<function\b[^>]*>.*?</function\s*>",
            "",
            content,
            flags=re.DOTALL | re.IGNORECASE,
        )
        lines = without_xml.split("\n")
        cleaned_lines = [line for line in lines if "FUNCTION_CALL:" not in line]
        return "\n".join(cleaned_lines).strip()

    def _create_reasoning_prompt(self, query: str) -> str:
        """Creates a prompt for step-by-step reasoning.
        
        Args:
            query: User's query
            
        Returns:
            Formatted reasoning prompt
        """
        return f"""Please think through this problem step-by-step:

{query}

Provide your reasoning in the following format:
Step 1: [Your first thought]
Step 2: [Your second thought]
...
Final Answer: [Your conclusion]
Confidence: [0.0-1.0]"""

    def _parse_reasoning_response(self, content: str) -> tuple[List[ReasoningStep], str, float]:
        """Parses reasoning steps from LLM response.
        
        Args:
            content: LLM response with reasoning
            
        Returns:
            Tuple of (reasoning_steps, final_answer, confidence)
        """
        reasoning_steps = []
        final_answer = ""
        confidence = 0.5  # Default confidence
        
        lines = content.split("\n")
        step_number = 1
        
        for line in lines:
            line = line.strip()
            
            # Parse reasoning steps
            if line.startswith("Step"):
                # Extract thought after the step number
                if ":" in line:
                    thought = line.split(":", 1)[1].strip()
                    reasoning_steps.append(ReasoningStep(step_number=step_number, thought=thought))
                    step_number += 1
            
            # Parse final answer
            elif line.startswith("Final Answer:"):
                final_answer = line.split(":", 1)[1].strip()
            
            # Parse confidence
            elif line.startswith("Confidence:"):
                try:
                    conf_str = line.split(":", 1)[1].strip()
                    confidence = float(conf_str)
                except (ValueError, IndexError):
                    confidence = 0.5
        
        # If no final answer was found, use the last reasoning step
        if not final_answer and reasoning_steps:
            final_answer = reasoning_steps[-1].thought
        
        return reasoning_steps, final_answer, confidence
    
    def generate(self, prompt: str, max_tokens: int = 1000, temperature: float = 0.7, **kwargs) -> str:
        """
        Generate text response (alias for chat with simple prompt).
        
        Args:
            prompt: Input prompt
            max_tokens: Maximum tokens to generate (currently unused)
            temperature: Sampling temperature (currently unused)
            **kwargs: Additional arguments passed to chat
        
        Returns:
            Generated text
        """
        try:
            # Use existing chat method
            history = [{"role": "user", "content": prompt}]
            response = self.chat(history, **kwargs)
            return response
        except Exception as e:
            log_error(e, context={"method": "generate"})
            return ""
    
    def generate_response(self, prompt: str, **kwargs) -> str:
        """Generate a response to a prompt (alias for generate)."""
        return self.generate(prompt, **kwargs)

    def chat_with_native_tools(self, history: List[Dict[str, str]], tools: List[Dict[str, Any]],
                               memory_context: Optional[str] = None) -> Dict[str, Any]:
        """
        Chat with NATIVE function calling support (OpenAI/Anthropic/Gemini/Groq).
        
        Instead of text-based FUNCTION_CALL: parsing, this uses each provider's
        native structured tool-calling API for reliable, validated tool invocations.
        
        Args:
            history: Conversation messages
            tools: Tool definitions in OpenAI-compatible format:
                [{
                    "type": "function",
                    "function": {
                        "name": "tool_name",
                        "description": "What the tool does",
                        "parameters": {"type": "object", "properties": {...}}
                    }
                }]
            memory_context: Optional context from memory
            
        Returns:
            Dict with 'content' (text response) and 'tool_calls' (list of tool invocations)
        """
        if memory_context:
            history = self._inject_memory_context(history, memory_context)

        if not self.provider_registry:
            # Fall back to text-based function calling
            functions = []
            for tool in tools:
                func = tool.get("function", tool)
                functions.append(Function(
                    name=func["name"],
                    description=func.get("description", ""),
                    parameters=func.get("parameters", {})
                ))
            response = self.chat_with_functions(history, functions, memory_context)
            result = {"content": response.content, "tool_calls": []}
            if response.function_call:
                result["tool_calls"].append({
                    "id": f"text_{response.function_call.name}",
                    "name": response.function_call.name,
                    "arguments": response.function_call.arguments
                })
            return result

        # Use smart router to pick the best provider
        prompt = history[-1]["content"] if history else ""
        from jarvis_one.agents.provider_registry import ModelProviderClass
        
        if self.smart_router:
            provider, model_name = self.smart_router.select_model(prompt, history)
        else:
            # Default to first available tool-calling provider
            result = self.provider_registry.get_best_available("tool_calling")
            provider, model_name = result if result else (ModelProviderClass.LOCAL_GGUF, "default")

        if provider == ModelProviderClass.LOCAL_GGUF:
            # Local GGUF doesn't support native tools, use text-based fallback
            functions = []
            for tool in tools:
                func = tool.get("function", tool)
                functions.append(Function(
                    name=func["name"],
                    description=func.get("description", ""),
                    parameters=func.get("parameters", {})
                ))
            response = self.chat_with_functions(history, functions, memory_context)
            result = {"content": response.content, "tool_calls": []}
            if response.function_call:
                result["tool_calls"].append({
                    "id": f"local_{response.function_call.name}",
                    "name": response.function_call.name,
                    "arguments": response.function_call.arguments
                })
            return result

        # Use native tool calling through provider registry
        try:
            return self.provider_registry.generate_with_tools(
                provider, model_name, history, tools, temperature=0.7
            )
        except Exception as e:
            log_warning(f"Native tool calling failed on {provider.name}: {e}. Trying text-based fallback.")
            # Text-based fallback
            functions = []
            for tool in tools:
                func = tool.get("function", tool)
                functions.append(Function(
                    name=func["name"],
                    description=func.get("description", ""),
                    parameters=func.get("parameters", {})
                ))
            response = self.chat_with_functions(history, functions)
            result = {"content": response.content, "tool_calls": []}
            if response.function_call:
                result["tool_calls"].append({
                    "id": f"fallback_{response.function_call.name}",
                    "name": response.function_call.name,
                    "arguments": response.function_call.arguments
                })
            return result

    def generate_json(self, prompt: str, schema_hint: str = "") -> Optional[Dict[str, Any]]:
        """
        Generate a structured JSON response from the LLM.
        
        Args:
            prompt: Input prompt requesting JSON output
            schema_hint: Optional JSON schema hint to include in prompt
            
        Returns:
            Parsed JSON dict, or None if parsing fails
        """
        import json as json_module
        import re as re_module

        enhanced_prompt = prompt
        if schema_hint:
            enhanced_prompt += f"\n\nRespond with valid JSON matching this schema: {schema_hint}"
        enhanced_prompt += "\n\nIMPORTANT: Respond ONLY with valid JSON. No markdown, no explanation."

        response = self.chat_silent(
            history=[{"role": "user", "content": enhanced_prompt}],
            use_smart_routing=True
        )

        if not response:
            return None

        response = response.strip()

        # Try direct parse
        try:
            return json_module.loads(response)
        except json_module.JSONDecodeError:
            pass

        # Try extracting from code block
        match = re_module.search(r'```(?:json)?\s*(\{.*?\})\s*```', response, re_module.DOTALL)
        if match:
            try:
                return json_module.loads(match.group(1))
            except json_module.JSONDecodeError:
                pass

        # Try finding JSON object
        match = re_module.search(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', response, re_module.DOTALL)
        if match:
            try:
                return json_module.loads(match.group(0))
            except json_module.JSONDecodeError:
                pass

        log_warning(f"Failed to parse JSON from LLM response: {response[:200]}")
        return None
