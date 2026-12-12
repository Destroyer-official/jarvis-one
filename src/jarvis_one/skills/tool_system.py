"""
Unified Tool System v2.0 — Real MCP Integration.

IRONMAN+ Phase 2: Replaces mocked MCP interface with real async MCP client
connections using the official mcp SDK. Supports:
  1. Native Python tools (ToolExecutor) — direct execution
  2. MCP Stdio tools — connect to CLI-based MCP servers (GitHub, filesystem, etc.)
  3. Dynamic tool discovery — ingest tool schemas from live MCP servers on boot
  4. Connection lifecycle management — keepalive, reconnection, timeout

MCP Server Configuration: config/mcp_servers.json
"""

import os
import json
import asyncio
import threading
import time
from typing import Dict, Any, List, Optional, Callable
from dataclasses import dataclass, field

from jarvis_one.agents.router_agent import FunctionCall
from jarvis_one.skills.tool_executor import ToolExecutor
from jarvis_one.core.errors import get_logger, log_info, log_warning

logger = get_logger()

# Try to import MCP SDK
try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    MCP_AVAILABLE = True
except ImportError:
    MCP_AVAILABLE = False
    logger.info("MCP SDK not installed. MCP tools will be unavailable.")


@dataclass
class MCPServerConfig:
    """Configuration for an MCP server."""
    name: str
    command: str
    args: List[str]
    env: Dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    auto_connect: bool = True
    timeout: int = 30


@dataclass
class MCPToolSchema:
    """Schema for a tool discovered from an MCP server."""
    server_name: str
    tool_name: str
    description: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    unified_name: str = ""  # mcp_{server}_{tool}

    def __post_init__(self):
        if not self.unified_name:
            self.unified_name = f"mcp_{self.server_name}_{self.tool_name}"


@dataclass
class MCPConnectionState:
    """Tracks the state of an MCP server connection."""
    server_name: str
    connected: bool = False
    last_connected: float = 0.0
    tools_discovered: int = 0
    total_calls: int = 0
    failed_calls: int = 0
    last_error: str = ""


class UnifiedToolSystem:
    """
    Unified tool execution system bridging native Python tools and MCP servers.
    
    Architecture:
      1. Native tools → ToolExecutor (direct Python execution)
      2. MCP tools → Real async MCP client sessions
      3. Dynamic forge tools → Loaded from capability_forge output
    
    Tool name convention:
      - Native: function_name (e.g., "move_file", "search_and_summarize")
      - MCP: mcp_{server}_{tool} (e.g., "mcp_github_create_issue")
      - Forge: forge_{tool_name} (e.g., "forge_csv_analyzer")
    """

    def __init__(self, fallback_executor: ToolExecutor):
        self.native_executor = fallback_executor

        # MCP infrastructure
        self.mcp_servers: Dict[str, MCPServerConfig] = {}
        self.mcp_tool_schemas: Dict[str, MCPToolSchema] = {}  # unified_name → schema
        self.mcp_connection_states: Dict[str, MCPConnectionState] = {}

        # Dynamic forged tools
        self.forge_tools: Dict[str, Callable] = {}
        self.forge_modules: Dict[str, Any] = {} # keep references to dynamically loaded modules

        # Event loop for async MCP operations
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread: Optional[threading.Thread] = None

        # Load MCP server configurations
        self._load_mcp_config()

        logger.info(
            f"Unified Tool System v2.0 Initialized "
            f"(MCP SDK: {'Available' if MCP_AVAILABLE else 'Missing'}, "
            f"MCP Servers: {len(self.mcp_servers)})"
        )

    # ─────────────────────────────────────────────
    # MCP CONFIGURATION
    # ─────────────────────────────────────────────
    def _load_mcp_config(self):
        """Load MCP server configurations from config file."""
        config_paths = [
            os.path.join(os.path.dirname(__file__), '..', '..', 'config', 'mcp_servers.json'),
            os.path.join(os.getcwd(), 'config', 'mcp_servers.json'),
        ]

        for config_path in config_paths:
            if os.path.exists(config_path):
                try:
                    with open(config_path, 'r') as f:
                        config = json.load(f)

                    for server_config in config.get("servers", []):
                        name = server_config.get("name", "")
                        if not name:
                            continue

                        self.mcp_servers[name] = MCPServerConfig(
                            name=name,
                            command=server_config.get("command", ""),
                            args=server_config.get("args", []),
                            env=server_config.get("env", {}),
                            enabled=server_config.get("enabled", True),
                            auto_connect=server_config.get("auto_connect", True),
                            timeout=server_config.get("timeout", 30)
                        )
                        self.mcp_connection_states[name] = MCPConnectionState(server_name=name)

                    logger.info(f"Loaded MCP config from {config_path}: {len(self.mcp_servers)} servers")
                    return
                except Exception as e:
                    logger.warning(f"Failed to load MCP config from {config_path}: {e}")

        # No config file found — create default template
        self._create_default_mcp_config()

    def _create_default_mcp_config(self):
        """Create a default MCP server configuration file."""
        config_dir = os.path.join(os.getcwd(), 'config')
        os.makedirs(config_dir, exist_ok=True)
        config_path = os.path.join(config_dir, 'mcp_servers.json')

        if not os.path.exists(config_path):
            default_config = {
                "_comment": "MCP Server Configuration for JARVIS. Add your MCP servers here.",
                "servers": [
                    {
                        "name": "filesystem",
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-filesystem", os.path.expanduser("~")],
                        "env": {},
                        "enabled": False,
                        "auto_connect": True,
                        "timeout": 30
                    },
                    {
                        "name": "github",
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-github"],
                        "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "your_token_here"},
                        "enabled": False,
                        "auto_connect": False,
                        "timeout": 30
                    },
                    {
                        "name": "brave_search",
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-brave-search"],
                        "env": {"BRAVE_API_KEY": "your_key_here"},
                        "enabled": False,
                        "auto_connect": False,
                        "timeout": 15
                    }
                ]
            }

            try:
                with open(config_path, 'w') as f:
                    json.dump(default_config, f, indent=2)
                logger.info(f"Created default MCP config at {config_path}")
            except Exception as e:
                logger.warning(f"Could not create default MCP config: {e}")

    # ─────────────────────────────────────────────
    # MCP SERVER MANAGEMENT
    # ─────────────────────────────────────────────
    def register_mcp_server(self, name: str, command: str, args: List[str],
                            env: Optional[Dict[str, str]] = None):
        """Register a new MCP server at runtime."""
        self.mcp_servers[name] = MCPServerConfig(
            name=name,
            command=command,
            args=args,
            env=env or {}
        )
        self.mcp_connection_states[name] = MCPConnectionState(server_name=name)
        logger.info(f"Registered MCP server '{name}': {command} {args}")

    async def connect_mcp_server(self, name: str) -> bool:
        """
        Connect to an MCP server and discover its tools.
        
        This is the REAL implementation (not mocked).
        Uses the official mcp SDK's stdio_client for process-based servers.
        """
        if not MCP_AVAILABLE:
            logger.warning(f"Cannot connect to MCP server '{name}': mcp SDK not installed.")
            return False

        if name not in self.mcp_servers:
            logger.error(f"MCP server '{name}' not registered.")
            return False

        config = self.mcp_servers[name]
        if not config.enabled:
            logger.info(f"MCP server '{name}' is disabled in config.")
            return False

        state = self.mcp_connection_states.get(name, MCPConnectionState(server_name=name))

        try:
            # Build server parameters with environment variables
            env = dict(os.environ)
            env.update(config.env)

            params = StdioServerParameters(
                command=config.command,
                args=config.args,
                env=env
            )

            logger.info(f"Connecting to MCP server '{name}': {config.command} {config.args}")

            # Real MCP connection
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    # Initialize the session
                    await session.initialize()

                    # Discover tools
                    tools_response = await session.list_tools()
                    tools = tools_response.tools if hasattr(tools_response, 'tools') else []

                    # Register discovered tools
                    for tool in tools:
                        schema = MCPToolSchema(
                            server_name=name,
                            tool_name=tool.name,
                            description=getattr(tool, 'description', ''),
                            parameters=getattr(tool, 'inputSchema', {})
                        )
                        self.mcp_tool_schemas[schema.unified_name] = schema

                    state.connected = True
                    state.last_connected = time.time()
                    state.tools_discovered = len(tools)
                    state.last_error = ""

                    logger.info(
                        f"Connected to MCP server '{name}': "
                        f"Discovered {len(tools)} tools"
                    )

                    # Log discovered tools
                    for tool in tools:
                        logger.info(f"  → mcp_{name}_{tool.name}: {getattr(tool, 'description', '')[:80]}")

            return True

        except FileNotFoundError:
            state.last_error = f"Command not found: {config.command}"
            logger.warning(f"MCP server '{name}': {state.last_error}. Is {config.command} installed?")
            return False
        except Exception as e:
            state.last_error = str(e)
            logger.warning(f"Failed to connect to MCP server '{name}': {e}")
            return False

    async def connect_all_servers(self):
        """Connect to all enabled, auto-connect MCP servers."""
        for name, config in self.mcp_servers.items():
            if config.enabled and config.auto_connect:
                try:
                    await self.connect_mcp_server(name)
                except Exception as e:
                    logger.warning(f"Failed to auto-connect MCP server '{name}': {e}")

    def boot_mcp_connections(self):
        """Boot MCP connections in a background thread (non-blocking)."""
        if not MCP_AVAILABLE:
            return

        enabled_servers = [n for n, c in self.mcp_servers.items() if c.enabled and c.auto_connect]
        if not enabled_servers:
            return

        def _connect_worker():
            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop.run_until_complete(self.connect_all_servers())
                loop.close()
            except Exception as e:
                logger.warning(f"MCP boot connection error: {e}")

        thread = threading.Thread(target=_connect_worker, daemon=True, name="mcp-boot")
        thread.start()
        logger.info(f"MCP boot thread started for {len(enabled_servers)} servers")

    # ─────────────────────────────────────────────
    # TOOL EXECUTION
    # ─────────────────────────────────────────────
    def execute_function(self, function_call: FunctionCall) -> Dict[str, Any]:
        """
        Execute a function call. Routes to appropriate backend:
          - mcp_* → MCP server execution
          - forge_* → Dynamic forged tool execution
          - * → Native Python ToolExecutor
        """
        fname = function_call.function_name

        # Route MCP tools
        if fname.startswith("mcp_"):
            return self._execute_mcp_tool(function_call)

        # Route forged tools
        if fname.startswith("forge_"):
            return self._execute_forge_tool(function_call)

        # Route to native Python executor
        return self.native_executor.execute_function(function_call)

    def register_dynamic_tool(self, name: str, module_path: str, description: str):
        """Dynamically load and register a forged tool from path."""
        import importlib.util
        try:
            spec = importlib.util.spec_from_file_location(name, module_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            
            if hasattr(module, 'execute'):
                self.forge_tools[name] = module.execute
                self.forge_modules[name] = module
                logger.info(f"Registered dynamically forged tool: {name}")
                return True
            else:
                logger.error(f"Forged tool {name} lacks 'execute' method.")
        except Exception as e:
            logger.error(f"Failed to register dynamic tool {name}: {e}")
        return False


    def _execute_mcp_tool(self, function_call: FunctionCall) -> Dict[str, Any]:
        """Execute a tool via MCP server."""
        if not MCP_AVAILABLE:
            return {
                "success": False,
                "function": function_call.function_name,
                "error": "MCP SDK not installed. Run: pip install mcp",
                "result": None
            }

        # Parse server and tool name
        parts = function_call.function_name.split("_", 2)
        if len(parts) < 3:
            return {
                "success": False,
                "function": function_call.function_name,
                "error": "Malformed MCP tool name. Expected: mcp_{server}_{tool}",
                "result": None
            }

        server_name = parts[1]
        tool_name = parts[2]

        # Check if server is registered
        if server_name not in self.mcp_servers:
            return {
                "success": False,
                "function": function_call.function_name,
                "error": f"MCP server '{server_name}' not registered.",
                "result": None
            }

        config = self.mcp_servers[server_name]
        state = self.mcp_connection_states.get(server_name, MCPConnectionState(server_name=server_name))

        # Execute via async MCP call
        try:
            result = self._run_mcp_call(config, tool_name, function_call.parameters)
            state.total_calls += 1
            return {
                "success": True,
                "function": function_call.function_name,
                "result": result,
                "error": None
            }
        except Exception as e:
            state.failed_calls += 1
            state.last_error = str(e)
            logger.error(f"MCP tool execution failed: {e}")
            return {
                "success": False,
                "function": function_call.function_name,
                "error": str(e),
                "result": None
            }

    def _run_mcp_call(self, config: MCPServerConfig, tool_name: str,
                       parameters: Dict[str, Any]) -> str:
        """Run an MCP tool call synchronously (wraps async)."""
        async def _async_call():
            env = dict(os.environ)
            env.update(config.env)

            params = StdioServerParameters(
                command=config.command,
                args=config.args,
                env=env
            )

            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(tool_name, arguments=parameters)
                    
                    # Extract text from result
                    if hasattr(result, 'content'):
                        texts = []
                        for block in result.content:
                            if hasattr(block, 'text'):
                                texts.append(block.text)
                        return "\n".join(texts) if texts else str(result)
                    return str(result)

        # Run in a new event loop
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(asyncio.wait_for(_async_call(), timeout=config.timeout))
        finally:
            loop.close()

    def _execute_forge_tool(self, function_call: FunctionCall) -> Dict[str, Any]:
        """Execute a dynamically forged tool."""
        tool_name = function_call.function_name.replace("forge_", "")

        if tool_name not in self.forge_tools:
            return {
                "success": False,
                "function": function_call.function_name,
                "error": f"Forged tool '{tool_name}' not found.",
                "result": None
            }

        try:
            result = self.forge_tools[tool_name](**function_call.parameters)
            return {
                "success": True,
                "function": function_call.function_name,
                "result": str(result),
                "error": None
            }
        except Exception as e:
            return {
                "success": False,
                "function": function_call.function_name,
                "error": str(e),
                "result": None
            }

    def register_forge_tool(self, name: str, func: Callable, description: str = ""):
        """Register a dynamically created tool from CapabilityForge."""
        self.forge_tools[name] = func
        logger.info(f"Registered forged tool: forge_{name}")

    # ─────────────────────────────────────────────
    # TOOL CATALOG
    # ─────────────────────────────────────────────
    def get_all_tool_schemas(self) -> List[Dict[str, Any]]:
        """Get combined schemas for all available tools (native + MCP + forge)."""
        schemas = []

        # Native tools
        try:
            native_tools = self.native_executor.get_tool_catalog()
            for tool in native_tools:
                schemas.append({
                    "type": "native",
                    "name": tool.get("name", ""),
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters", {})
                })
        except Exception:
            pass

        # MCP tools
        for unified_name, schema in self.mcp_tool_schemas.items():
            schemas.append({
                "type": "mcp",
                "name": unified_name,
                "description": schema.description,
                "parameters": schema.parameters,
                "server": schema.server_name
            })

        # Forge tools
        for name in self.forge_tools:
            schemas.append({
                "type": "forge",
                "name": f"forge_{name}",
                "description": f"Dynamically created tool: {name}",
                "parameters": {}
            })

        return schemas

    def get_mcp_status(self) -> Dict[str, Any]:
        """Get status of all MCP server connections."""
        return {
            name: {
                "connected": state.connected,
                "tools_discovered": state.tools_discovered,
                "total_calls": state.total_calls,
                "failed_calls": state.failed_calls,
                "last_error": state.last_error
            }
            for name, state in self.mcp_connection_states.items()
        }

    def format_result(self, execution_result: Dict) -> str:
        """Format execution result for display."""
        fname = execution_result.get("function", "")

        if fname.startswith("mcp_"):
            if not execution_result["success"]:
                return f"❌ MCP Tool error: {execution_result['error']}"
            return f"✅ MCP Result:\n{execution_result['result']}"

        if fname.startswith("forge_"):
            if not execution_result["success"]:
                return f"❌ Forge Tool error: {execution_result['error']}"
            return f"✅ Forge Result:\n{execution_result['result']}"

        return self.native_executor.format_result(execution_result)
