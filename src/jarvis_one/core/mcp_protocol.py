"""
Model Context Protocol (MCP) Server Implementation

This module implements the MCP protocol for standardized tool discovery and invocation.
Supports JSON-RPC based communication with parameter validation.

Requirements: 23.1, 23.2, 23.3, 23.4
"""

import asyncio
import json
from typing import Dict, List, Any, Optional, Callable
from dataclasses import dataclass, asdict
from enum import Enum
import logging

logger = logging.getLogger(__name__)


class MCPMethod(str, Enum):
    """MCP protocol methods"""
    TOOLS_LIST = "tools/list"
    TOOLS_CALL = "tools/call"
    TOOLS_SCHEMA = "tools/schema"


@dataclass
class MCPRequest:
    """MCP JSON-RPC request"""
    jsonrpc: str = "2.0"
    method: str = ""
    params: Dict[str, Any] = None
    id: Optional[str] = None
    
    def __post_init__(self):
        if self.params is None:
            self.params = {}


@dataclass
class MCPResponse:
    """MCP JSON-RPC response"""
    jsonrpc: str = "2.0"
    result: Any = None
    error: Optional[Dict[str, Any]] = None
    id: Optional[str] = None


@dataclass
class MCPError:
    """MCP error object"""
    code: int
    message: str
    data: Optional[Any] = None


@dataclass
class ToolSchema:
    """Tool schema definition"""
    name: str
    description: str
    parameters: Dict[str, Any]
    returns: Dict[str, Any]
    category: Optional[str] = None
    tags: Optional[List[str]] = None
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ToolInfo:
    """Tool information for discovery"""
    name: str
    description: str
    category: str
    tags: List[str]
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class MCPProtocolServer:
    """
    MCP Protocol Server for tool discovery and invocation.
    
    Implements JSON-RPC 2.0 protocol with methods:
    - tools/list: Discover available tools
    - tools/call: Invoke a tool
    - tools/schema: Get tool schema
    
    Requirements: 23.1, 23.2, 23.3, 23.4
    """
    
    def __init__(self, skill_registry=None):
        """
        Initialize MCP Protocol Server.
        
        Args:
            skill_registry: Optional SkillRegistry for internal skills
        """
        self.skill_registry = skill_registry
        self.tools: Dict[str, Callable] = {}
        self.schemas: Dict[str, ToolSchema] = {}
        self.external_tools: Dict[str, Any] = {}
        
        logger.info("MCP Protocol Server initialized")
    
    def register_tool(self, name: str, func: Callable, schema: ToolSchema):
        """
        Register a tool with the MCP server.
        
        Args:
            name: Tool name
            func: Tool function
            schema: Tool schema
        """
        self.tools[name] = func
        self.schemas[name] = schema
        logger.info(f"Registered tool: {name}")
    
    def register_external_tool(self, name: str, endpoint: str, schema: ToolSchema):
        """
        Register an external MCP tool.
        
        Args:
            name: Tool name
            endpoint: External tool endpoint
            schema: Tool schema
        """
        self.external_tools[name] = {
            "endpoint": endpoint,
            "schema": schema
        }
        logger.info(f"Registered external tool: {name}")
    
    async def handle_request(self, request_data: str) -> str:
        """
        Handle incoming MCP JSON-RPC request.
        
        Args:
            request_data: JSON-RPC request string
            
        Returns:
            JSON-RPC response string
        """
        try:
            request_dict = json.loads(request_data)
            request = MCPRequest(**request_dict)
            
            # Validate JSON-RPC version
            if request.jsonrpc != "2.0":
                return self._error_response(
                    request.id,
                    -32600,
                    "Invalid Request: jsonrpc must be '2.0'"
                )
            
            # Route to appropriate handler
            if request.method == MCPMethod.TOOLS_LIST:
                result = await self._handle_tools_list(request.params)
            elif request.method == MCPMethod.TOOLS_CALL:
                result = await self._handle_tools_call(request.params)
            elif request.method == MCPMethod.TOOLS_SCHEMA:
                result = await self._handle_tools_schema(request.params)
            else:
                return self._error_response(
                    request.id,
                    -32601,
                    f"Method not found: {request.method}"
                )
            
            response = MCPResponse(result=result, id=request.id)
            return json.dumps(asdict(response))
            
        except json.JSONDecodeError as e:
            return self._error_response(
                None,
                -32700,
                f"Parse error: {str(e)}"
            )
        except Exception as e:
            logger.error(f"Error handling MCP request: {e}", exc_info=True)
            return self._error_response(
                None,
                -32603,
                f"Internal error: {str(e)}"
            )
    
    async def _handle_tools_list(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Handle tools/list method - discover available tools.
        
        Args:
            params: Request parameters (optional filters)
            
        Returns:
            List of tool information
        """
        tools_list = []
        
        # Add registered tools
        for name, schema in self.schemas.items():
            tools_list.append(ToolInfo(
                name=name,
                description=schema.description,
                category=schema.category or "general",
                tags=schema.tags or []
            ).to_dict())
        
        # Add external tools
        for name, tool_data in self.external_tools.items():
            schema = tool_data["schema"]
            tools_list.append(ToolInfo(
                name=name,
                description=schema.description,
                category=schema.category or "external",
                tags=schema.tags or []
            ).to_dict())
        
        # Add skills from registry if available
        if self.skill_registry:
            try:
                skills = await self.skill_registry.get_all_skills()
                for skill in skills:
                    tools_list.append(ToolInfo(
                        name=skill.get("name", ""),
                        description=skill.get("description", ""),
                        category=skill.get("category", "skill"),
                        tags=skill.get("tags", [])
                    ).to_dict())
            except Exception as e:
                logger.warning(f"Failed to load skills from registry: {e}")
        
        # Apply filters if provided
        if params:
            category_filter = params.get("category")
            tag_filter = params.get("tag")
            
            if category_filter:
                tools_list = [t for t in tools_list if t["category"] == category_filter]
            
            if tag_filter:
                tools_list = [t for t in tools_list if tag_filter in t["tags"]]
        
        logger.info(f"Listed {len(tools_list)} tools")
        return tools_list
    
    async def _handle_tools_call(self, params: Dict[str, Any]) -> Any:
        """
        Handle tools/call method - invoke a tool.
        
        Args:
            params: Request parameters with tool name and arguments
            
        Returns:
            Tool execution result
        """
        if not params:
            raise ValueError("Missing parameters for tools/call")
        
        tool_name = params.get("name")
        if not tool_name:
            raise ValueError("Missing 'name' parameter")
        
        tool_params = params.get("arguments", {})
        
        # Validate parameters against schema
        if tool_name in self.schemas:
            schema = self.schemas[tool_name]
            self._validate_parameters(tool_params, schema.parameters)
        
        # Execute internal tool
        if tool_name in self.tools:
            tool_func = self.tools[tool_name]
            logger.info(f"Invoking tool: {tool_name}")
            
            if asyncio.iscoroutinefunction(tool_func):
                result = await tool_func(**tool_params)
            else:
                result = tool_func(**tool_params)
            
            return result
        
        # Execute external tool
        if tool_name in self.external_tools:
            return await self._invoke_external_tool(tool_name, tool_params)
        
        # Execute skill from registry
        if self.skill_registry:
            try:
                result = await self.skill_registry.invoke_skill(tool_name, tool_params)
                return result
            except Exception as e:
                logger.error(f"Failed to invoke skill {tool_name}: {e}")
        
        raise ValueError(f"Tool not found: {tool_name}")
    
    async def _handle_tools_schema(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle tools/schema method - get tool schema.
        
        Args:
            params: Request parameters with tool name
            
        Returns:
            Tool schema
        """
        if not params:
            raise ValueError("Missing parameters for tools/schema")
        
        tool_name = params.get("name")
        if not tool_name:
            raise ValueError("Missing 'name' parameter")
        
        # Get schema from registered tools
        if tool_name in self.schemas:
            return self.schemas[tool_name].to_dict()
        
        # Get schema from external tools
        if tool_name in self.external_tools:
            return self.external_tools[tool_name]["schema"].to_dict()
        
        # Get schema from skill registry
        if self.skill_registry:
            try:
                schema = await self.skill_registry.get_skill_schema(tool_name)
                return schema
            except Exception as e:
                logger.error(f"Failed to get skill schema for {tool_name}: {e}")
        
        raise ValueError(f"Tool not found: {tool_name}")
    
    def _validate_parameters(self, params: Dict[str, Any], schema: Dict[str, Any]):
        """
        Validate parameters against schema.
        
        Args:
            params: Parameters to validate
            schema: Parameter schema
            
        Raises:
            ValueError: If validation fails
        """
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        
        # Check required parameters
        for param_name in required:
            if param_name not in params:
                raise ValueError(f"Missing required parameter: {param_name}")
        
        # Validate parameter types
        for param_name, param_value in params.items():
            if param_name not in properties:
                logger.warning(f"Unknown parameter: {param_name}")
                continue
            
            param_schema = properties[param_name]
            expected_type = param_schema.get("type")
            
            if expected_type:
                if not self._check_type(param_value, expected_type):
                    raise ValueError(
                        f"Invalid type for parameter '{param_name}': "
                        f"expected {expected_type}, got {type(param_value).__name__}"
                    )
    
    def _check_type(self, value: Any, expected_type: str) -> bool:
        """Check if value matches expected type."""
        type_map = {
            "string": str,
            "number": (int, float),
            "integer": int,
            "boolean": bool,
            "array": list,
            "object": dict,
            "null": type(None)
        }
        
        expected_python_type = type_map.get(expected_type)
        if expected_python_type is None:
            return True  # Unknown type, skip validation
        
        return isinstance(value, expected_python_type)
    
    async def _invoke_external_tool(self, tool_name: str, params: Dict[str, Any]) -> Any:
        """
        Invoke an external MCP tool.
        
        Args:
            tool_name: Tool name
            params: Tool parameters
            
        Returns:
            Tool result
        """
        tool_data = self.external_tools[tool_name]
        endpoint = tool_data["endpoint"]
        
        # Create MCP request for external tool
        request = MCPRequest(
            method=MCPMethod.TOOLS_CALL,
            params={"name": tool_name, "arguments": params},
            id=f"ext_{tool_name}"
        )
        
        # TODO: Implement actual HTTP/WebSocket communication with external endpoint
        # For now, raise NotImplementedError
        raise NotImplementedError(
            f"External tool invocation not yet implemented for {tool_name} at {endpoint}"
        )
    
    def _error_response(self, request_id: Optional[str], code: int, message: str) -> str:
        """
        Create error response.
        
        Args:
            request_id: Request ID
            code: Error code
            message: Error message
            
        Returns:
            JSON-RPC error response string
        """
        error = MCPError(code=code, message=message)
        response = MCPResponse(error=asdict(error), id=request_id)
        return json.dumps(asdict(response))


# Example usage
if __name__ == "__main__":
    async def example_tool(text: str, count: int = 1) -> str:
        """Example tool that repeats text."""
        return text * count
    
    async def main():
        # Create MCP server
        server = MCPProtocolServer()
        
        # Register example tool
        schema = ToolSchema(
            name="repeat_text",
            description="Repeats text a specified number of times",
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to repeat"},
                    "count": {"type": "integer", "description": "Number of repetitions"}
                },
                "required": ["text"]
            },
            returns={"type": "string"},
            category="text",
            tags=["utility", "text-processing"]
        )
        server.register_tool("repeat_text", example_tool, schema)
        
        # Test tools/list
        list_request = json.dumps({
            "jsonrpc": "2.0",
            "method": "tools/list",
            "params": {},
            "id": "1"
        })
        list_response = await server.handle_request(list_request)
        print("Tools list:", list_response)
        
        # Test tools/schema
        schema_request = json.dumps({
            "jsonrpc": "2.0",
            "method": "tools/schema",
            "params": {"name": "repeat_text"},
            "id": "2"
        })
        schema_response = await server.handle_request(schema_request)
        print("Tool schema:", schema_response)
        
        # Test tools/call
        call_request = json.dumps({
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {
                "name": "repeat_text",
                "arguments": {"text": "Hello ", "count": 3}
            },
            "id": "3"
        })
        call_response = await server.handle_request(call_request)
        print("Tool call result:", call_response)
    
    asyncio.run(main())
