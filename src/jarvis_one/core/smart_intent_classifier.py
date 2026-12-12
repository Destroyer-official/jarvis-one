"""
Smart Intent Classifier v2.0 — LLM-Powered Natural Language Understanding.

IRONMAN+ Upgrade: The classifier now actually USES the LLM for intent detection
instead of relying solely on regex patterns.

Architecture:
  1. FAST PATH (regex): Instant classification for clear, unambiguous commands
  2. SMART PATH (LLM): JSON-structured intent extraction for complex/ambiguous queries
  3. OFFLINE FALLBACK: If LLM is unavailable, fall back to regex-only mode

The LLM returns a structured JSON intent with:
  - category, action, parameters, confidence, tool_name, understood_as
"""

import re
import os
import json
from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Tuple

from jarvis_one.core.errors import get_logger

logger = get_logger()


@dataclass
class SmartIntent:
    """Represents a classified intent with full context understanding"""
    category: str
    action: str  # The specific action to take
    confidence: float
    parameters: Dict[str, Any]  # Extracted parameters
    requires_tool: bool
    tool_name: Optional[str]
    original_query: str
    understood_as: str  # Human-readable interpretation


# ─────────────────────────────────────────────
# LLM CLASSIFICATION PROMPT
# ─────────────────────────────────────────────
INTENT_CLASSIFICATION_PROMPT = """You are an intent classification engine for an AI assistant named JARVIS.
Given the user's query, classify the intent and extract parameters.

Respond ONLY with valid JSON (no markdown, no explanation) in this exact format:
{{
  "category": "automation|vision|search|coding|research|conversation|system",
  "action": "specific_action_name",
  "confidence": 0.0-1.0,
  "parameters": {{}},
  "requires_tool": true/false,
  "tool_name": "tool_name_or_null",
  "understood_as": "human readable interpretation"
}}

Category definitions:
- "automation": File operations (move, copy, delete, create folder), app control (open, close, launch), system control (volume, brightness)
- "vision": Image analysis, screenshot, visual tasks
- "search": Web search, information lookup
- "coding": Programming help, code generation, debugging
- "research": Deep research, technical investigation, papers
- "system": System status, settings, JARVIS control commands
- "conversation": General chat, questions, discussions

Tool name mappings:
- File move/copy/delete → "move_file" / "copy_file" / "delete_file"
- Create folder → "create_folder"
- Open/launch app → "launch_app"
- Close app → "close_app"
- Volume → "set_volume"
- Brightness → "set_brightness"
- Screenshot → "capture_screen"
- Image analysis → "analyze_image"
- Web search → "search_and_summarize"
- Deep research → "deep_research"

User query: {query}"""


class SmartIntentClassifier:
    """
    Intelligent intent classifier using dual-path classification:
      1. FAST PATH: Regex patterns for clear commands (instant, no API call)
      2. SMART PATH: LLM-based JSON extraction for complex/ambiguous queries
      3. OFFLINE FALLBACK: Regex-only when LLM is unavailable
    """

    def __init__(self, llm_agent=None):
        self.llm_agent = llm_agent
        self._init_action_patterns()
        self._classification_cache = {}  # Simple cache for repeated queries

    def _init_action_patterns(self):
        """Initialize comprehensive action patterns for fast-path classification."""

        # File operations
        self.file_patterns = {
            'move': [
                r'move\s+(.+?)\s+to\s+(.+)',
                r'transfer\s+(.+?)\s+to\s+(.+)',
                r'relocate\s+(.+?)\s+to\s+(.+)',
                r'put\s+(.+?)\s+in\s+(.+)',
                r'(.+?)\s+ko\s+(.+?)\s+me\s+move',  # Hindi-English mix
                r'shift\s+(.+?)\s+to\s+(.+)',
            ],
            'copy': [
                r'copy\s+(.+?)\s+to\s+(.+)',
                r'duplicate\s+(.+?)\s+(?:to|in)\s+(.+)',
                r'make\s+(?:a\s+)?copy\s+of\s+(.+?)\s+(?:to|in)\s+(.+)',
                r'backup\s+(.+?)\s+to\s+(.+)',
            ],
            'delete': [
                r'delete\s+(.+)',
                r'remove\s+(.+)',
                r'erase\s+(.+)',
                r'trash\s+(.+)',
                r'get\s+rid\s+of\s+(.+)',
            ],
            'create': [
                r'create\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+(.+)',
                r'make\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+(.+)',
                r'new\s+folder\s+(.+)',
            ],
            'open': [
                r'open\s+(.+)',
                r'launch\s+(.+)',
                r'start\s+(.+)',
                r'run\s+(.+)',
            ],
            'check': [
                r'check\s+(?:if\s+)?(.+?)\s+(?:exists?|is\s+there)',
                r'(?:is|does)\s+(.+?)\s+exist',
                r'find\s+(.+)',
                r'locate\s+(.+)',
                r'where\s+is\s+(.+)',
            ],
        }

        # Vision operations
        self.vision_patterns = [
            r'(?:look\s+at|see|view|analyze|check|examine|describe|what\'?s?\s+in)\s+(.+\.(?:png|jpg|jpeg|gif|bmp|webp|tiff))',
            r"(?:look\s+at|see|view|analyze|check|examine|describe|what'?s?\s+in)\s+[\"']?([A-Za-z]:[^\"']+\.(?:png|jpg|jpeg|gif|bmp|webp|tiff))[\"']?",
            r'(?:what|describe|tell\s+me\s+about)\s+(?:is\s+)?(?:in\s+)?(?:this\s+)?(?:image|picture|photo|screenshot)',
            r'(?:can\s+you\s+)?(?:see|look|check)\s+(?:this|the)\s+(?:image|picture|photo|screen)',
            r'analyze\s+(?:this\s+)?(?:image|picture|photo|screenshot)',
        ]

        # System control
        self.system_patterns = {
            'volume': [
                r'(?:set|change|adjust)\s+(?:the\s+)?volume\s+(?:to\s+)?(\d+)',
                r'volume\s+(?:to\s+)?(\d+)',
                r'(?:turn\s+)?(?:up|down|mute)\s+(?:the\s+)?(?:volume|sound)',
            ],
            'brightness': [
                r'(?:set|change|adjust)\s+(?:the\s+)?brightness\s+(?:to\s+)?(\d+)',
                r'brightness\s+(?:to\s+)?(\d+)',
                r'(?:make\s+)?(?:screen\s+)?(?:brighter|dimmer|darker)',
            ],
            'app_control': [
                r'(?:open|launch|start|run)\s+(.+)',
                r'(?:close|quit|exit|kill|stop)\s+(.+)',
            ],
        }

        # Search patterns
        self.search_patterns = [
            r'search\s+(?:for\s+)?(.+)',
            r'google\s+(.+)',
            r'look\s+up\s+(.+)',
        ]

    # ─────────────────────────────────────────────
    # MAIN CLASSIFICATION ENTRY POINT
    # ─────────────────────────────────────────────
    def classify(self, query: str, conversation_history: Optional[List[Dict]] = None) -> SmartIntent:
        """
        Classify user intent using dual-path classification:
          1. Try FAST PATH (regex) first for clear commands
          2. If no clear match → use SMART PATH (LLM) for ambiguous queries
          3. If LLM unavailable → fall back to keyword heuristics

        Args:
            query: User's input text
            conversation_history: Optional recent conversation for context

        Returns:
            SmartIntent with full action details
        """
        query_lower = query.lower().strip()

        # ── FAST PATH: Regex-based classification for unambiguous commands ──
        fast_result = self._fast_path_classify(query, query_lower)
        if fast_result and fast_result.confidence >= 0.85:
            logger.info(f"[Intent] Fast path: {fast_result.category}/{fast_result.action} (conf={fast_result.confidence})")
            return fast_result

        # ── SMART PATH: LLM-based classification for complex/ambiguous queries ──
        if self.llm_agent:
            llm_result = self._llm_classify(query, conversation_history)
            if llm_result and llm_result.confidence > 0.6:
                logger.info(f"[Intent] LLM path: {llm_result.category}/{llm_result.action} (conf={llm_result.confidence})")
                return llm_result

        # ── FALLBACK: Return fast path result if any, else default to conversation ──
        if fast_result:
            return fast_result

        return SmartIntent(
            category="conversation",
            action="chat",
            confidence=0.5,
            parameters={},
            requires_tool=False,
            tool_name=None,
            original_query=query,
            understood_as="General conversation or question"
        )

    # ─────────────────────────────────────────────
    # FAST PATH (Regex-Based)
    # ─────────────────────────────────────────────
    def _fast_path_classify(self, query: str, query_lower: str) -> Optional[SmartIntent]:
        """Try fast regex-based classification. Returns None if no clear match."""

        # 1. Check for file operations
        file_intent = self._check_file_operations(query, query_lower)
        if file_intent:
            return file_intent

        # 2. Check for vision operations
        vision_intent = self._check_vision_operations(query, query_lower)
        if vision_intent:
            return vision_intent

        # 3. Check for system control
        system_intent = self._check_system_operations(query, query_lower)
        if system_intent:
            return system_intent

        # 4. Check for search operations
        search_intent = self._check_search_operations(query, query_lower)
        if search_intent:
            return search_intent

        # 5. Check for coding requests
        coding_intent = self._check_coding_operations(query, query_lower)
        if coding_intent:
            return coding_intent

        return None

    # ─────────────────────────────────────────────
    # SMART PATH (LLM-Based)
    # ─────────────────────────────────────────────
    def _llm_classify(self, query: str, conversation_history: Optional[List[Dict]] = None) -> Optional[SmartIntent]:
        """
        Use LLM for intelligent intent classification.
        Sends a structured prompt and parses JSON response.
        """
        if not self.llm_agent:
            return None

        try:
            prompt = INTENT_CLASSIFICATION_PROMPT.format(query=query)
            messages = [{"role": "user", "content": prompt}]

            # Add recent conversation context if available
            if conversation_history and len(conversation_history) > 0:
                context = "\n".join([
                    f"{msg.get('role', 'user')}: {msg.get('content', '')[:100]}"
                    for msg in conversation_history[-3:]
                ])
                messages[0]["content"] += f"\n\nRecent conversation context:\n{context}"

            # Use silent chat to avoid printing to terminal
            if hasattr(self.llm_agent, 'chat_silent'):
                response = self.llm_agent.chat_silent(history=messages, use_smart_routing=False)
            elif hasattr(self.llm_agent, 'generate'):
                response = self.llm_agent.generate(prompt)
            else:
                return None

            if not response:
                return None

            # Parse JSON from response
            intent_data = self._parse_llm_json(response)
            if not intent_data:
                return None

            return SmartIntent(
                category=intent_data.get("category", "conversation"),
                action=intent_data.get("action", "chat"),
                confidence=float(intent_data.get("confidence", 0.7)),
                parameters=intent_data.get("parameters", {}),
                requires_tool=bool(intent_data.get("requires_tool", False)),
                tool_name=intent_data.get("tool_name"),
                original_query=query,
                understood_as=intent_data.get("understood_as", "LLM-classified intent")
            )

        except Exception as e:
            logger.warning(f"LLM intent classification failed: {e}")
            return None

    def _parse_llm_json(self, response: str) -> Optional[Dict[str, Any]]:
        """Parse JSON from LLM response, handling various formats."""
        response = response.strip()

        # Try direct JSON parse
        try:
            return json.loads(response)
        except json.JSONDecodeError:
            pass

        # Try extracting JSON from markdown code block
        json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', response, re.DOTALL)
        if json_match:
            try:
                return json.loads(json_match.group(1))
            except json.JSONDecodeError:
                pass

        # Try finding JSON object in text
        brace_match = re.search(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', response, re.DOTALL)
        if brace_match:
            try:
                return json.loads(brace_match.group(0))
            except json.JSONDecodeError:
                pass

        return None

    # ─────────────────────────────────────────────
    # REGEX PATTERN MATCHERS (Fast Path)
    # ─────────────────────────────────────────────
    def _check_file_operations(self, query: str, query_lower: str) -> Optional[SmartIntent]:
        """Check for file operation intents"""

        paths = self._extract_paths(query)

        for action, patterns in self.file_patterns.items():
            for pattern in patterns:
                match = re.search(pattern, query_lower, re.IGNORECASE)
                if match:
                    params = {}

                    if action in ['move', 'copy']:
                        if len(paths) >= 2:
                            params['source'] = paths[0]
                            params['destination'] = paths[1]
                        elif len(paths) == 1:
                            params['source'] = paths[0]
                            params['destination'] = self._infer_destination(query_lower)
                    elif action in ['delete', 'open', 'check']:
                        if paths:
                            params['path'] = paths[0]
                        elif match.groups():
                            params['path'] = match.group(1).strip()
                    elif action == 'create':
                        if match.groups():
                            raw_path = match.group(1).strip()
                            if not os.path.isabs(raw_path):
                                folder_name = re.sub(
                                    r'\b(on|in|at|to|the|my)\s+(desktop|documents|downloads|pictures|music|videos)\b',
                                    '', raw_path, flags=re.IGNORECASE
                                ).strip().rstrip(' .')
                                folder_name = re.sub(r'\s+(on|in|at|to)$', '', folder_name).strip()
                                if not folder_name:
                                    folder_name = raw_path.split()[0] if raw_path.split() else 'new_folder'
                                location = self._infer_destination(query_lower)
                                if location:
                                    params['path'] = os.path.join(location, folder_name)
                                else:
                                    params['path'] = os.path.join(os.path.expanduser('~/Desktop'), folder_name)
                            else:
                                params['path'] = raw_path

                    tool_map = {
                        'move': 'move_file',
                        'copy': 'copy_file',
                        'delete': 'delete_file',
                        'create': 'create_folder',
                        'open': 'launch_app',
                        'check': 'search_files',
                    }

                    return SmartIntent(
                        category="automation",
                        action=action,
                        confidence=0.9,
                        parameters=params,
                        requires_tool=True,
                        tool_name=tool_map.get(action),
                        original_query=query,
                        understood_as=f"{action.capitalize()} file/folder operation"
                    )

        return None

    def _check_vision_operations(self, query: str, query_lower: str) -> Optional[SmartIntent]:
        """Check for vision/image analysis intents"""

        paths = self._extract_paths(query)
        image_extensions = ['.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.tiff']
        image_paths = [p for p in paths if any(p.lower().endswith(ext) for ext in image_extensions)]

        for pattern in self.vision_patterns:
            match = re.search(pattern, query_lower, re.IGNORECASE)
            if match or image_paths:
                params = {}
                if image_paths:
                    params['image_path'] = image_paths[0]
                elif match and match.groups():
                    params['image_path'] = match.group(1).strip()

                return SmartIntent(
                    category="vision",
                    action="analyze_image",
                    confidence=0.95,
                    parameters=params,
                    requires_tool=True,
                    tool_name="analyze_image",
                    original_query=query,
                    understood_as="Analyze or describe an image"
                )

        if any(word in query_lower for word in ['screenshot', 'screen shot', 'capture screen', 'what\'s on screen', 'what is on screen']):
            return SmartIntent(
                category="vision",
                action="capture_screen",
                confidence=0.9,
                parameters={},
                requires_tool=True,
                tool_name="capture_screen",
                original_query=query,
                understood_as="Capture and analyze screen"
            )

        return None

    def _check_system_operations(self, query: str, query_lower: str) -> Optional[SmartIntent]:
        """Check for system control intents"""

        for pattern in self.system_patterns['volume']:
            match = re.search(pattern, query_lower)
            if match:
                level = None
                if match.groups():
                    try:
                        level = int(match.group(1))
                    except:
                        pass

                return SmartIntent(
                    category="automation",
                    action="set_volume",
                    confidence=0.9,
                    parameters={'level': level} if level else {},
                    requires_tool=True,
                    tool_name="set_volume",
                    original_query=query,
                    understood_as="Adjust system volume"
                )

        for pattern in self.system_patterns['brightness']:
            match = re.search(pattern, query_lower)
            if match:
                level = None
                if match.groups():
                    try:
                        level = int(match.group(1))
                    except:
                        pass

                return SmartIntent(
                    category="automation",
                    action="set_brightness",
                    confidence=0.9,
                    parameters={'level': level} if level else {},
                    requires_tool=True,
                    tool_name="set_brightness",
                    original_query=query,
                    understood_as="Adjust screen brightness"
                )

        for pattern in self.system_patterns['app_control']:
            match = re.search(pattern, query_lower)
            if match:
                app_name = match.group(1).strip() if match.groups() else ""
                action = "launch_app" if any(w in query_lower for w in ['open', 'launch', 'start', 'run']) else "close_app"

                return SmartIntent(
                    category="automation",
                    action=action,
                    confidence=0.85,
                    parameters={'app_name': app_name},
                    requires_tool=True,
                    tool_name=action,
                    original_query=query,
                    understood_as=f"{'Open' if action == 'launch_app' else 'Close'} application: {app_name}"
                )

        return None

    def _check_search_operations(self, query: str, query_lower: str) -> Optional[SmartIntent]:
        """Check for search intents"""

        for pattern in self.search_patterns:
            match = re.search(pattern, query_lower)
            if match:
                search_query = match.group(1).strip() if match.groups() else query

                return SmartIntent(
                    category="search",
                    action="search_web",
                    confidence=0.85,
                    parameters={'query': search_query},
                    requires_tool=True,
                    tool_name="search_and_summarize",
                    original_query=query,
                    understood_as=f"Search for: {search_query}"
                )

        return None

    def _check_coding_operations(self, query: str, query_lower: str) -> Optional[SmartIntent]:
        """Check for coding/programming intents"""

        coding_indicators = [
            'code', 'program', 'script', 'function', 'class', 'debug',
            'python', 'javascript', 'java', 'c++', 'html', 'css',
            'write', 'create', 'implement', 'fix', 'bug', 'error',
            'algorithm', 'data structure', 'api', 'database'
        ]

        if any(indicator in query_lower for indicator in coding_indicators):
            return SmartIntent(
                category="coding",
                action="code_assistance",
                confidence=0.8,
                parameters={'request': query},
                requires_tool=False,
                tool_name=None,
                original_query=query,
                understood_as="Programming/coding assistance request"
            )

        return None

    # ─────────────────────────────────────────────
    # UTILITY METHODS
    # ─────────────────────────────────────────────
    def _extract_paths(self, text: str) -> List[str]:
        """Extract file paths from text — handles Windows paths with spaces"""
        paths = []

        # Quoted paths (highest priority)
        quoted = re.findall(r'["\']([A-Za-z]:[^"\']+)["\']', text)
        paths.extend(quoted)

        # Unquoted Windows paths with file extensions
        unquoted = re.findall(r'([A-Za-z]:\\[^\s"\']*\.[a-zA-Z0-9]{2,4})', text)
        for p in unquoted:
            if p not in paths:
                paths.append(p)

        # Paths ending with backslash (directories)
        dirs = re.findall(r'([A-Za-z]:\\[^\s"\']+\\)', text)
        for p in dirs:
            if p not in paths:
                paths.append(p.rstrip('\\'))

        return paths

    def _infer_destination(self, query_lower: str) -> Optional[str]:
        """Infer destination folder from common keywords"""
        folder_map = {
            'desktop': os.path.expanduser('~/Desktop'),
            'documents': os.path.expanduser('~/Documents'),
            'downloads': os.path.expanduser('~/Downloads'),
            'pictures': os.path.expanduser('~/Pictures'),
            'music': os.path.expanduser('~/Music'),
            'videos': os.path.expanduser('~/Videos'),
        }

        for keyword, path in folder_map.items():
            if keyword in query_lower:
                return path

        return None
