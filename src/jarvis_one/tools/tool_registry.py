"""
Tool Registry Engine v2.0 — IRONMAN+ Production System
Enhanced with categories, execution metrics, hot-reload, and safety levels.

Upgrades:
  - Tool categories for organized schema injection
  - Execution metrics (call count, avg latency, error rate)
  - Safety classification (safe, caution, dangerous)
  - Hot-reload: register/unregister tools at runtime
  - Batch execution support
  - Tool discovery: list by category, search by name/description
"""
import os
import time
import json
import inspect
import importlib
from typing import Callable, Dict, Any, List, Optional, get_type_hints
from dataclasses import dataclass, field
from enum import Enum
from jarvis_one.core.errors import get_logger

logger = get_logger()


class ToolSafety(Enum):
    SAFE = "safe"              # No side effects (read-only)
    CAUTION = "caution"        # Has side effects but recoverable (write file)
    DANGEROUS = "dangerous"    # Destructive or irreversible (delete, execute)


@dataclass
class ToolMetrics:
    """Execution metrics for a single tool."""
    call_count: int = 0
    success_count: int = 0
    error_count: int = 0
    total_latency_ms: float = 0.0
    last_called: float = 0.0
    last_error: str = ""

    @property
    def avg_latency_ms(self) -> float:
        return self.total_latency_ms / max(1, self.call_count)

    @property
    def error_rate(self) -> float:
        return self.error_count / max(1, self.call_count)


class ToolRegistry:
    def __init__(self):
        self._tools: Dict[str, Callable] = {}
        self._schemas: Dict[str, Dict[str, Any]] = {}
        self._categories: Dict[str, List[str]] = {}  # category -> [tool_names]
        self._safety: Dict[str, ToolSafety] = {}
        self._metrics: Dict[str, ToolMetrics] = {}
        self._descriptions: Dict[str, str] = {}

    def register(self, func: Callable, category: str = "general",
                 safety: ToolSafety = ToolSafety.SAFE) -> Callable:
        """Register a tool with auto-generated schema, category, and safety level."""
        name = func.__name__
        self._tools[name] = func
        self._safety[name] = safety
        self._metrics[name] = ToolMetrics()

        # Auto-generate schema from docstring and type hints
        doc = inspect.getdoc(func) or "No description provided."
        self._descriptions[name] = doc
        hints = get_type_hints(func)

        properties = {}
        required = []

        sig = inspect.signature(func)
        for param_name, param in sig.parameters.items():
            if param_name in ("self", "cls"):
                continue

            param_type = hints.get(param_name, str)

            type_mapping = {
                str: "string",
                int: "integer",
                float: "number",
                bool: "boolean",
                list: "array",
                dict: "object",
                List[str]: "array",
            }

            json_type = type_mapping.get(param_type, "string")

            # Parse parameter description from docstring
            param_desc = self._extract_param_doc(doc, param_name) or f"Parameter: {param_name}"

            properties[param_name] = {
                "type": json_type,
                "description": param_desc,
            }

            if param.default == inspect.Parameter.empty:
                required.append(param_name)

        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": doc.split("\n")[0],  # First line only for schema
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required
                }
            }
        }

        self._schemas[name] = schema

        # Register in category
        if category not in self._categories:
            self._categories[category] = []
        if name not in self._categories[category]:
            self._categories[category].append(name)

        logger.debug(f"Registered tool: {name} [{category}] [{safety.value}]")
        return func

    def _extract_param_doc(self, docstring: str, param_name: str) -> Optional[str]:
        """Extract parameter description from docstring."""
        for line in docstring.split("\n"):
            stripped = line.strip()
            if stripped.startswith(f"{param_name}:") or stripped.startswith(f"{param_name} "):
                return stripped.split(":", 1)[-1].strip() if ":" in stripped else stripped
        return None

    def unregister(self, name: str) -> bool:
        """Unregister a tool at runtime (hot-reload support)."""
        if name in self._tools:
            del self._tools[name]
            del self._schemas[name]
            del self._safety[name]
            # Remove from categories
            for cat_tools in self._categories.values():
                if name in cat_tools:
                    cat_tools.remove(name)
            logger.info(f"Unregistered tool: {name}")
            return True
        return False

    # ─────────────────────────────────────────────
    # SCHEMA ACCESS
    # ─────────────────────────────────────────────

    def get_all_schemas(self) -> List[Dict[str, Any]]:
        """Return all tool schemas for LLM injection."""
        return list(self._schemas.values())

    def get_schemas_by_category(self, category: str) -> List[Dict[str, Any]]:
        """Return tool schemas for a specific category."""
        tool_names = self._categories.get(category, [])
        return [self._schemas[name] for name in tool_names if name in self._schemas]

    def get_schemas_for_task(self, categories: List[str] = None) -> List[Dict[str, Any]]:
        """
        Get relevant tool schemas for a task.
        If categories specified, only include tools from those categories.
        Otherwise returns all schemas.
        """
        if not categories:
            return self.get_all_schemas()

        schemas = []
        seen = set()
        for cat in categories:
            for schema in self.get_schemas_by_category(cat):
                name = schema["function"]["name"]
                if name not in seen:
                    schemas.append(schema)
                    seen.add(name)
        return schemas

    def get_tool(self, name: str) -> Optional[Callable]:
        """Get a tool function by name."""
        return self._tools.get(name)

    # ─────────────────────────────────────────────
    # EXECUTION
    # ─────────────────────────────────────────────

    def execute(self, name: str, kwargs: Dict[str, Any]) -> str:
        """Execute a tool by name with arguments. Tracks metrics."""
        func = self.get_tool(name)
        if not func:
            return f"Error: Tool '{name}' not found. Available: {', '.join(self._tools.keys())}"

        metrics = self._metrics.get(name, ToolMetrics())
        start = time.time()

        try:
            result = func(**kwargs)
            elapsed = (time.time() - start) * 1000

            metrics.call_count += 1
            metrics.success_count += 1
            metrics.total_latency_ms += elapsed
            metrics.last_called = time.time()

            if isinstance(result, (dict, list)):
                return json.dumps(result, indent=2, default=str)
            return str(result)
        except Exception as e:
            elapsed = (time.time() - start) * 1000
            metrics.call_count += 1
            metrics.error_count += 1
            metrics.total_latency_ms += elapsed
            metrics.last_called = time.time()
            metrics.last_error = str(e)

            logger.error(f"Error executing tool {name}: {e}")
            return f"Error executing tool {name}: {e}"

    def execute_batch(self, calls: List[Dict[str, Any]]) -> List[str]:
        """
        Execute multiple tool calls sequentially.
        Each call: {"name": "tool_name", "arguments": {...}}
        """
        results = []
        for call in calls:
            name = call.get("name", "")
            kwargs = call.get("arguments", {})
            result = self.execute(name, kwargs)
            results.append(result)
        return results

    # ─────────────────────────────────────────────
    # DISCOVERY
    # ─────────────────────────────────────────────

    def list_tools(self) -> List[Dict[str, Any]]:
        """List all registered tools with metadata."""
        tools = []
        for name, func in self._tools.items():
            metrics = self._metrics.get(name, ToolMetrics())
            tools.append({
                "name": name,
                "description": self._descriptions.get(name, "")[:100],
                "safety": self._safety.get(name, ToolSafety.SAFE).value,
                "category": self._get_tool_category(name),
                "call_count": metrics.call_count,
                "error_rate": round(metrics.error_rate, 3),
                "avg_latency_ms": round(metrics.avg_latency_ms, 1),
            })
        return tools

    def search_tools(self, query: str) -> List[Dict[str, Any]]:
        """Search tools by name or description."""
        query_lower = query.lower()
        matches = []
        for name, desc in self._descriptions.items():
            if query_lower in name.lower() or query_lower in desc.lower():
                matches.append({
                    "name": name,
                    "description": desc[:100],
                    "category": self._get_tool_category(name),
                })
        return matches

    def get_categories(self) -> Dict[str, int]:
        """Get all categories with tool counts."""
        return {cat: len(tools) for cat, tools in self._categories.items()}

    def _get_tool_category(self, name: str) -> str:
        """Get the category of a tool."""
        for cat, tools in self._categories.items():
            if name in tools:
                return cat
        return "general"

    # ─────────────────────────────────────────────
    # METRICS
    # ─────────────────────────────────────────────

    def get_metrics(self) -> Dict[str, Any]:
        """Get aggregated execution metrics."""
        total_calls = sum(m.call_count for m in self._metrics.values())
        total_errors = sum(m.error_count for m in self._metrics.values())

        top_tools = sorted(
            [(name, m.call_count) for name, m in self._metrics.items()],
            key=lambda x: x[1], reverse=True
        )[:5]

        return {
            "total_tools": len(self._tools),
            "total_categories": len(self._categories),
            "total_calls": total_calls,
            "total_errors": total_errors,
            "error_rate": round(total_errors / max(1, total_calls), 3),
            "top_tools": [{"name": n, "calls": c} for n, c in top_tools],
            "categories": self.get_categories(),
        }

    # ─────────────────────────────────────────────
    # HOT RELOAD
    # ─────────────────────────────────────────────

    def reload_tools_from_directory(self, directory: str):
        """
        Hot-reload tools from a directory of Python files.
        Each file should use the @jarvis_tool decorator.
        """
        if not os.path.isdir(directory):
            logger.warning(f"Tool directory not found: {directory}")
            return

        for filename in os.listdir(directory):
            if filename.endswith(".py") and not filename.startswith("_"):
                filepath = os.path.join(directory, filename)
                try:
                    module_name = f"dynamic_tools.{filename[:-3]}"
                    spec = importlib.util.spec_from_file_location(module_name, filepath)
                    if spec and spec.loader:
                        module = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(module)
                        logger.info(f"Hot-reloaded tools from: {filename}")
                except Exception as e:
                    logger.error(f"Failed to reload tools from {filename}: {e}")


# Global registry instance
registry = ToolRegistry()


def jarvis_tool(func: Callable = None, *, category: str = "general",
                safety: ToolSafety = ToolSafety.SAFE):
    """
    Convenience decorator for the global registry.
    
    Usage:
        @jarvis_tool
        def my_tool(arg: str) -> str: ...
        
        @jarvis_tool(category="file", safety=ToolSafety.CAUTION)
        def write_file(path: str, content: str) -> str: ...
    """
    if func is not None:
        # Called as @jarvis_tool (no args)
        return registry.register(func, category="general", safety=ToolSafety.SAFE)

    # Called as @jarvis_tool(category=..., safety=...)
    def decorator(f: Callable) -> Callable:
        return registry.register(f, category=category, safety=safety)
    return decorator
