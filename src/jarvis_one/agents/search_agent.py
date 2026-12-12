"""
Search Agent for JARVIS
Provides web search and content extraction capabilities using DuckDuckGo and BeautifulSoup4.
"""

from typing import List, Optional, Dict, Any
from dataclasses import dataclass
import logging
try:
    from ddgs import DDGS
except ImportError:
    try:
        from duckduckgo_search import DDGS
    except ImportError:
        DDGS = None
from bs4 import BeautifulSoup
import requests
from urllib.parse import urlparse

try:
    from jarvis_one.core import config
except ImportError:
    config = None

try:
    from jarvis_one.ui.ui_feedback import get_ui_feedback
except ImportError:
    def get_ui_feedback():
        """Fallback UI feedback that does nothing."""
        class DummyUI:
            def web_search(self, *args, **kwargs):
                pass
        return DummyUI()


# Get logger (don't configure at module level)
logger = logging.getLogger(__name__)


@dataclass
class SearchResult:
    """Represents a single search result."""
    title: str
    url: str
    snippet: str
    content: Optional[str] = None


class SearchAgent:
    """
    Web search agent that can search the web, extract content, and summarize results.
    Uses DuckDuckGo for search and BeautifulSoup4 for content extraction.
    """
    
    def __init__(self, llm_agent=None, mock_mode: bool = False):
        """
        Initialize the Search Agent.
        
        Args:
            llm_agent: Optional LLMAgent instance for summarization (Thinker agent)
            mock_mode: If True, use mock responses for testing (no actual network calls)
        """
        self.llm_agent = llm_agent
        self.mock_mode = mock_mode
        
        # Load config with fallback defaults
        try:
            if config and hasattr(config, 'SEARCH'):
                search_config = config.SEARCH
                self.max_results = search_config.get("max_results", 5)
                self.timeout = search_config.get("timeout", 10)
                self.user_agent = search_config.get("user_agent", "JARVIS/1.0")
                self.max_content_length = search_config.get("max_content_length", 5000)
            else:
                raise AttributeError("Config not available")
        except (AttributeError, TypeError):
            # Fallback if SEARCH config doesn't exist
            self.max_results = 5
            self.timeout = 10
            self.user_agent = "JARVIS/1.0"
            self.max_content_length = 5000
        
        # Set default_num_results for compatibility
        self.default_num_results = self.max_results
        
        logger.info("Search Agent initialized")
    
    def search_web(self, query: str, num_results: Optional[int] = None) -> List[SearchResult]:
        """
        Search the web using DuckDuckGo.
        
        Args:
            query: Search query string
            num_results: Number of results to return (defaults to config value)
            
        Returns:
            List of SearchResult objects
            
        Raises:
            Exception: If search fails
        """
        if num_results is None:
            num_results = self.max_results
        
        logger.info(f"Searching web for: '{query}' (max {num_results} results)")
        
        # Mock mode for testing
        if self.mock_mode:
            logger.debug("Mock mode: returning mock search results")
            return [
                SearchResult(
                    title=f"Mock Result {i+1}",
                    url=f"https://example.com/mock{i+1}",
                    snippet=f"This is mock search result {i+1} for query: {query}"
                )
                for i in range(min(num_results, 3))
            ]
        
        # UI feedback
        ui = get_ui_feedback()
        
        try:
            # Use DuckDuckGo search
            results = []
            
            if DDGS is None:
                logger.warning("DDGS not available. Install with: pip install ddgs")
                # Fallback: use requests to scrape DuckDuckGo HTML directly
                return self._fallback_html_search(query, num_results)
            
            # Perform text search using DDGS with timeout
            ddgs = DDGS(timeout=20)
            search_results = list(ddgs.text(query, max_results=num_results))
            
            for result in search_results:
                search_result = SearchResult(
                    title=result.get("title", ""),
                    url=result.get("href", ""),
                    snippet=result.get("body", "")
                )
                results.append(search_result)
                logger.debug(f"Found: {search_result.title}")
            
            logger.info(f"Found {len(results)} results")
            
            # UI feedback for search results
            ui.web_search(query, len(results))
            
            return results
                
        except Exception as e:
            logger.error(f"DDGS search failed: {e}, trying HTML fallback...")
            try:
                return self._fallback_html_search(query, num_results)
            except Exception as e2:
                logger.error(f"Fallback search also failed: {e2}")
                raise Exception(f"Web search failed: {str(e)}")
    
    def _fallback_html_search(self, query: str, num_results: int = 5) -> List[SearchResult]:
        """Fallback search using requests + BeautifulSoup to scrape DuckDuckGo HTML."""
        results = []
        try:
            headers = {"User-Agent": self.user_agent}
            resp = requests.get(
                f"https://html.duckduckgo.com/html/?q={requests.utils.quote(query)}",
                headers=headers,
                timeout=self.timeout
            )
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            
            for result_div in soup.select(".result")[:num_results]:
                title_tag = result_div.select_one(".result__a")
                snippet_tag = result_div.select_one(".result__snippet")
                if title_tag:
                    results.append(SearchResult(
                        title=title_tag.get_text(strip=True),
                        url=title_tag.get("href", ""),
                        snippet=snippet_tag.get_text(strip=True) if snippet_tag else ""
                    ))
            logger.info(f"HTML fallback found {len(results)} results")
        except Exception as e:
            logger.error(f"HTML fallback search failed: {e}")
        return results
    
    def extract_content(self, url: str) -> str:
        """
        Extract text content from a web page using BeautifulSoup4.
        
        Args:
            url: URL of the web page to extract content from
            
        Returns:
            Extracted text content (cleaned and formatted)
            
        Raises:
            Exception: If content extraction fails
        """
        logger.info(f"Extracting content from: {url}")
        
        # Mock mode for testing
        if self.mock_mode:
            logger.debug("Mock mode: returning mock content")
            return f"Mock content extracted from {url}. This is a test content that would normally be scraped from the web page."
        
        try:
            # Validate URL
            parsed = urlparse(url)
            if not parsed.scheme or not parsed.netloc:
                raise ValueError(f"Invalid URL: {url}")
            
            # Set headers to mimic a browser
            headers = {
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "keep-alive",
            }
            
            # Fetch the page
            response = requests.get(url, headers=headers, timeout=self.timeout)
            response.raise_for_status()
            
            # Parse HTML
            soup = BeautifulSoup(response.content, 'html.parser')
            
            # Remove script and style elements
            for script in soup(["script", "style", "nav", "footer", "header"]):
                script.decompose()
            
            # Extract text from main content areas
            # Try to find main content first
            main_content = None
            for tag in ['article', 'main', 'div[class*="content"]', 'div[id*="content"]']:
                main_content = soup.find(tag)
                if main_content:
                    break
            
            # If no main content found, use body
            if not main_content:
                main_content = soup.find('body')
            
            if not main_content:
                raise Exception("Could not find content in page")
            
            # Get text and clean it
            text = main_content.get_text(separator='\n', strip=True)
            
            # Clean up whitespace
            lines = [line.strip() for line in text.split('\n') if line.strip()]
            text = '\n'.join(lines)
            
            # Limit content length
            if len(text) > self.max_content_length:
                text = text[:self.max_content_length] + "..."
                logger.info(f"Content truncated to {self.max_content_length} characters")
            
            logger.info(f"Extracted {len(text)} characters of content")
            return text
            
        except requests.Timeout:
            logger.error(f"Timeout while fetching {url}")
            raise Exception(f"Request timeout for {url}")
        except requests.RequestException as e:
            logger.error(f"Request failed for {url}: {e}")
            raise Exception(f"Failed to fetch content: {str(e)}")
        except Exception as e:
            logger.error(f"Content extraction failed: {e}")
            raise Exception(f"Content extraction failed: {str(e)}")
    
    def summarize_results(self, results: List[SearchResult], query: str) -> str:
        """
        Summarize search results using the Thinker agent.
        
        Args:
            results: List of SearchResult objects to summarize
            query: Original search query for context
            
        Returns:
            Summarized text combining information from all results
        """
        logger.info(f"Summarizing {len(results)} search results")
        
        if not results:
            return "No search results to summarize."
        
        # If no LLM agent provided, return basic summary
        if not self.llm_agent:
            logger.warning("No LLM agent provided, returning basic summary")
            return self._basic_summary(results, query)
        
        try:
            # Load Thinker agent for summarization
            self.llm_agent.load("thinker")
            
            # Prepare context from search results
            context = self._prepare_summary_context(results, query)
            
            # Create summarization prompt
            history = [
                {
                    "role": "system",
                    "content": "You are a helpful AI assistant that summarizes web search results concisely and accurately."
                },
                {
                    "role": "user",
                    "content": f"""Based on the following search results for the query "{query}", provide a comprehensive summary:

{context}

Please synthesize the key information from these sources into a clear, concise summary. Include relevant facts and cite sources when appropriate."""
                }
            ]
            
            # Generate summary
            summary = self.llm_agent.chat(history)
            
            logger.info("Summary generated successfully")
            return summary
            
        except Exception as e:
            logger.error(f"Summarization failed: {e}")
            # Fallback to basic summary
            return self._basic_summary(results, query)
    
    def search_and_summarize(self, query: str, num_results: Optional[int] = None, 
                            extract_full_content: bool = False) -> Dict[str, Any]:
        """
        Convenience method that searches, optionally extracts content, and summarizes.
        
        Args:
            query: Search query
            num_results: Number of results to retrieve
            extract_full_content: Whether to extract full content from pages
            
        Returns:
            Dictionary containing results, summary, and metadata
        """
        logger.info(f"Starting search and summarize for: '{query}'")
        
        try:
            # Perform search
            results = self.search_web(query, num_results)
            
            if not results:
                return {
                    "query": query,
                    "results": [],
                    "summary": "No results found for your query.",
                    "error": None
                }
            
            # Optionally extract full content from top results
            if extract_full_content:
                logger.info("Extracting full content from top results")
                for i, result in enumerate(results[:3]):  # Only extract from top 3
                    try:
                        result.content = self.extract_content(result.url)
                    except Exception as e:
                        logger.warning(f"Failed to extract content from {result.url}: {e}")
                        result.content = None
            
            # Generate summary
            summary = self.summarize_results(results, query)
            
            return {
                "query": query,
                "results": results,
                "summary": summary,
                "error": None
            }
            
        except Exception as e:
            logger.error(f"Search and summarize failed: {e}")
            return {
                "query": query,
                "results": [],
                "summary": "",
                "error": str(e)
            }
    
    def _prepare_summary_context(self, results: List[SearchResult], query: str) -> str:
        """
        Prepare context string from search results for summarization.
        
        Args:
            results: List of SearchResult objects
            query: Original search query
            
        Returns:
            Formatted context string
        """
        context_parts = []
        
        for i, result in enumerate(results, 1):
            context_parts.append(f"Source {i}: {result.title}")
            context_parts.append(f"URL: {result.url}")
            
            # Use full content if available, otherwise use snippet
            if result.content:
                # Limit content length for context
                content = result.content[:1000] + "..." if len(result.content) > 1000 else result.content
                context_parts.append(f"Content: {content}")
            else:
                context_parts.append(f"Snippet: {result.snippet}")
            
            context_parts.append("")  # Empty line between sources
        
        return "\n".join(context_parts)
    
    def _basic_summary(self, results: List[SearchResult], query: str) -> str:
        """
        Create a basic summary without using LLM.
        
        Args:
            results: List of SearchResult objects
            query: Original search query
            
        Returns:
            Basic formatted summary
        """
        summary_parts = [f"Search results for '{query}':\n"]
        
        for i, result in enumerate(results, 1):
            summary_parts.append(f"{i}. {result.title}")
            summary_parts.append(f"   {result.url}")
            summary_parts.append(f"   {result.snippet}\n")
        
        return "\n".join(summary_parts)

    # ==================== Alias Methods for Compatibility ====================
    
    def search(self, query: str, num_results: Optional[int] = None) -> List[SearchResult]:
        """Search the web (alias for search_web)."""
        return self.search_web(query, num_results)
    
    def get_status(self) -> Dict[str, Any]:
        """
        Get search agent status.
        
        Returns:
            Dictionary with status information
        """
        return {
            "web_search": "available",
            "content_extraction": "available",
            "llm_summarization": "available" if self.llm_agent else "not_connected",
            "default_results": self.default_num_results
        }
