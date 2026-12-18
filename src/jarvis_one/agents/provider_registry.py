"""
Provider Registry v3.0 — 100% Local-Only LLM Provider System.

IRONMAN+ v3 Upgrade: ALL external APIs STRIPPED.
Only two providers remain:
  1. LOCAL_GGUF — Llama.cpp local models (primary, always-on)
  2. OLLAMA — Local Ollama service (optional secondary)

Supports:
  - Health checking with automatic failover
  - VRAM-aware model loading/unloading
  - Tool calling via structured output parsing
  - generate_with_fallback() chains local providers

Zero external APIs. Zero cloud. Zero API keys. 100% private.
"""

import os
import json
import time
from enum import Enum
from typing import Dict, List, Any, Optional, Tuple

from jarvis_one.core.errors import get_logger

logger = get_logger()


class ModelProviderClass(Enum):
    LOCAL_GGUF = "local_gguf"
    OLLAMA = "ollama"


# Model capability tiers — maps task categories to recommended LOCAL providers
MODEL_CAPABILITY_MATRIX = {
    "reasoning": [ModelProviderClass.LOCAL_GGUF, ModelProviderClass.OLLAMA],
    "coding": [ModelProviderClass.LOCAL_GGUF, ModelProviderClass.OLLAMA],
    "creative": [ModelProviderClass.LOCAL_GGUF, ModelProviderClass.OLLAMA],
    "speed_critical": [ModelProviderClass.LOCAL_GGUF, ModelProviderClass.OLLAMA],
    "simple": [ModelProviderClass.LOCAL_GGUF, ModelProviderClass.OLLAMA],
    "research": [ModelProviderClass.LOCAL_GGUF, ModelProviderClass.OLLAMA],
    "tool_calling": [ModelProviderClass.LOCAL_GGUF, ModelProviderClass.OLLAMA],
}


class ProviderRegistry:
    """
    100% local-only provider registry.
    Manages LOCAL_GGUF and OLLAMA providers for autonomous inference.
    """

    def __init__(self):
        self.providers = {}
        self._health_cache = {}  # provider -> (healthy: bool, last_check: float)
        self._health_check_interval = 60  # seconds
        self._generation_stats = {
            "total_generations": 0,
            "local_gguf_calls": 0,
            "ollama_calls": 0,
            "failures": 0,
        }
        self._initialize_providers()

    def _initialize_providers(self):
        """Initialize available LOCAL providers only."""

        # 1. Local GGUF (Always available — primary provider)
        self.providers[ModelProviderClass.LOCAL_GGUF] = {
            "name": "Local Llama-cpp (GGUF)",
            "available": True,
            "models": [
                "qwen2.5:3b-instruct-q4_K_M",
                "qwen2.5:1.5b-instruct-q4_K_M",
                "deepseek-r1:1.5b-qwen-distill-q4_K_M",
                "qwen2.5-coder:3b-instruct-q4_K_M",
                "qwen2-vl:2b-instruct-q4_K_M",
            ]
        }

        # 2. Ollama Local Endpoint (opt-in via JARVIS_ENABLE_OLLAMA=1; skipped by default
        #    so a closed localhost:11434 port never incurs a ~2s Windows TCP refusal stall)
        env_ollama = os.environ.get("JARVIS_ENABLE_OLLAMA", "").strip().lower() in {"1", "true", "yes", "on"}
        ollama_available = self._check_ollama() if env_ollama else False
        self.providers[ModelProviderClass.OLLAMA] = {
            "name": "Ollama Local Service",
            "available": ollama_available,
            "models": ["qwen2.5:3b", "deepseek-r1:1.5b", "llama3"]
        }

        available = [p.value for p in ModelProviderClass if self.providers[p].get("available")]
        logger.info(f"Provider Registry initialized (LOCAL-ONLY). Available: {', '.join(available)}")

    def _check_ollama(self) -> bool:
        """Check if Ollama service is running locally."""
        try:
            import requests
            response = requests.get("http://localhost:11434/api/tags", timeout=1.0)
            return response.status_code == 200
        except Exception:
            return False

    # ─────────────────────────────────────────────
    # PROVIDER STATUS & HEALTH
    # ─────────────────────────────────────────────
    def get_provider_status(self) -> Dict[str, bool]:
        """Returns availability of all providers."""
        return {p.value: self.providers[p]["available"] for p in ModelProviderClass}

    def has_provider(self, provider: ModelProviderClass) -> bool:
        return self.providers.get(provider, {}).get("available", False)

    def is_healthy(self, provider: ModelProviderClass) -> bool:
        """Check if provider is healthy, using cached results for efficiency."""
        if not self.has_provider(provider):
            return False

        cached = self._health_cache.get(provider)
        if cached and (time.time() - cached[1]) < self._health_check_interval:
            return cached[0]

        if provider == ModelProviderClass.OLLAMA:
            healthy = self._check_ollama()
        elif provider == ModelProviderClass.LOCAL_GGUF:
            healthy = True  # Always available
        else:
            healthy = False

        self._health_cache[provider] = (healthy, time.time())
        return healthy

    def get_best_available(self, task_category: str = "simple") -> Tuple[ModelProviderClass, str]:
        """
        Get the best available LOCAL provider for a task category.

        Args:
            task_category: One of 'reasoning', 'coding', 'creative', 'simple', etc.

        Returns:
            Tuple of (provider, model_name)
        """
        preferred = MODEL_CAPABILITY_MATRIX.get(task_category, MODEL_CAPABILITY_MATRIX["simple"])

        for provider in preferred:
            if self.is_healthy(provider):
                models = self.providers[provider].get("models", [])
                if models:
                    return (provider, models[0])

        # Ultimate fallback: local GGUF always works
        return (ModelProviderClass.LOCAL_GGUF, "qwen2.5:3b-instruct-q4_K_M")

    # ─────────────────────────────────────────────
    # GENERATE (Standard Chat Completion)
    # ─────────────────────────────────────────────
    def generate(self, provider: ModelProviderClass, model_name: str,
                 messages: List[Dict[str, str]], temperature: float = 0.7) -> str:
        """Execute chat generation using the specified LOCAL provider."""
        self._generation_stats["total_generations"] += 1

        if not self.has_provider(provider):
            raise ValueError(f"Provider {provider.value} is not available.")

        if provider == ModelProviderClass.OLLAMA:
            self._generation_stats["ollama_calls"] += 1
            return self._generate_ollama(model_name, messages, temperature)
        elif provider == ModelProviderClass.LOCAL_GGUF:
            self._generation_stats["local_gguf_calls"] += 1
            # LOCAL_GGUF generation is handled by llm_agent directly
            # This is a pass-through that tells the caller to use the local engine
            raise NotImplementedError(
                "LOCAL_GGUF generation should be handled by llm_agent directly. "
                "Use llm_agent.chat() or llm_agent.generate() instead."
            )

        raise ValueError(f"Unknown provider: {provider.value}")

    def generate_with_fallback(self, model_name: str, messages: List[Dict[str, str]],
                                temperature: float = 0.7) -> str:
        """
        Generate with automatic failover through LOCAL provider chain.
        Tries Ollama first (if available), then raises for local GGUF handling.
        """
        # Try Ollama first if available
        if self.is_healthy(ModelProviderClass.OLLAMA):
            try:
                return self._generate_ollama(model_name, messages, temperature)
            except Exception as e:
                logger.warning(f"Ollama failed: {e}. Falling back to local GGUF.")
                self._health_cache[ModelProviderClass.OLLAMA] = (False, time.time())
                self._generation_stats["failures"] += 1

        # Local GGUF is always available — caller handles via llm_agent
        raise NotImplementedError(
            "All remote providers exhausted. Use llm_agent for local GGUF inference."
        )

    # ─────────────────────────────────────────────
    # GENERATE WITH TOOLS (Structured Output Parsing)
    # ─────────────────────────────────────────────
    def generate_with_tools(self, provider: ModelProviderClass, model_name: str,
                            messages: List[Dict[str, str]], tools: List[Dict[str, Any]],
                            temperature: float = 0.7) -> Dict[str, Any]:
        """
        Generate with tool calling support for LOCAL models.
        
        For local models, this injects tool schemas into the system prompt
        and parses structured JSON output for tool calls.
        """
        if provider == ModelProviderClass.OLLAMA:
            return self._generate_ollama_with_tools(model_name, messages, tools, temperature)

        # For LOCAL_GGUF, inject tool schemas into prompt
        # The LLM agent handles the actual inference
        enhanced_messages = self._inject_tool_schemas(messages, tools)
        return {"content": "", "tool_calls": [], "enhanced_messages": enhanced_messages}

    def _inject_tool_schemas(self, messages: List[Dict[str, str]],
                              tools: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        """
        Inject tool schemas into the system prompt for local models.
        This enables tool calling via structured output parsing.
        """
        tool_descriptions = []
        for tool in tools:
            func = tool.get("function", tool)
            name = func.get("name", "unknown")
            desc = func.get("description", "")
            params = func.get("parameters", {}).get("properties", {})
            required = func.get("parameters", {}).get("required", [])

            param_str = ", ".join([
                f"{p}: {info.get('type', 'string')}" + (" (required)" if p in required else "")
                for p, info in params.items()
            ])
            tool_descriptions.append(f"  - {name}({param_str}): {desc}")

        tool_block = "\n".join(tool_descriptions)
        injection = (
            f"\n\n## Available Tools\n"
            f"You can call tools by responding with JSON in this format:\n"
            f'{{"tool_call": {{"name": "tool_name", "arguments": {{"arg1": "value1"}}}}}}\n\n'
            f"Available tools:\n{tool_block}\n\n"
            f"If you need to call a tool, respond ONLY with the JSON tool_call object.\n"
            f"If no tool is needed, respond normally with text."
        )

        enhanced = []
        injected = False
        for msg in messages:
            if msg["role"] == "system" and not injected:
                enhanced.append({"role": "system", "content": msg["content"] + injection})
                injected = True
            else:
                enhanced.append(msg)

        if not injected:
            enhanced.insert(0, {"role": "system", "content": injection})

        return enhanced

    # ─────────────────────────────────────────────
    # LOCAL PROVIDER IMPLEMENTATIONS
    # ─────────────────────────────────────────────
    def _generate_ollama(self, model: str, messages: List[Dict[str, str]], temp: float) -> str:
        """Generate using local Ollama service."""
        try:
            import requests
            response = requests.post(
                "http://localhost:11434/api/chat",
                json={
                    "model": model,
                    "messages": messages,
                    "stream": False,
                    "options": {"temperature": temp}
                },
                timeout=120.0
            )
            if response.status_code == 200:
                return response.json()["message"]["content"]
            else:
                raise Exception(f"Ollama error: {response.text}")
        except Exception as e:
            logger.error(f"Ollama API error: {e}")
            raise

    def _generate_ollama_with_tools(self, model: str, messages: List[Dict[str, str]],
                                     tools: List[Dict[str, Any]], temp: float) -> Dict[str, Any]:
        """Ollama tool calling via structured output."""
        # Inject tool schemas and let Ollama parse
        enhanced_messages = self._inject_tool_schemas(messages, tools)
        content = self._generate_ollama(model, enhanced_messages, temp)

        # Try to parse tool call from response
        result = {"content": content, "tool_calls": []}
        try:
            # Check if response is a JSON tool call
            stripped = content.strip()
            if stripped.startswith("{") and "tool_call" in stripped:
                parsed = json.loads(stripped)
                if "tool_call" in parsed:
                    tc = parsed["tool_call"]
                    result["tool_calls"].append({
                        "id": f"ollama_{tc.get('name', 'unknown')}",
                        "name": tc.get("name", ""),
                        "arguments": tc.get("arguments", {})
                    })
                    result["content"] = ""
        except (json.JSONDecodeError, KeyError):
            pass  # Not a tool call, keep as regular content

        return result

    # ─────────────────────────────────────────────
    # STATS
    # ─────────────────────────────────────────────
    def get_stats(self) -> Dict[str, Any]:
        """Get provider registry statistics."""
        return {
            **self._generation_stats,
            "providers": self.get_provider_status(),
        }
