"""
Knowledge Gap Trigger (IRONMAN+ Phase 3)
Detects when the local models lack information and autonomously triggers
web research using the local BrowserTools.
"""
from typing import Tuple
from jarvis_one.core.errors import get_logger
from jarvis_one.tools.builtin_tools.browser_tools import duckduckgo_search, fetch_url

logger = get_logger()

class KnowledgeGapTrigger:
    def __init__(self):
        self.trigger_phrases = [
            "i don't know", "i am not sure", "i don't have access to real-time",
            "my knowledge cutoff", "i cannot verify", "no information available"
        ]

    def check_for_gap(self, llm_response: str, original_prompt: str) -> Tuple[bool, str]:
        """
        If the response indicates missing knowledge, autonomously perform a web search.
        Returns (triggered: bool, new_context: str)
        """
        response_lower = llm_response.lower()
        
        # Heuristic check for knowledge gaps
        if any(phrase in response_lower for phrase in self.trigger_phrases):
            logger.info("[KnowledgeGap] Detected missing information. Triggering autonomous web research...")
            
            # Formulate a search query (simplified)
            # In a real setup, we'd ask the THINKER model to formulate the query.
            # For speed, we just use the original prompt.
            search_query = original_prompt[:100]  # truncate just in case
            
            try:
                search_results = duckduckgo_search(search_query, max_results=3)
                logger.info("[KnowledgeGap] Successfully retrieved web context.")
                
                context = (
                    "JARVIS Background Process: I noticed I didn't know the answer, "
                    "so I autonomously searched the web. Here is the real-time data I found:\n\n"
                    f"{search_results}"
                )
                return True, context
                
            except Exception as e:
                logger.error(f"[KnowledgeGap] Autonomous search failed: {e}")
                return False, ""
                
        return False, ""
