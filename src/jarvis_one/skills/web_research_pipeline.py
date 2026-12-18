"""
Web Research Pipeline
Implements an autonomous pipeline that uses real web search and content
extraction to deeply research any topic.
"""

from typing import Dict, Any, List
import json
import time
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.core.errors import get_logger

logger = get_logger()

class WebResearchPipeline:
    def __init__(self, llm_agent: LLMAgent):
        self.llm = llm_agent
        self.max_depth = 2
        self._search_agent = None
        self._web_scraper = None

    def _get_search_agent(self):
        """Lazy-load the search agent to avoid circular imports."""
        if self._search_agent is None:
            try:
                from jarvis_one.agents.search_agent import SearchAgent
                self._search_agent = SearchAgent(llm_agent=self.llm)
            except Exception as e:
                logger.warning(f"Could not initialize SearchAgent: {e}")
        return self._search_agent

    def _get_web_scraper(self):
        """Lazy-load the web scraper."""
        if self._web_scraper is None:
            try:
                from jarvis_one.skills.web_scraper import WebScraper
                self._web_scraper = WebScraper(use_playwright=False)
            except Exception as e:
                logger.warning(f"Could not initialize WebScraper: {e}")
        return self._web_scraper

    def run_deep_research(self, topic: str, depth: int = 2) -> str:
        """
        Executes a deep web research loop with real search and scraping.
        """
        logger.info(f"Starting Web Research Pipeline on topic: {topic}")
        self.max_depth = depth
        
        synthesized_data = []
        
        # Step 1: Query Generation (fast direct search for depth=1; multi-query for depth>=2)
        if depth <= 1:
            queries = [topic]
            max_per_query = 3
        else:
            queries = self._generate_search_queries(topic)[: max(1, min(depth, 3))]
            max_per_query = 2
        logger.info(f"Generated {len(queries)} search queries.")

        for query in queries:
            # Step 2: Real Web Search
            logger.info(f"Executing search for: {query}")
            results = self._real_web_search(query)

            # Step 3: Content Extraction & Synthesis
            for result in results[:max_per_query]:
                url = result.get("url", "unknown")
                if depth <= 1:
                    # Fast mode: combine snippet + lightweight extract without extra per-URL LLM round-trip
                    content = (result.get("snippet") or "").strip() or self._extract_content(result)
                    title = result.get("title", "")
                    if content:
                        synthesized_data.append(f"Title: {title}\nSource [{url}]:\n{content[:1200]}")
                else:
                    content = self._extract_content(result)
                    if content:
                        summary = self._synthesize_content(query, content)
                        synthesized_data.append(f"Source [{url}]:\n{summary}")
                    
        # Final Step 4: Megasynthesis
        final_report = self._generate_final_report(topic, synthesized_data)
        logger.info("Deep Research Complete.")
        return final_report

    def _generate_search_queries(self, topic: str) -> List[str]:
        prompt = (
            f"I need to research the topic '{topic}'. "
            f"Provide exactly 3 highly specific Google search queries to gather "
            f"deep technical context. Separate them by newlines. No numbering."
        )
        
        try:
            response = self.llm.chat_silent(
                history=[{"role": "user", "content": prompt}], 
                use_smart_routing=True
            ).strip()
            
            queries = [q.strip() for q in response.split('\n') if q.strip()]
            return queries[:3]  # Cap at 3
        except Exception as e:
            logger.warning(f"Query generation failed: {e}. Using topic as single query.")
            return [topic]

    def _real_web_search(self, query: str) -> List[Dict[str, str]]:
        """Perform real web search using SearchAgent."""
        search_agent = self._get_search_agent()
        if not search_agent:
            logger.warning("Search agent unavailable for web research")
            return []
        
        try:
            results = search_agent.search_web(query, num_results=3)
            return [
                {"title": r.title, "url": r.url, "snippet": r.snippet}
                for r in results
            ]
        except Exception as e:
            logger.error(f"Web search failed for query '{query}': {e}")
            return []
    
    def _extract_content(self, result: Dict[str, str]) -> str:
        """Extract full page content from a search result URL."""
        url = result.get("url", "")
        snippet = result.get("snippet", "")
        
        if not url:
            return snippet
        
        # Try web scraper for full content
        scraper = self._get_web_scraper()
        if scraper:
            try:
                if hasattr(scraper, 'scrape_url'):
                    page_content = scraper.scrape_url(url)
                    if page_content and len(page_content) > len(snippet):
                        return page_content[:5000]  # Cap at 5000 chars
                elif hasattr(scraper, 'extract_content'):
                    page_content = scraper.extract_content(url)
                    if page_content and len(page_content) > len(snippet):
                        return page_content[:5000]
            except Exception as e:
                logger.warning(f"Content extraction failed for {url}: {e}")
        
        # Try SearchAgent's extract_content as fallback
        search_agent = self._get_search_agent()
        if search_agent:
            try:
                content = search_agent.extract_content(url)
                if content:
                    return content[:5000]
            except Exception as e:
                logger.warning(f"Fallback content extraction failed: {e}")
        
        # Last resort: return the snippet
        return snippet

    def _synthesize_content(self, query: str, raw_content: str) -> str:
        """Extract key points from the raw page."""
        prompt = (
            f"Extract the most critical, dense, factual intelligence from "
            f"this text regarding '{query}':\n\n{raw_content}"
        )
        try:
            return self.llm.chat_silent(
                history=[{"role": "user", "content": prompt}], 
                use_smart_routing=True
            ).strip()
        except Exception as e:
            logger.warning(f"Content synthesis failed: {e}")
            return raw_content[:500]

    def _generate_final_report(self, topic: str, gathered_data: List[str]) -> str:
        if not gathered_data:
            return f"No external data could be gathered on '{topic}'. Please check your internet connection."
        
        prompt = (
            f"You are a master intelligence analyst. Synthesize the following gathered "
            f"research fragments into a comprehensive, deeply technical definitive report "
            f"on the topic '{topic}'.\n\nData:\n" + "\n\n".join(gathered_data)
        )
        try:
            return self.llm.chat_silent(
                history=[{"role": "user", "content": prompt}], 
                use_smart_routing=True
            ).strip()
        except Exception as e:
            logger.error(f"Final report generation failed: {e}")
            return "\n\n".join(gathered_data)
