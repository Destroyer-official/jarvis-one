"""
Router Agent - Intelligent intent classification and agent selection
Handles routing decisions, function calling detection, and parameter extraction
Enhanced with SMART path extraction for Windows paths with spaces.

This module provides intelligent routing capabilities for the JARVIS assistant,
including intent classification, agent selection, function call detection,
and parameter extraction from natural language queries.
"""

from dataclasses import dataclass
from typing import List, Optional, Dict, Any, Tuple
import re
import os
import logging

# Configure logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


@dataclass
class Intent:
    """Represents a classified user intent"""
    category: str
    confidence: float
    entities: List[str]
    requires_function_call: bool
    suggested_agent: str


@dataclass
class FunctionCall:
    """Represents a detected function call"""
    function_name: str
    parameters: Dict[str, Any]
    confidence: float


@dataclass
class Function:
    """Represents a tool/function definition"""
    name: str
    description: str
    parameters: Dict[str, Dict[str, Any]]
    category: str


class RouterAgent:
    """
    Intelligent routing agent that classifies user intent and selects appropriate specialist agents.
    Uses keyword patterns and semantic matching for classification.
    """
    
    def __init__(self):
        """
        Initialize the RouterAgent with intent patterns and tool registry.
        
        Sets up keyword patterns for intent classification and registers
        all default tools for function calling.
        """
        logger.info("Initializing RouterAgent")
        self.tool_registry: Dict[str, Function] = {}
        self._initialize_patterns()
        self._register_default_tools()
        logger.info(f"RouterAgent initialized with {len(self.tool_registry)} tools registered")
        
    def _initialize_patterns(self):
        """Initialize keyword patterns for intent classification"""
        self.intent_patterns = {
            "coding": {
                "keywords": [
                    "code", "python", "script", "function", "class", "debug",
                    "program", "algorithm", "implement", "write code", "fix bug",
                    "syntax", "error", "compile", "run", "execute code",
                    "javascript", "html", "css", "java", "c++", "programming"
                ],
                "agent": "coder",
                "weight": 1.0
            },
            "reasoning": {
                "keywords": [
                    "math", "solve", "calculate", "logic", "think", "analyze",
                    "reason", "problem", "equation", "proof", "deduce",
                    "figure out", "work through", "step by step", "complex",
                    "puzzle", "riddle", "strategy", "plan", "times", "plus",
                    "minus", "divide", "multiply"
                ],
                "agent": "thinker",
                "weight": 1.0
            },
            "vision": {
                "keywords": [
                    "look at", "see", "image", "picture", "photo", "screenshot",
                    "visual", "show", "view", "analyze image", "what's in",
                    "describe image", "read image", "ocr", "screen", "check this",
                    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", "image file",
                    "what is in", "analyze this", "look", "examine"
                ],
                "agent": "vision",
                "weight": 1.2  # Higher weight for vision
            },
            "search": {
                "keywords": [
                    "search", "search for", "google", "find online", "look up", "web search",
                    "internet", "current", "latest", "news", "today",
                    "what's happening", "recent", "browse", "website", "search the web",
                    "find information", "look online", "tutorials", "how to",
                    "scrape", "deep research", "research topic", "explore topic", "crawl website"
                ],
                "agent": "friend",
                "weight": 1.2  # Higher weight for search
            },
            "document": {
                "keywords": [
                    "read pdf", "pdf", "document", "docx", "text file",
                    "open file", "read file", "parse", "extract from",
                    "summarize document", "analyze document", "read document"
                ],
                "agent": "friend",
                "weight": 1.0
            },
            "automation": {
                "keywords": [
                    "screenshot", "capture screen", "take a screenshot", "grab screenshot",
                    "click", "type", "mouse", "keyboard", "control", "automate", 
                    "launch", "open app", "close app", "volume", "brightness", "system",
                    "move file", "move", "copy file", "copy", "delete file", "delete",
                    "create folder", "organize files", "rename", "transfer",
                    "from desktop", "to desktop", "to documents", "to music", "to pictures"
                ],
                "agent": "friend",
                "weight": 1.5  # Higher weight for automation to beat vision
            },
            "multi_step": {
                "keywords": [
                    "first", "then", "after that", "finally", "step 1",
                    "multiple steps", "sequence", "workflow", "process",
                    "plan and", "research and", "find and then"
                ],
                "agent": "thinker",  # Thinker handles decomposition
                "weight": 0.8
            },
            "conversation": {
                "keywords": [
                    "hello", "hi", "hey", "thanks", "thank you", "bye", "goodbye",
                    "how are you", "what's up", "tell me about", "explain",
                    "chat", "talk", "discuss", "good morning", "good evening",
                    "how are you today", "nice to meet you"
                ],
                "agent": "friend",
                "weight": 0.8  # Increased weight so conversation beats weak search matches
            }
        }
        
    def classify_intent(self, query: str, context: Optional[Dict[str, Any]] = None) -> Intent:
        """
        Classify user intent using keyword patterns and semantic matching.
        
        Uses a weighted keyword matching system to determine the user's intent
        from their natural language query. Supports multiple intent categories
        including coding, reasoning, vision, search, document, automation,
        multi-step, and conversation.
        
        Args:
            query: User input text to classify
            context: Optional conversation context for improved classification
            
        Returns:
            Intent object containing:
                - category: The classified intent category
                - confidence: Confidence score (0.0 to 1.0)
                - entities: List of matched keywords/entities
                - requires_function_call: Whether a function call is needed
                - suggested_agent: The recommended agent to handle this intent
                
        Example:
            >>> router = RouterAgent()
            >>> intent = router.classify_intent("Write a Python function")
            >>> print(intent.category)  # "coding"
            >>> print(intent.suggested_agent)  # "coder"
        """
        logger.debug(f"Classifying intent for query: '{query[:50]}...'")
        query_lower = query.lower()
        scores = {}
        matched_entities = []
        
        # Special case: Check for image file paths
        image_extensions = ['.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.tiff', '.svg']
        if any(ext in query_lower for ext in image_extensions):
            # Boost vision score significantly for image file paths
            scores["vision"] = 2.0
            matched_entities.append("image_file_path")
        
        # Score each intent category
        for category, pattern_data in self.intent_patterns.items():
            score = 0.0
            keywords = pattern_data["keywords"]
            weight = pattern_data["weight"]
            
            # Count keyword matches with position weighting
            matches = 0
            match_strength = 0.0
            
            for keyword in keywords:
                if keyword in query_lower:
                    matches += 1
                    if keyword not in matched_entities:
                        matched_entities.append(keyword)
                    
                    # Bonus for exact word match vs substring
                    if f" {keyword} " in f" {query_lower} " or query_lower.startswith(keyword) or query_lower.endswith(keyword):
                        match_strength += 1.5
                    else:
                        match_strength += 1.0
            
            # Calculate score based on matches and weight
            if matches > 0:
                # Base score from match strength
                base_score = match_strength / 10.0  # Normalize
                
                # Boost for multiple matches
                match_bonus = min(1.0, matches / 2.0)
                
                # Apply category weight
                score = (base_score + match_bonus) * weight
                
            scores[category] = score
        
        # Find best match
        if not scores or max(scores.values()) == 0:
            # No matches, default to conversation
            logger.debug(f"No intent matches found, defaulting to conversation")
            return Intent(
                category="conversation",
                confidence=0.3,
                entities=[],
                requires_function_call=False,
                suggested_agent="friend"
            )
        
        best_category = max(scores, key=scores.get)
        best_score = scores[best_category]
        logger.debug(f"Best intent match: {best_category} (score: {best_score:.2f})")
        
        # Calculate confidence with better scaling
        # High scores get high confidence, but cap at 0.95
        confidence = min(0.95, best_score)
        
        # Boost confidence if significantly better than second best
        sorted_scores = sorted(scores.values(), reverse=True)
        if len(sorted_scores) > 1 and sorted_scores[0] > sorted_scores[1] * 1.5:
            confidence = min(0.95, confidence * 1.2)
        
        # Determine if function call is needed
        requires_function_call = best_category in ["automation", "search", "document", "vision"]
        
        result = Intent(
            category=best_category,
            confidence=confidence,
            entities=matched_entities[:5],  # Limit to top 5
            requires_function_call=requires_function_call,
            suggested_agent=self.intent_patterns[best_category]["agent"]
        )
        
        logger.info(f"Intent classified: {best_category} (confidence: {confidence:.2f}, agent: {result.suggested_agent})")
        return result
    
    def select_agent(self, intent: Intent) -> str:
        """
        Select the appropriate specialist agent based on intent classification.
        
        Uses confidence thresholds to determine which agent should handle
        the user's request. Falls back to the Friend agent for low-confidence
        classifications.
        
        Args:
            intent: Classified intent object containing category and confidence
            
        Returns:
            Agent name string, one of: "coder", "thinker", "friend", "vision"
            
        Confidence Thresholds:
            - >= 0.7: High confidence, use suggested agent
            - >= 0.5: Medium confidence, use suggested agent
            - < 0.5: Low confidence, fallback to "friend" agent
        """
        # High confidence threshold
        if intent.confidence >= 0.7:
            logger.debug(f"High confidence ({intent.confidence:.2f}), selecting {intent.suggested_agent}")
            return intent.suggested_agent
        
        # Medium confidence - still use suggested agent
        elif intent.confidence >= 0.5:
            logger.debug(f"Medium confidence ({intent.confidence:.2f}), selecting {intent.suggested_agent}")
            return intent.suggested_agent
        
        # Low confidence - fallback to Friend agent
        else:
            logger.debug(f"Low confidence ({intent.confidence:.2f}), falling back to friend agent")
            return "friend"
    
    def register_function(self, function: Function) -> None:
        """
        Register a tool/function in the tool registry.
        
        Adds a new function definition to the registry, making it available
        for function call detection and parameter extraction.
        
        Args:
            function: Function definition to register, must include name,
                     description, parameters schema, and category
                     
        Raises:
            ValueError: If function with same name already exists (optional check)
        """
        if function.name in self.tool_registry:
            logger.warning(f"Overwriting existing function: {function.name}")
        
        self.tool_registry[function.name] = function
        logger.debug(f"Registered function: {function.name} (category: {function.category})")
    
    def detect_function_call(self, query: str) -> Optional[FunctionCall]:
        """
        Detect if the query requires a function/tool call using SMART detection.
        
        Uses a two-phase approach:
        1. Pattern matching for common actions (high priority)
        2. Keyword matching against registered functions (fallback)
        
        Args:
            query: User input text to analyze
            
        Returns:
            FunctionCall object if a function is detected, containing:
                - function_name: Name of the detected function
                - parameters: Extracted parameters dictionary
                - confidence: Detection confidence score (0.0 to 1.0)
            Returns None if no function call is detected
            
        Example:
            >>> router = RouterAgent()
            >>> func_call = router.detect_function_call("Take a screenshot")
            >>> print(func_call.function_name)  # "capture_screen"
        """
        logger.debug(f"Detecting function call for query: '{query[:50]}...'")
        query_lower = query.lower()
        
        # SMART ACTION PATTERNS - detect specific actions first
        # Order matters! More specific patterns should come first
        action_patterns = {
            'capture_screen': [
                r'(?:take|capture|grab)\s+(?:a\s+)?(?:screenshot|screen\s*shot)',
                r'(?:capture|grab)\s+(?:the\s+)?screen',
                r'screenshot\s+(?:of|my)\s+(?:screen|desktop)',
            ],
            'launch_app': [
                r'(?:open|launch|start|run)\s+(?:the\s+)?(?:chrome|notepad|firefox|edge|browser|calculator|paint|word|excel|vscode|visual\s+studio)',
                r'(?:open|launch|start)\s+\w+\s+(?:browser|application|app)',
            ],
            'search_web': [
                r'(?:search|google)\s+(?:for\s+)?(?!files)(?!file)(?!folder)',  # Negative lookahead to avoid "search for files"
                r'(?:find|look\s+up)\s+(?:for\s+)?.*?(?:on\s+)?(?:the\s+)?(?:web|internet|online)',
                r'search\s+(?:for\s+)?(?:python|ai|news|tutorials|information)',  # Common search terms
            ],
            'search_files': [
                r'(?:list|show|display)\s+(?:all\s+)?(?:files|contents)',
                r'what\s+(?:files|is)\s+in\s+(?:the\s+)?(?:folder|directory)',
                r'(?:search|find)\s+(?:for\s+)?files',
            ],
            'analyze_image': [
                r'(?:look\s+at|analyze|check|examine|see|view|describe|what\s+(?:is\s+)?in)\s+.*?(?:image|picture|photo|\.(?:jpg|jpeg|png|gif|bmp|webp))',
                r'what\s+(?:is\s+)?(?:in|on)\s+.*?(?:\.(?:jpg|jpeg|png|gif|bmp|webp))',
                r'(?:\.(?:jpg|jpeg|png|gif|bmp|webp)).*?(?:look|analyze|check|examine|see|view|describe)',
            ],
            'move_file': [
                r'(?:move|transfer|relocate)\s+.*?(?:file|image|document|photo)?\s*(?:from|to)',
                r'(?:move|transfer)\s+.*?\s+to\s+',
                r'from\s+.*?\s+to\s+.*?(?:folder|directory|desktop|documents|music|pictures)',
            ],
            'copy_file': [
                r'copy\s+.*?(?:file|image|document|photo)?\s*(?:to)',
            ],
        }
        
        # Check action patterns first (higher priority)
        for action_name, patterns in action_patterns.items():
            for pattern in patterns:
                if re.search(pattern, query_lower):
                    # Found a match - get the function definition
                    if action_name in self.tool_registry:
                        func_def = self.tool_registry[action_name]
                        parameters = self.extract_parameters(query, func_def)
                        logger.info(f"Function call detected via pattern: {action_name} (confidence: 0.85)")
                        return FunctionCall(
                            function_name=action_name,
                            parameters=parameters,
                            confidence=0.85
                        )
                    else:
                        logger.warning(f"Pattern matched {action_name} but function not registered")
        
        # Fallback: Check each registered function by keyword matching
        best_match = None
        best_score = 0.0
        
        # Sort functions to prioritize more specific ones (longer names first)
        sorted_functions = sorted(self.tool_registry.items(), key=lambda x: len(x[0]), reverse=True)
        
        for func_name, func_def in sorted_functions:
            score = 0.0
            
            # Check if function keywords appear in query
            func_keywords = func_def.description.lower().split()
            matches = sum(1 for keyword in func_keywords if keyword in query_lower)
            
            if matches > 0:
                score = matches / len(func_keywords)
                
                # Boost score for exact function name matches
                if func_name.replace('_', ' ') in query_lower:
                    score += 0.3
                
                # Prefer more specific function names (e.g., capture_screen over capture_region)
                if score > best_score or (score == best_score and len(func_name) > len(best_match.name if best_match else "")):
                    best_score = score
                    best_match = func_def
        
        # Lower threshold for function call detection
        if best_score >= 0.25 and best_match:
            parameters = self.extract_parameters(query, best_match)
            logger.info(f"Function call detected via keyword matching: {best_match.name} (confidence: {best_score:.2f})")
            
            return FunctionCall(
                function_name=best_match.name,
                parameters=parameters,
                confidence=best_score
            )
        
        logger.debug("No function call detected")
        return None
    
    def extract_parameters(self, query: str, function: Function) -> Dict[str, Any]:
        """
        Extract function parameters from user query using SMART extraction.
        
        Handles complex parameter extraction including:
        - Windows paths with spaces (quoted and unquoted)
        - Source/destination pairs for file operations
        - Search queries and text content
        - Integer and boolean values
        - Natural language parameter descriptions
        
        Args:
            query: User input text containing parameters
            function: Function definition with parameter schema defining
                     expected parameter names, types, and descriptions
            
        Returns:
            Dictionary mapping parameter names to extracted values.
            May be empty if no parameters could be extracted.
            
        Example:
            >>> router = RouterAgent()
            >>> func = router.tool_registry['move_file']
            >>> params = router.extract_parameters(
            ...     "Move file.txt from desktop to documents",
            ...     func
            ... )
            >>> print(params)  # {'source': '...desktop/file.txt', 'destination': '...documents'}
        """
        logger.debug(f"Extracting parameters for function: {function.name}")
        parameters = {}
        query_lower = query.lower()
        
        # Use smart path extraction for file-related functions
        all_paths = self._extract_all_paths_smart(query)
        
        # Handle specific function types with smart extraction
        func_name = function.name.lower()
        
        if func_name in ['move_file', 'copy_file']:
            source, destination = self._extract_source_destination_smart(query, all_paths)
            if source:
                parameters['source'] = source
            if destination:
                parameters['destination'] = destination
            return parameters
        
        elif func_name in ['analyze_image', 'extract_text_from_image']:
            if all_paths:
                parameters['image_path'] = all_paths[0]
            else:
                # Fallback: Try to find any path-like string in the query
                # First check for quoted strings (highest priority)
                quoted_match = re.search(r'["\']([^"\']+\.[a-zA-Z0-9]{2,4})["\']', query)
                if quoted_match:
                    parameters['image_path'] = quoted_match.group(1)
                else:
                    # Look for patterns like C:\...\file.ext or paths with common extensions
                    path_match = re.search(r'([A-Za-z]:\\[^\s"\']+\.[a-zA-Z0-9]{2,4})', query)
                    if path_match:
                        parameters['image_path'] = path_match.group(1)
                    else:
                        # Try to find path after common keywords
                        for keyword in ['at ', 'in ', 'check ', 'look at ', 'analyze ', 'image ']:
                            if keyword in query.lower():
                                idx = query.lower().find(keyword) + len(keyword)
                                remaining = query[idx:].strip().strip('"\'')
                                if remaining and (os.path.exists(remaining) or re.match(r'^[A-Za-z]:', remaining)):
                                    parameters['image_path'] = remaining
                                    break
            return parameters
        
        elif func_name in ['read_pdf', 'read_docx', 'read_text', 'read_document']:
            if all_paths:
                parameters['file_path'] = all_paths[0]
            return parameters
        
        # Default parameter extraction for other functions
        for param_name, param_schema in function.parameters.items():
            param_type = param_schema.get("type", "string")
            
            if param_type == "string":
                if "path" in param_name or "file" in param_name:
                    # Use smart path extraction
                    if all_paths:
                        parameters[param_name] = all_paths[0]
                elif "query" in param_name or "search" in param_name:
                    # Extract search query
                    query_match = self._extract_search_query(query)
                    if query_match:
                        parameters[param_name] = query_match
                elif "text" in param_name or "message" in param_name:
                    parameters[param_name] = query
                else:
                    # Try quoted strings
                    quoted = re.findall(r'"([^"]*)"', query)
                    if quoted:
                        parameters[param_name] = quoted[0]
            
            elif param_type == "integer":
                numbers = re.findall(r'\d+', query)
                if numbers:
                    parameters[param_name] = int(numbers[0])
            
            elif param_type == "boolean":
                if any(word in query_lower for word in ["yes", "true", "enable", "on"]):
                    parameters[param_name] = True
                elif any(word in query_lower for word in ["no", "false", "disable", "off"]):
                    parameters[param_name] = False
        
        return parameters
    
    def _extract_all_paths_smart(self, text: str) -> List[str]:
        """
        SMART path extraction that handles Windows paths with spaces.
        
        This method uses multiple extraction strategies to handle various
        path formats including quoted paths, unquoted paths with spaces,
        and relative paths. It's specifically designed to handle Windows
        paths correctly, including those with spaces in directory names.
        
        Args:
            text: Input text that may contain file paths
            
        Returns:
            List of extracted file paths (may be empty)
            
        Note:
            This fixes the critical bug where paths like 'C:\\Users\\shantanu pati\\...'
            were truncated at the space. Now handles such paths correctly.
        """
        logger.debug(f"Extracting paths from text: '{text[:50]}...'")
        paths = []
        
        # Method 1: Extract quoted paths first (highest priority)
        quoted_patterns = [
            r'"([A-Za-z]:[^"]+)"',
            r"'([A-Za-z]:[^']+)'",
        ]
        for pattern in quoted_patterns:
            matches = re.findall(pattern, text)
            for match in matches:
                clean_path = match.strip()
                if clean_path and clean_path not in paths:
                    paths.append(clean_path)
        
        # Method 2: Extract unquoted Windows paths with spaces
        # Look for drive letter and extract until we hit a file extension or end marker
        # This pattern captures paths like C:\Users\shantanu pati\Desktop\file.png
        drive_pattern = r'([A-Za-z]:\\[^\s]*(?:\s+[^\s\\/:*?"<>|]+)*\.[a-zA-Z0-9]{2,4})'
        drive_matches = re.findall(drive_pattern, text)
        for match in drive_matches:
            clean_path = match.strip().rstrip('.,;:!?')
            if clean_path and clean_path not in paths:
                paths.append(clean_path)
        
        # Method 3: Fallback - Look for drive letter and extract until file extension
        drive_pattern2 = r'([A-Za-z]:)'
        drive_matches2 = list(re.finditer(drive_pattern2, text))
        
        for match in drive_matches2:
            start_pos = match.start()
            remaining = text[start_pos:]
            
            # Skip if we already found this path
            already_found = any(remaining.startswith(p) for p in paths)
            if already_found:
                continue
            
            # Find path end by looking for file extension first
            ext_match = re.search(r'\.[a-zA-Z0-9]{2,4}(?=\s|$|[,;:!?])', remaining)
            
            if ext_match:
                # Found an extension - path ends after the extension
                end_pos = ext_match.end()
                potential_path = remaining[:end_pos].strip()
            else:
                # No extension found - look for end markers
                end_markers = [' to ', ' from ', ' and ', ' then ', ' after ', ' this ', ' that ', ' into ', '\n', '\r']
                end_pos = len(remaining)
                
                for marker in end_markers:
                    marker_pos = remaining.lower().find(marker)
                    if marker_pos > 0 and marker_pos < end_pos:
                        end_pos = marker_pos
                
                potential_path = remaining[:end_pos].strip()
            
            # Validate it looks like a path
            if re.search(r'\.[a-zA-Z0-9]{2,4}$', potential_path) or potential_path.endswith('\\'):
                potential_path = potential_path.rstrip('.,;:!?')
                if potential_path not in paths:
                    paths.append(potential_path)
        
        # Method 3: Look for relative paths with extensions
        relative_pattern = r'(?:^|\s)([a-zA-Z0-9_\-\.]+\.[a-zA-Z0-9]{2,4})(?:\s|$|[,.])'
        rel_matches = re.findall(relative_pattern, text)
        for match in rel_matches:
            if match not in paths and not match.startswith('.'):
                paths.append(match)
        
        # Method 4: Check for implicit user folder locations
        user_folders = {
            'desktop': os.path.expanduser('~/Desktop'),
            'documents': os.path.expanduser('~/Documents'),
            'downloads': os.path.expanduser('~/Downloads'),
            'pictures': os.path.expanduser('~/Pictures'),
            'music': os.path.expanduser('~/Music'),
            'videos': os.path.expanduser('~/Videos'),
        }
        text_lower_words = text.lower().replace(',', ' ').replace('.', ' ').split()
        for folder_name, folder_path in user_folders.items():
            if folder_name in text_lower_words and folder_path not in paths:
                paths.append(folder_path)
                
        # Clean and normalize paths
        cleaned_paths = []
        for path in paths:
            path = path.strip('"\'')
            path = path.replace('/', '\\')
            path = path.rstrip('.,;:!?')
            if path and path not in cleaned_paths:
                cleaned_paths.append(path)
        
        return cleaned_paths
    
    def _extract_source_destination_smart(self, text: str, paths: List[str]) -> Tuple[Optional[str], Optional[str]]:
        """
        Smart extraction of source and destination for move/copy operations.
        
        Handles multiple patterns:
        - "from X to Y" pattern
        - "move X to Y" pattern
        - Folder keyword inference (desktop, documents, etc.)
        - Multiple path extraction
        
        Args:
            text: Input text containing source/destination information
            paths: Pre-extracted list of paths from the text
            
        Returns:
            Tuple of (source, destination) where either may be None if not found
            
        Example:
            >>> router = RouterAgent()
            >>> source, dest = router._extract_source_destination_smart(
            ...     "Move file.txt from desktop to documents",
            ...     ["file.txt"]
            ... )
        """
        logger.debug(f"Extracting source/destination from: '{text[:50]}...'")
        source = None
        destination = None
        text_lower = text.lower()
        
        # Common user folders for destination inference
        user_folders = {
            'desktop': os.path.expanduser('~/Desktop'),
            'documents': os.path.expanduser('~/Documents'),
            'document': os.path.expanduser('~/Documents'),
            'downloads': os.path.expanduser('~/Downloads'),
            'pictures': os.path.expanduser('~/Pictures'),
            'music': os.path.expanduser('~/Music'),
            'videos': os.path.expanduser('~/Videos'),
        }
        
        # If we have 2+ paths, first is source, second is destination
        if len(paths) >= 2:
            source = paths[0]
            destination = paths[1]
        elif len(paths) == 1:
            source = paths[0]
            # Try to infer destination from keywords
            for folder_name, folder_path in user_folders.items():
                if folder_name in text_lower:
                    destination = folder_path
                    break
        
        # Parse "from X to Y" pattern more carefully
        # Use greedy matching for paths that may contain spaces
        from_to_match = re.search(r'from\s+["\']?(.+?)["\']?\s+to\s+["\']?(.+?)["\']?(?:\s*$|\s+and|\s+then)', text, re.IGNORECASE)
        if from_to_match:
            from_part = from_to_match.group(1).strip().strip('"\'')
            to_part = from_to_match.group(2).strip().strip('"\'')
            
            # Extract paths from these parts
            from_paths = self._extract_all_paths_smart(from_part)
            to_paths = self._extract_all_paths_smart(to_part)
            
            if from_paths:
                source = from_paths[0]
            else:
                # The from_part itself might be the path
                if re.match(r'^[A-Za-z]:', from_part):
                    source = from_part
            
            if to_paths:
                destination = to_paths[0]
            else:
                # The to_part itself might be the path
                if re.match(r'^[A-Za-z]:', to_part):
                    destination = to_part
                elif not destination:
                    # Check for folder keywords in to_part
                    for folder_name, folder_path in user_folders.items():
                        if folder_name in to_part.lower():
                            destination = folder_path
                            break
        
        # If still no destination, check for "to" keyword
        if source and not destination:
            to_match = re.search(r'\s+to\s+["\']?(.+?)["\']?(?:\s*$|\s+and|\s+then)', text, re.IGNORECASE)
            if to_match:
                to_part = to_match.group(1).strip().strip('"\'')
                to_paths = self._extract_all_paths_smart(to_part)
                if to_paths:
                    destination = to_paths[0]
                elif re.match(r'^[A-Za-z]:', to_part):
                    destination = to_part
                else:
                    for folder_name, folder_path in user_folders.items():
                        if folder_name in to_part.lower():
                            destination = folder_path
                            break
        
        # Final validation: ensure source and destination are different
        if source and destination and source == destination:
            # Something went wrong, try to re-extract
            # Look for the second path in the original text
            if len(paths) >= 2:
                destination = paths[1]
        
        return source, destination
    
    def _extract_search_query(self, text: str) -> Optional[str]:
        """Extract search query from text"""
        patterns = [
            r'search\s+(?:for\s+)?["\']([^"\']+)["\']',
            r'search\s+(?:for\s+)?(.+?)(?:\s+on|\s+in|$)',
            r'google\s+["\']?([^"\']+)["\']?',
            r'find\s+(?:online\s+)?["\']?([^"\']+)["\']?',
        ]
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return match.group(1).strip()
        return None
    
    def get_tool_registry(self) -> Dict[str, Function]:
        """
        Get a copy of the current tool registry.
        
        Returns a copy to prevent external modification of the internal registry.
        
        Returns:
            Dictionary mapping function names to Function objects.
            Contains all registered tools/functions available for calling.
        """
        return self.tool_registry.copy()
    
    def _register_default_tools(self):
        """
        Register all default tools from automation, search, and document agents.
        This creates the function definitions with parameter schemas.
        """
        # Screen Capture Tools
        self.register_function(Function(
            name="capture_screen",
            description="Capture screenshot of the entire screen or specific monitor",
            parameters={
                "monitor_number": {
                    "type": "integer",
                    "description": "Monitor to capture (1 = primary, 0 = all monitors)",
                    "default": 1
                }
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="capture_region",
            description="Capture screenshot of a specific screen region",
            parameters={
                "x": {"type": "integer", "description": "X coordinate of top-left corner"},
                "y": {"type": "integer", "description": "Y coordinate of top-left corner"},
                "width": {"type": "integer", "description": "Width of the region"},
                "height": {"type": "integer", "description": "Height of the region"}
            },
            category="automation"
        ))
        
        # Desktop Control Tools
        self.register_function(Function(
            name="move_mouse",
            description="Move mouse cursor to specified coordinates",
            parameters={
                "x": {"type": "integer", "description": "X coordinate"},
                "y": {"type": "integer", "description": "Y coordinate"},
                "duration": {"type": "number", "description": "Time in seconds to move", "default": 0.5}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="click_mouse",
            description="Click mouse at specified coordinates or current position",
            parameters={
                "x": {"type": "integer", "description": "X coordinate (optional)", "optional": True},
                "y": {"type": "integer", "description": "Y coordinate (optional)", "optional": True},
                "button": {"type": "string", "description": "Mouse button (left/right/middle)", "default": "left"}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="type_text",
            description="Type text using keyboard",
            parameters={
                "text": {"type": "string", "description": "Text to type"},
                "interval": {"type": "number", "description": "Interval between keystrokes", "default": 0.05}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="press_key",
            description="Press a keyboard key",
            parameters={
                "key": {"type": "string", "description": "Key to press (e.g., enter, tab, esc)"},
                "presses": {"type": "integer", "description": "Number of times to press", "default": 1}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="hotkey",
            description="Execute keyboard shortcut or hotkey combination",
            parameters={
                "keys": {"type": "array", "description": "Keys to press together (e.g., ['ctrl', 'c'])"}
            },
            category="automation"
        ))
        
        # System Control Tools
        self.register_function(Function(
            name="launch_app",
            description="Launch a Windows application",
            parameters={
                "app_name": {"type": "string", "description": "Name or path of application to launch"},
                "args": {"type": "string", "description": "Command-line arguments", "optional": True}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="close_app",
            description="Close a running Windows application",
            parameters={
                "app_name": {"type": "string", "description": "Name of application process to close"},
                "force": {"type": "boolean", "description": "Force close the application", "default": False}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="set_volume",
            description="Set system volume level",
            parameters={
                "level": {"type": "integer", "description": "Volume level (0-100)"}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="set_brightness",
            description="Set screen brightness level",
            parameters={
                "level": {"type": "integer", "description": "Brightness level (0-100)"}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="toggle_setting",
            description="Toggle Windows system settings like dark mode, bluetooth, wifi",
            parameters={
                "setting": {"type": "string", "description": "Setting to toggle (dark_mode/bluetooth/wifi)"},
                "state": {"type": "boolean", "description": "Explicit state (True=on, False=off)", "optional": True}
            },
            category="automation"
        ))
        
        # File Management Tools
        self.register_function(Function(
            name="create_folder",
            description="Create a new folder at specified path",
            parameters={
                "path": {"type": "string", "description": "Path where folder should be created"}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="move_file",
            description="Move a file from source to destination",
            parameters={
                "source": {"type": "string", "description": "Source file path"},
                "destination": {"type": "string", "description": "Destination file path or directory"}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="organize_files",
            description="Organize files in a directory by type, date, or name",
            parameters={
                "directory": {"type": "string", "description": "Directory containing files to organize"},
                "strategy": {"type": "string", "description": "Organization strategy (type/date/name)", "default": "type"}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="search_files",
            description="Search for files matching a pattern",
            parameters={
                "pattern": {"type": "string", "description": "Glob pattern to match (e.g., *.txt)"},
                "directory": {"type": "string", "description": "Directory to search in", "default": "."},
                "recursive": {"type": "boolean", "description": "Search recursively", "default": True}
            },
            category="automation"
        ))
        
        # Vision Tools
        self.register_function(Function(
            name="analyze_image",
            description="Analyze an image file and describe what's in it",
            parameters={
                "image_path": {"type": "string", "description": "Path to the image file"},
                "question": {"type": "string", "description": "Specific question about the image", "optional": True}
            },
            category="vision"
        ))
        
        self.register_function(Function(
            name="analyze_screen",
            description="Capture screenshot and analyze what's on the screen",
            parameters={
                "focus": {"type": "string", "description": "What to focus on (general/error/ui/text)", "default": "general"},
                "question": {"type": "string", "description": "Specific question about the screen", "optional": True}
            },
            category="vision"
        ))
        
        self.register_function(Function(
            name="extract_text_from_image",
            description="Extract text from an image using OCR",
            parameters={
                "image_path": {"type": "string", "description": "Path to the image file"}
            },
            category="vision"
        ))
        
        # Web Search Tools
        self.register_function(Function(
            name="search_web",
            description="Search the web using DuckDuckGo",
            parameters={
                "query": {"type": "string", "description": "Search query"},
                "num_results": {"type": "integer", "description": "Number of results to return", "default": 5}
            },
            category="search"
        ))
        
        self.register_function(Function(
            name="extract_content",
            description="Extract text content from a web page",
            parameters={
                "url": {"type": "string", "description": "URL of the web page"}
            },
            category="search"
        ))
        
        self.register_function(Function(
            name="search_and_summarize",
            description="Search web and summarize results automatically",
            parameters={
                "query": {"type": "string", "description": "Search query"},
                "num_results": {"type": "integer", "description": "Number of results", "default": 5},
                "extract_full_content": {"type": "boolean", "description": "Extract full page content", "default": False}
            },
            category="search"
        ))
        
        # Deep Research / Web Scraper Tools
        self.register_function(Function(
            name="browse_autonomously",
            description="Autonomously browse multiple related links using Playwright starting from a URL",
            parameters={
                "starting_url": {"type": "string", "description": "URL to start browsing from"},
                "max_depth": {"type": "integer", "description": "Maximum link depth to crawl", "default": 3},
                "max_pages": {"type": "integer", "description": "Maximum total pages to visit", "default": 10}
            },
            category="search"
        ))

        self.register_function(Function(
            name="explore_topic",
            description="Perform a deep research exploration on a topic, finding URLs dynamically",
            parameters={
                "topic": {"type": "string", "description": "Topic to deeply research"},
                "depth": {"type": "integer", "description": "Research depth / link-following depth", "default": 5},
                "max_pages": {"type": "integer", "description": "Maximum total pages to scrape", "default": 20}
            },
            category="search"
        ))

        self.register_function(Function(
            name="research_topic",
            description="Research a specific topic specifically with Playwright without following links deeply",
            parameters={
                "topic": {"type": "string", "description": "Topic to evaluate"},
                "depth": {"type": "integer", "description": "Level of detail required", "default": 2}
            },
            category="search"
        ))

        self.register_function(Function(
            name="scrape_entire_website",
            description="Crawl and scrape all internal pages of a specified base URL",
            parameters={
                "base_url": {"type": "string", "description": "Base URL of the website to scrape completely"},
                "max_pages": {"type": "integer", "description": "Max number of pages to extract", "default": 20}
            },
            category="search"
        ))
        
        # Document Processing Tools
        self.register_function(Function(
            name="read_pdf",
            description="Read and extract text from a PDF file",
            parameters={
                "file_path": {"type": "string", "description": "Path to the PDF file"}
            },
            category="document"
        ))
        
        self.register_function(Function(
            name="read_docx",
            description="Read and extract text from a DOCX file",
            parameters={
                "file_path": {"type": "string", "description": "Path to the DOCX file"}
            },
            category="document"
        ))
        
        self.register_function(Function(
            name="read_text",
            description="Read content from a plain text file",
            parameters={
                "file_path": {"type": "string", "description": "Path to the text file"}
            },
            category="document"
        ))
        
        self.register_function(Function(
            name="read_document",
            description="Read any document (auto-detects file type: PDF, DOCX, TXT)",
            parameters={
                "file_path": {"type": "string", "description": "Path to the document"},
                "store": {"type": "boolean", "description": "Store in memory", "default": True}
            },
            category="document"
        ))
        
        self.register_function(Function(
            name="search_documents",
            description="Search stored documents using semantic search",
            parameters={
                "query": {"type": "string", "description": "Search query"},
                "top_k": {"type": "integer", "description": "Number of results", "default": 5}
            },
            category="document"
        ))
        
        # Additional tools to reach 30+ (currently at 27, adding 3 more)
        self.register_function(Function(
            name="copy_file",
            description="Copy a file from source to destination",
            parameters={
                "source": {"type": "string", "description": "Source file path"},
                "destination": {"type": "string", "description": "Destination file path or directory"}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="delete_file",
            description="Delete a file at specified path",
            parameters={
                "path": {"type": "string", "description": "Path to file to delete"},
                "permanent": {"type": "boolean", "description": "Permanently delete (skip recycle bin)", "default": False}
            },
            category="automation"
        ))
        
        self.register_function(Function(
            name="capture_window",
            description="Capture screenshot of a specific window",
            parameters={
                "window_title": {"type": "string", "description": "Title of window to capture"}
            },
            category="automation"
        ))


# Example usage and testing
if __name__ == "__main__":
    # Initialize router
    router = RouterAgent()
    
    # Test queries
    test_queries = [
        "Write a Python function to sort a list",
        "What's 25 times 37?",
        "Look at this screenshot and tell me what you see",
        "Search for the latest news about AI",
        "Read the PDF file report.pdf",
        "Take a screenshot of my screen",
        "Hello, how are you today?",
        "First search for Python tutorials, then summarize the results"
    ]
    
    print("🧭 Router Agent Test\n")
    print("=" * 60)
    
    for query in test_queries:
        intent = router.classify_intent(query)
        agent = router.select_agent(intent)
        
        print(f"\nQuery: {query}")
        print(f"  Category: {intent.category}")
        print(f"  Confidence: {intent.confidence:.2f}")
        print(f"  Selected Agent: {agent}")
        print(f"  Requires Function: {intent.requires_function_call}")
        if intent.entities:
            print(f"  Entities: {', '.join(intent.entities[:3])}")
    
    print("\n" + "=" * 60)
    print("✅ Router Agent test complete")
