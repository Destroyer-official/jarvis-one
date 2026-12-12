"""
Tool Executor for JARVIS
Handles execution of tool functions from automation, search, and document agents.
"""

from typing import Dict, Any, List
import logging
from jarvis_one.agents.router_agent import FunctionCall


logger = logging.getLogger(__name__)


class ToolExecutor:
    """
    Executes tool functions and formats results for incorporation into responses.
    """
    
    def __init__(self, automation_agent, search_agent, document_agent, vision_agent=None, web_scraper=None):
        """
        Initialize Tool Executor.
        
        Args:
            automation_agent: AutomationAgent instance
            search_agent: SearchAgent instance
            document_agent: DocumentAgent instance
            vision_agent: VisionAgent instance (optional)
            web_scraper: WebScraper instance (optional)
        """
        self.automation_agent = automation_agent
        self.search_agent = search_agent
        self.document_agent = document_agent
        self.vision_agent = vision_agent
        self.web_scraper = web_scraper
        logger.info("Tool Executor initialized")
    
    def execute_function(self, function_call: FunctionCall) -> Dict[str, Any]:
        """
        Execute a detected function call using the appropriate tool agent.
        
        Args:
            function_call: FunctionCall object with function name and parameters
            
        Returns:
            Dictionary with execution result and metadata
        """
        func_name = function_call.function_name
        params = function_call.parameters
        
        logger.info(f"Executing function: {func_name} with params: {params}")
        print(f"   [Executing tool: {func_name}]")
        
        try:
            # Route to appropriate agent based on function name
            result = None
            error = None
            
            # Automation Agent Functions - Screen Capture
            if func_name == "capture_screen":
                result = self.automation_agent.screen_capture.capture_screen(
                    monitor_number=params.get("monitor_number", 1)
                )
            
            elif func_name == "capture_region":
                result = self.automation_agent.screen_capture.capture_region(
                    x=params.get("x", 0),
                    y=params.get("y", 0),
                    width=params.get("width", 800),
                    height=params.get("height", 600)
                )
            
            # Automation Agent Functions - Desktop Control
            elif func_name == "move_mouse":
                result = self.automation_agent.desktop_control.move_mouse(
                    x=params.get("x", 0),
                    y=params.get("y", 0),
                    duration=params.get("duration", 0.5)
                )
            
            elif func_name == "click_mouse":
                result = self.automation_agent.desktop_control.click(
                    x=params.get("x"),
                    y=params.get("y"),
                    button=params.get("button", "left")
                )
            
            elif func_name == "type_text":
                result = self.automation_agent.desktop_control.type_text(
                    text=params.get("text", ""),
                    interval=params.get("interval", 0.05)
                )
            
            elif func_name == "press_key":
                result = self.automation_agent.desktop_control.press_key(
                    key=params.get("key", "enter"),
                    presses=params.get("presses", 1)
                )
            
            elif func_name == "hotkey":
                keys = params.get("keys", [])
                if isinstance(keys, str):
                    keys = keys.split("+")
                result = self.automation_agent.desktop_control.hotkey(*keys)
            
            # Automation Agent Functions - System Control
            elif func_name == "launch_app":
                result = self.automation_agent.system_control.launch_app(
                    app_name=params.get("app_name", ""),
                    args=params.get("args", "")
                )
            
            elif func_name == "close_app":
                result = self.automation_agent.system_control.close_app(
                    app_name=params.get("app_name", ""),
                    force=params.get("force", False)
                )
            
            elif func_name == "set_volume":
                result = self.automation_agent.system_control.set_volume(
                    level=params.get("level", 50)
                )
            
            elif func_name == "set_brightness":
                result = self.automation_agent.system_control.set_brightness(
                    level=params.get("level", 50)
                )
            
            elif func_name == "toggle_setting":
                result = self.automation_agent.system_control.toggle_setting(
                    setting=params.get("setting", ""),
                    state=params.get("state")
                )
            
            # Automation Agent Functions - File Management
            elif func_name == "create_folder":
                result = self.automation_agent.file_manager.create_folder(
                    path=params.get("path", "")
                )
            
            elif func_name == "move_file":
                result = self.automation_agent.file_manager.move_file(
                    source=params.get("source", ""),
                    destination=params.get("destination", "")
                )
            
            elif func_name == "organize_files":
                result = self.automation_agent.file_manager.organize_files(
                    directory=params.get("directory", "."),
                    strategy=params.get("strategy", "type")
                )
            
            elif func_name == "search_files":
                result = self.automation_agent.file_manager.search_files(
                    pattern=params.get("pattern", "*"),
                    directory=params.get("directory", "."),
                    recursive=params.get("recursive", True)
                )
            
            # Search Agent Functions
            elif func_name == "search_web":
                result = self.search_agent.search_web(
                    query=params.get("query", ""),
                    num_results=params.get("num_results", 5)
                )
            
            elif func_name == "extract_content":
                result = self.search_agent.extract_content(
                    url=params.get("url", "")
                )
            
            elif func_name == "search_and_summarize":
                result = self.search_agent.search_and_summarize(
                    query=params.get("query", ""),
                    num_results=params.get("num_results", 5),
                    extract_full_content=params.get("extract_full_content", False)
                )
            
            # Web Scraper (Playwright) Deep Research Functions
            elif func_name in ["browse_autonomously", "explore_topic", "research_topic", "scrape_entire_website"]:
                if not self.web_scraper:
                    error = "WebScraper is not initialized. Cannot perform deep research."
                else:
                    if func_name == "browse_autonomously":
                        result = self.web_scraper.browse_autonomously(
                            starting_url=params.get("starting_url", ""),
                            max_depth=params.get("max_depth", 3),
                            max_pages=params.get("max_pages", 10)
                        )
                    elif func_name == "explore_topic":
                        result = self.web_scraper.explore_topic(
                            topic=params.get("topic", ""),
                            depth=params.get("depth", 5),
                            max_pages=params.get("max_pages", 20)
                        )
                    elif func_name == "research_topic":
                        result = self.web_scraper.research_topic(
                            topic=params.get("topic", ""),
                            depth=params.get("depth", 2)
                        )
                    elif func_name == "scrape_entire_website":
                        result = self.web_scraper.scrape_entire_website(
                            base_url=params.get("base_url", ""),
                            max_pages=params.get("max_pages", 20)
                        )
            
            # Vision Agent Functions
            elif func_name == "analyze_image":
                image_path = params.get("image_path", "")
                question = params.get("question", "What do you see in this image?")
                result = self.vision_agent.analyze(question, image_path)
            
            elif func_name == "analyze_screen":
                # First capture screenshot
                screenshot_path = self.automation_agent.screen_capture.capture_screen(monitor_number=1)
                # Then analyze it
                focus = params.get("focus", "general")
                question = params.get("question", "What's on the screen?")
                result = self.vision_agent.analyze_screen(screenshot_path, focus)
            
            elif func_name == "extract_text_from_image":
                image_path = params.get("image_path", "")
                result = self.vision_agent.analyze("Extract all text from this image", image_path)
            
            # Document Agent Functions
            elif func_name == "read_pdf":
                result = self.document_agent.read_pdf(
                    file_path=params.get("file_path", "")
                )
            
            elif func_name == "read_docx":
                result = self.document_agent.read_docx(
                    file_path=params.get("file_path", "")
                )
            
            elif func_name == "read_text":
                result = self.document_agent.read_text(
                    file_path=params.get("file_path", "")
                )
            
            elif func_name == "read_document":
                result = self.document_agent.read_document(
                    file_path=params.get("file_path", ""),
                    store=params.get("store", True)
                )
            
            elif func_name == "search_documents":
                result = self.document_agent.search_documents(
                    query=params.get("query", ""),
                    top_k=params.get("top_k", 5)
                )
            
            else:
                error = f"Unknown function: {func_name}"
                logger.warning(error)
            
            # Log result
            if error:
                logger.error(f"Function execution failed: {error}")
                return {
                    "success": False,
                    "function": func_name,
                    "error": error,
                    "result": None
                }
            else:
                logger.info(f"Function executed successfully: {func_name}")
                return {
                    "success": True,
                    "function": func_name,
                    "result": result,
                    "error": None
                }
        
        except Exception as e:
            error_msg = f"Function execution error: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return {
                "success": False,
                "function": func_name,
                "error": error_msg,
                "result": None
            }
    
    def format_result(self, execution_result: Dict) -> str:
        """
        Format function execution result for inclusion in response.
        
        Args:
            execution_result: Dictionary with execution result
            
        Returns:
            Formatted string describing the result
        """
        if not execution_result["success"]:
            return f"❌ Tool execution failed: {execution_result['error']}"
        
        func_name = execution_result["function"]
        result = execution_result["result"]
        
        # Format based on function type
        if func_name in ["capture_screen", "capture_region"]:
            return f"✅ Screenshot captured: {result}"
        
        elif func_name in ["move_mouse", "click_mouse", "type_text", "press_key", "hotkey"]:
            return f"✅ Desktop action completed: {func_name}"
        
        elif func_name in ["launch_app", "close_app", "set_volume", "set_brightness", "toggle_setting"]:
            return f"✅ System command executed: {func_name}"
        
        elif func_name in ["create_folder", "move_file", "organize_files"]:
            return f"✅ File operation completed: {func_name}"
        
        elif func_name == "search_files":
            if isinstance(result, list):
                return f"✅ Found {len(result)} files matching the pattern"
            return f"✅ File search completed"
        
        elif func_name == "search_web":
            if isinstance(result, list):
                summary = f"✅ Found {len(result)} search results:\n"
                for i, res in enumerate(result[:3], 1):
                    summary += f"{i}. {res.title}\n   {res.url}\n"
                return summary
            return f"✅ Web search completed"
        
        elif func_name == "search_and_summarize":
            if isinstance(result, dict) and "summary" in result:
                return f"✅ Search completed. Summary:\n{result['summary']}"
            return f"✅ Web search and summarization completed"
        
        elif func_name == "extract_content":
            if isinstance(result, str):
                preview = result[:300] + "..." if len(result) > 300 else result
                return f"✅ Content extracted:\n{preview}"
            return f"✅ Content extraction completed"
            
        elif func_name in ["browse_autonomously", "explore_topic", "research_topic", "scrape_entire_website"]:
            if isinstance(result, dict):
                # Format deep research results
                summary = "🔬 Deep Research Completed\n"
                if "explored_urls" in result:
                    summary += f"- Pages Scraped: {len(result['explored_urls'])}\n"
                if "failed_urls" in result:
                    summary += f"- Failed URLs: {len(result['failed_urls'])}\n"
                if "topic" in result:
                    summary += f"- Topic: {result['topic']}\n"
                
                # Check for large content to pass to LLM Context
                if "combined_content" in result and result["combined_content"]:
                    content = result["combined_content"]
                    
                    # Store deeply researched content in RAG Memory automatically if possible
                    if self.document_agent and self.document_agent.memory_module:
                        try:
                            self.document_agent.store_document(
                                file_path=f"web_research_{func_name}_{int(time.time())}.txt",
                                content=content,
                                metadata={"source": "deep_research", "topic": result.get("topic", "unknown"), "url": "multiple"}
                            )
                            summary += f"- Embedded deeply into RAG Memory module\n"
                        except Exception as e:
                            logger.error(f"Failed to store deep research in memory: {e}")

                    preview = content[:500] + "...\n[Content truncated for preview. Full content loaded into context.]" if len(content) > 500 else content
                    summary += f"\nSnippet of gathered intelligence:\n{preview}"
                return summary
            elif isinstance(result, list):
                summary = f"✅ Deep Research returned {len(result)} pages.\n"
                
                # Try to store pages in RAG memory
                stored_count = 0
                for page in result:
                    url = page.url if hasattr(page, 'url') else page.get("url", "unknown")
                    title = page.title if hasattr(page, 'title') else page.get("title", "No Title")
                    content = page.content if hasattr(page, 'content') else page.get("content", "")
                    
                    if content and self.document_agent and self.document_agent.memory_module:
                        try:
                            self.document_agent.store_document(
                                file_path=url,
                                content=content,
                                metadata={"source": "deep_research", "title": title}
                            )
                            stored_count += 1
                        except Exception as e:
                            logger.error(f"Failed to store scoped page {url} in memory: {e}")

                if stored_count > 0:
                    summary += f"- Successfully chunked and stored {stored_count} pages in persistent RAG.\n\n"

                for i, page in enumerate(result[:3], 1):
                    title = page.title if hasattr(page, 'title') else page.get("title", "No Title")
                    url = page.url if hasattr(page, 'url') else page.get("url", "No URL")
                    summary += f"{i}. {title} ({url})\n"
                return summary
            return f"✅ Deep Research action '{func_name}' completed."
        
        elif func_name in ["read_pdf", "read_docx", "read_text"]:
            if isinstance(result, str):
                preview = result[:300] + "..." if len(result) > 300 else result
                return f"✅ Document read successfully:\n{preview}"
            return f"✅ Document read completed"
        
        elif func_name == "read_document":
            if isinstance(result, dict):
                if result.get("success"):
                    content = result.get("content", "")
                    preview = content[:300] + "..." if len(content) > 300 else content
                    return f"✅ Document read successfully:\n{preview}"
                else:
                    return f"❌ Document reading failed: {result.get('error', 'Unknown error')}"
            return f"✅ Document processing completed"
        
        elif func_name == "search_documents":
            if isinstance(result, list):
                summary = f"✅ Found {len(result)} relevant document chunks:\n"
                for i, doc in enumerate(result[:3], 1):
                    summary += f"{i}. {doc.get('file_name', 'Unknown')} (relevance: {doc.get('relevance_score', 0):.2f})\n"
                return summary
            return f"✅ Document search completed"
        
        elif func_name in ["analyze_image", "analyze_screen", "extract_text_from_image"]:
            # Vision results should be returned directly as they contain the actual analysis
            if isinstance(result, str):
                return f"👁️ Vision Analysis:\n{result}"
            return f"✅ Vision analysis completed"
        
        else:
            return f"✅ Function executed: {func_name}"

    def get_tool_catalog(self):
        """Return structured schemas for all available native tools."""
        catalog = [
            {"name": "capture_screen", "description": "Capture a screenshot", "parameters": {"monitor_number": "int"}},
            {"name": "capture_region", "description": "Capture a screen region", "parameters": {"x": "int", "y": "int", "width": "int", "height": "int"}},
            {"name": "move_mouse", "description": "Move mouse cursor", "parameters": {"x": "int", "y": "int", "duration": "float"}},
            {"name": "click_mouse", "description": "Click mouse button", "parameters": {"x": "int", "y": "int", "button": "str"}},
            {"name": "type_text", "description": "Type text on keyboard", "parameters": {"text": "str", "interval": "float"}},
            {"name": "press_key", "description": "Press a keyboard key", "parameters": {"key": "str", "presses": "int"}},
            {"name": "hotkey", "description": "Press key combination", "parameters": {"keys": "list"}},
            {"name": "launch_app", "description": "Launch an application", "parameters": {"app_name": "str", "args": "str"}},
            {"name": "close_app", "description": "Close an application", "parameters": {"app_name": "str", "force": "bool"}},
            {"name": "set_volume", "description": "Set system volume", "parameters": {"level": "int"}},
            {"name": "set_brightness", "description": "Set screen brightness", "parameters": {"level": "int"}},
            {"name": "toggle_setting", "description": "Toggle a system setting", "parameters": {"setting": "str", "state": "bool"}},
            {"name": "create_folder", "description": "Create a folder", "parameters": {"path": "str"}},
            {"name": "move_file", "description": "Move or rename a file", "parameters": {"source": "str", "destination": "str"}},
            {"name": "organize_files", "description": "Organize files in a directory", "parameters": {"directory": "str", "strategy": "str"}},
            {"name": "search_files", "description": "Search for files", "parameters": {"pattern": "str", "directory": "str", "recursive": "bool"}},
            {"name": "search_web", "description": "Search the web", "parameters": {"query": "str", "num_results": "int"}},
            {"name": "extract_content", "description": "Extract content from URL", "parameters": {"url": "str"}},
            {"name": "search_and_summarize", "description": "Search web and summarize results", "parameters": {"query": "str", "num_results": "int"}},
            {"name": "browse_autonomously", "description": "Autonomously browse from a URL", "parameters": {"starting_url": "str", "max_depth": "int", "max_pages": "int"}},
            {"name": "explore_topic", "description": "Deep explore a topic online", "parameters": {"topic": "str", "depth": "int", "max_pages": "int"}},
            {"name": "research_topic", "description": "Research a topic via web scraping", "parameters": {"topic": "str", "depth": "int"}},
            {"name": "analyze_image", "description": "Analyze an image with vision", "parameters": {"image_path": "str", "question": "str"}},
            {"name": "analyze_screen", "description": "Analyze current screen content", "parameters": {"focus": "str", "question": "str"}},
            {"name": "read_pdf", "description": "Read a PDF file", "parameters": {"file_path": "str"}},
            {"name": "read_docx", "description": "Read a Word document", "parameters": {"file_path": "str"}},
            {"name": "read_text", "description": "Read a text file", "parameters": {"file_path": "str"}},
            {"name": "read_document", "description": "Read any supported document", "parameters": {"file_path": "str", "store": "bool"}},
            {"name": "search_documents", "description": "Search stored documents", "parameters": {"query": "str", "top_k": "int"}},
        ]
        return catalog
