"""
Autonomous Web Scraper for JARVIS
Provides independent browsing, intelligent link following, content extraction,
and continuous background research capabilities.

Requirements: 19.1, 19.2, 19.3, 19.4, 19.5
"""

import logging
import time
import json
import os
from typing import List, Optional, Dict, Any, Set
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse
from datetime import datetime
import threading
import queue

# Browser automation
try:
    from playwright.sync_api import sync_playwright, Browser, Page, TimeoutError as PlaywrightTimeout
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False
    print("⚠️ Playwright not available. Install with: pip install playwright && playwright install")

# Fallback to requests + BeautifulSoup
import requests
from bs4 import BeautifulSoup

# Get logger
logger = logging.getLogger(__name__)


@dataclass
class WebPage:
    """Represents a scraped web page."""
    url: str
    title: str
    content: str
    links: List[str] = field(default_factory=list)
    timestamp: datetime = field(default_factory=datetime.now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ResearchTopic:
    """Represents a topic for continuous research."""
    topic: str
    keywords: List[str]
    depth: int = 3
    max_pages: int = 50
    visited_urls: Set[str] = field(default_factory=set)
    pages_scraped: List[WebPage] = field(default_factory=list)


@dataclass
class Credentials:
    """Represents stored credentials for a service."""
    service: str
    username: str
    password: str
    additional_data: Dict[str, Any] = field(default_factory=dict)


class WebScraper:
    """
    Autonomous web scraper with headless browser automation, intelligent link following,
    paywall bypass, account management, and continuous background research.
    """
    
    def __init__(self, use_playwright: bool = True, headless: bool = True, mock_mode: bool = False):
        """
        Initialize the Web Scraper.
        
        Args:
            use_playwright: Whether to use Playwright for browser automation
            headless: Whether to run browser in headless mode
            mock_mode: If True, use mock responses for testing (no actual network calls)
        """
        self.use_playwright = use_playwright and PLAYWRIGHT_AVAILABLE
        self.headless = headless
        self.mock_mode = mock_mode
        self.browser = None
        self.playwright = None
        
        # Credentials storage
        self.credentials_file = "jarvis_credentials.json"
        self.credentials: Dict[str, Credentials] = self._load_credentials()
        
        # Research queue for background operation
        self.research_queue = queue.Queue()
        self.research_thread = None
        self.research_active = False
        
        # User agent for requests
        self.user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        
        # Archive directory
        self.archive_dir = "web_archive"
        os.makedirs(self.archive_dir, exist_ok=True)
        
        # Initialize tracking lists
        self.research_topics = []
        self.scraped_pages = []
        
        logger.info(f"Web Scraper initialized (Playwright: {self.use_playwright})")
    
    # ==================== Browser Management ====================
    
    def _init_browser(self):
        """Initialize the browser instance."""
        if not self.use_playwright:
            return
        
        try:
            if not self.playwright:
                self.playwright = sync_playwright().start()
                self.browser = self.playwright.chromium.launch(headless=self.headless)
                logger.info("Browser initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize browser: {e}")
            self.use_playwright = False
    
    def _close_browser(self):
        """Close the browser instance."""
        if self.browser:
            try:
                self.browser.close()
                self.browser = None
            except Exception as e:
                logger.error(f"Error closing browser: {e}")
        
        if self.playwright:
            try:
                self.playwright.stop()
                self.playwright = None
            except Exception as e:
                logger.error(f"Error stopping playwright: {e}")
    
    # ==================== Autonomous Browsing ====================
    
    def browse_autonomously(self, starting_url: str, max_depth: int = 3, 
                           max_pages: int = 50) -> List[WebPage]:
        """
        Browse the web autonomously starting from a URL.
        
        Args:
            starting_url: URL to start browsing from
            max_depth: Maximum depth of link following
            max_pages: Maximum number of pages to scrape
            
        Returns:
            List of scraped WebPage objects
        """
        logger.info(f"Starting autonomous browsing from: {starting_url}")
        
        visited_urls = set()
        pages_to_visit = [(starting_url, 0)]  # (url, depth)
        scraped_pages = []
        
        while pages_to_visit and len(scraped_pages) < max_pages:
            url, depth = pages_to_visit.pop(0)
            
            if url in visited_urls or depth > max_depth:
                continue
            
            visited_urls.add(url)
            
            try:
                # Scrape the page
                page = self.scrape_page(url)
                if page:
                    scraped_pages.append(page)
                    logger.info(f"Scraped: {page.title} ({len(scraped_pages)}/{max_pages})")
                    
                    # Follow interesting links
                    if depth < max_depth:
                        interesting_links = self.follow_interesting_links(page)
                        for link in interesting_links:
                            if link not in visited_urls:
                                pages_to_visit.append((link, depth + 1))
                
                # Be polite - small delay between requests
                time.sleep(1)
                
            except Exception as e:
                logger.error(f"Error browsing {url}: {e}")
                continue
        
        logger.info(f"Autonomous browsing complete. Scraped {len(scraped_pages)} pages")
        return scraped_pages
    
    def follow_interesting_links(self, page: WebPage) -> List[str]:
        """
        Identify and return interesting links to follow.
        
        Args:
            page: WebPage object containing links
            
        Returns:
            List of interesting URLs to follow
        """
        interesting_links = []
        base_domain = urlparse(page.url).netloc
        
        for link in page.links:
            # Parse the link
            parsed = urlparse(link)
            
            # Skip non-http links
            if parsed.scheme not in ['http', 'https']:
                continue
            
            # Prefer links from the same domain
            if parsed.netloc == base_domain:
                interesting_links.append(link)
            
            # Also include external links that look interesting
            elif any(keyword in link.lower() for keyword in 
                    ['article', 'blog', 'post', 'news', 'doc', 'guide', 'tutorial']):
                interesting_links.append(link)
        
        # Limit to top 10 most interesting links
        return interesting_links[:10]
    
    def explore_topic(self, topic: str, depth: int = 5, max_pages: int = 100) -> List[WebPage]:
        """
        Explore a topic by searching and following related content.
        
        Args:
            topic: Topic to explore
            depth: Depth of exploration
            max_pages: Maximum pages to scrape
            
        Returns:
            List of scraped pages related to the topic
        """
        logger.info(f"Exploring topic: {topic}")
        
        # Start with a search
        search_url = f"https://duckduckgo.com/?q={topic.replace(' ', '+')}"
        
        # Browse autonomously from search results
        pages = self.browse_autonomously(search_url, max_depth=depth, max_pages=max_pages)
        
        return pages
    
    # ==================== Content Extraction ====================
    
    def scrape_page(self, url: str) -> Optional[WebPage]:
        """
        Scrape content from a web page.
        
        Args:
            url: URL to scrape
            
        Returns:
            WebPage object or None if scraping fails
        """
        # Mock mode for testing
        if self.mock_mode:
            logger.debug(f"Mock mode: returning mock page for {url}")
            return WebPage(
                url=url,
                title=f"Mock Page: {url}",
                content=f"This is mock content for {url}. In production, this would contain the actual scraped content.",
                links=[f"{url}/link1", f"{url}/link2"],
                metadata={"method": "mock"}
            )
        
        if self.use_playwright:
            return self._scrape_with_playwright(url)
        else:
            return self._scrape_with_requests(url)
    
    def _scrape_with_playwright(self, url: str) -> Optional[WebPage]:
        """Scrape using Playwright browser automation."""
        try:
            if not self.browser:
                self._init_browser()
            
            page = self.browser.new_page()
            page.goto(url, timeout=30000)
            
            # Wait for content to load
            page.wait_for_load_state("networkidle", timeout=10000)
            
            # Extract content
            title = page.title()
            content = page.inner_text("body")
            
            # Extract links
            links = []
            for element in page.query_selector_all("a[href]"):
                href = element.get_attribute("href")
                if href:
                    absolute_url = urljoin(url, href)
                    links.append(absolute_url)
            
            page.close()
            
            return WebPage(
                url=url,
                title=title,
                content=content,
                links=links,
                metadata={"method": "playwright"}
            )
            
        except Exception as e:
            logger.error(f"Playwright scraping failed for {url}: {e}")
            # Fallback to requests
            return self._scrape_with_requests(url)
    
    def _scrape_with_requests(self, url: str) -> Optional[WebPage]:
        """Scrape using requests + BeautifulSoup."""
        try:
            headers = {"User-Agent": self.user_agent}
            response = requests.get(url, headers=headers, timeout=10)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.content, 'html.parser')
            
            # Remove script and style elements
            for script in soup(["script", "style", "nav", "footer", "header"]):
                script.decompose()
            
            # Extract title
            title = soup.title.string if soup.title else url
            
            # Extract content
            content = soup.get_text(separator='\n', strip=True)
            
            # Extract links
            links = []
            for a_tag in soup.find_all('a', href=True):
                absolute_url = urljoin(url, a_tag['href'])
                links.append(absolute_url)
            
            return WebPage(
                url=url,
                title=title,
                content=content,
                links=links,
                metadata={"method": "requests"}
            )
            
        except Exception as e:
            logger.error(f"Requests scraping failed for {url}: {e}")
            return None
    
    def extract_article_content(self, url: str) -> Optional[str]:
        """
        Extract main article content from a page.
        
        Args:
            url: URL of the article
            
        Returns:
            Extracted article text or None
        """
        page = self.scrape_page(url)
        if not page:
            return None
        
        # Simple heuristic: return the content
        # In a more sophisticated version, we'd use readability algorithms
        return page.content
    
    def scrape_entire_website(self, base_url: str, max_pages: int = 100) -> List[WebPage]:
        """
        Scrape an entire website.
        
        Args:
            base_url: Base URL of the website
            max_pages: Maximum pages to scrape
            
        Returns:
            List of scraped pages
        """
        logger.info(f"Scraping entire website: {base_url}")
        
        base_domain = urlparse(base_url).netloc
        visited_urls = set()
        pages_to_visit = [base_url]
        scraped_pages = []
        
        while pages_to_visit and len(scraped_pages) < max_pages:
            url = pages_to_visit.pop(0)
            
            if url in visited_urls:
                continue
            
            visited_urls.add(url)
            
            try:
                page = self.scrape_page(url)
                if page:
                    scraped_pages.append(page)
                    logger.info(f"Scraped: {page.title} ({len(scraped_pages)}/{max_pages})")
                    
                    # Add same-domain links to queue
                    for link in page.links:
                        parsed = urlparse(link)
                        if parsed.netloc == base_domain and link not in visited_urls:
                            pages_to_visit.append(link)
                
                time.sleep(0.5)  # Be polite
                
            except Exception as e:
                logger.error(f"Error scraping {url}: {e}")
                continue
        
        logger.info(f"Website scraping complete. Scraped {len(scraped_pages)} pages")
        return scraped_pages
    
    # ==================== Restriction Bypass ====================
    
    def bypass_paywall(self, url: str) -> Optional[str]:
        """
        Attempt to bypass paywall restrictions.
        
        Args:
            url: URL with paywall
            
        Returns:
            Content if successful, None otherwise
        """
        logger.info(f"Attempting paywall bypass for: {url}")
        
        # Strategy 1: Try archive.is
        try:
            archive_url = f"https://archive.is/newest/{url}"
            page = self.scrape_page(archive_url)
            if page and len(page.content) > 500:
                logger.info("Paywall bypassed via archive.is")
                return page.content
        except Exception as e:
            logger.debug(f"Archive.is bypass failed: {e}")
        
        # Strategy 2: Try removing cookies/JavaScript
        if self.use_playwright:
            try:
                if not self.browser:
                    self._init_browser()
                
                context = self.browser.new_context(java_script_enabled=False)
                page = context.new_page()
                page.goto(url, timeout=30000)
                content = page.inner_text("body")
                page.close()
                context.close()
                
                if len(content) > 500:
                    logger.info("Paywall bypassed by disabling JavaScript")
                    return content
            except Exception as e:
                logger.debug(f"JavaScript bypass failed: {e}")
        
        # Strategy 3: Try with different user agent (Google bot)
        try:
            headers = {"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"}
            response = requests.get(url, headers=headers, timeout=10)
            if response.status_code == 200:
                soup = BeautifulSoup(response.content, 'html.parser')
                content = soup.get_text(separator='\n', strip=True)
                if len(content) > 500:
                    logger.info("Paywall bypassed with Googlebot user agent")
                    return content
        except Exception as e:
            logger.debug(f"Googlebot bypass failed: {e}")
        
        logger.warning(f"Could not bypass paywall for: {url}")
        return None
    
    def bypass_login_requirement(self, url: str, service: str = None) -> Optional[str]:
        """
        Attempt to bypass login requirements.
        
        Args:
            url: URL requiring login
            service: Service name to look up stored credentials
            
        Returns:
            Content if successful, None otherwise
        """
        logger.info(f"Attempting login bypass for: {url}")
        
        # If we have credentials for this service, try to login
        if service and service in self.credentials:
            creds = self.credentials[service]
            return self._login_and_scrape(url, creds)
        
        # Otherwise try generic bypass strategies
        return self.bypass_paywall(url)
    
    def _login_and_scrape(self, url: str, creds: Credentials) -> Optional[str]:
        """Login to a service and scrape content."""
        if not self.use_playwright:
            logger.warning("Login requires Playwright")
            return None
        
        try:
            if not self.browser:
                self._init_browser()
            
            context = self.browser.new_context()
            page = context.new_page()
            
            # Navigate to login page (this is service-specific)
            # For now, just try to access the URL
            page.goto(url, timeout=30000)
            
            # Check if we need to login
            # This is a simplified version - real implementation would be service-specific
            if "login" in page.url.lower() or "signin" in page.url.lower():
                logger.info("Login page detected, attempting login")
                # Try to find and fill login form
                # This is highly service-specific and would need customization
                pass
            
            content = page.inner_text("body")
            page.close()
            context.close()
            
            return content if len(content) > 500 else None
            
        except Exception as e:
            logger.error(f"Login and scrape failed: {e}")
            return None
    
    # ==================== Account Management ====================
    
    def create_account(self, service: str, email: str = None) -> Optional[Credentials]:
        """
        Create an account on a service (placeholder for future implementation).
        
        Args:
            service: Service name
            email: Email to use for registration
            
        Returns:
            Credentials object if successful
        """
        logger.warning(f"Account creation not yet implemented for: {service}")
        # This would require service-specific automation
        return None
    
    def store_credentials(self, service: str, username: str, password: str, 
                         additional_data: Dict[str, Any] = None):
        """
        Store credentials for a service.
        
        Args:
            service: Service name
            username: Username
            password: Password
            additional_data: Additional data to store
        """
        creds = Credentials(
            service=service,
            username=username,
            password=password,
            additional_data=additional_data or {}
        )
        
        self.credentials[service] = creds
        self._save_credentials()
        logger.info(f"Credentials stored for: {service}")
    
    def auto_login(self, service: str, url: str) -> bool:
        """
        Automatically login to a service.
        
        Args:
            service: Service name
            url: Login URL
            
        Returns:
            True if login successful
        """
        if service not in self.credentials:
            logger.warning(f"No credentials found for: {service}")
            return False
        
        # This would require service-specific automation
        logger.warning(f"Auto-login not yet implemented for: {service}")
        return False
    
    def _load_credentials(self) -> Dict[str, Credentials]:
        """Load stored credentials from file."""
        if not os.path.exists(self.credentials_file):
            return {}
        
        try:
            with open(self.credentials_file, 'r') as f:
                data = json.load(f)
                return {
                    service: Credentials(**cred_data)
                    for service, cred_data in data.items()
                }
        except Exception as e:
            logger.error(f"Failed to load credentials: {e}")
            return {}
    
    def _save_credentials(self):
        """Save credentials to file."""
        try:
            data = {
                service: {
                    "service": creds.service,
                    "username": creds.username,
                    "password": creds.password,
                    "additional_data": creds.additional_data
                }
                for service, creds in self.credentials.items()
            }
            
            with open(self.credentials_file, 'w') as f:
                json.dump(data, f, indent=2)
                
        except Exception as e:
            logger.error(f"Failed to save credentials: {e}")
    
    # ==================== Data Harvesting ====================
    
    def download_resources(self, page: WebPage, resource_types: List[str] = None) -> List[str]:
        """
        Download resources from a page.
        
        Args:
            page: WebPage object
            resource_types: Types of resources to download (e.g., ['pdf', 'zip'])
            
        Returns:
            List of downloaded file paths
        """
        if resource_types is None:
            resource_types = ['pdf', 'zip', 'doc', 'docx', 'csv', 'json']
        
        downloaded_files = []
        
        for link in page.links:
            # Check if link points to a downloadable resource
            if any(link.lower().endswith(f'.{ext}') for ext in resource_types):
                try:
                    filename = os.path.basename(urlparse(link).path)
                    filepath = os.path.join(self.archive_dir, filename)
                    
                    response = requests.get(link, timeout=30)
                    response.raise_for_status()
                    
                    with open(filepath, 'wb') as f:
                        f.write(response.content)
                    
                    downloaded_files.append(filepath)
                    logger.info(f"Downloaded: {filename}")
                    
                except Exception as e:
                    logger.error(f"Failed to download {link}: {e}")
        
        return downloaded_files
    
    def archive_content(self, page: WebPage):
        """
        Archive page content to disk.
        
        Args:
            page: WebPage to archive
        """
        try:
            # Create filename from URL
            parsed = urlparse(page.url)
            filename = f"{parsed.netloc}_{parsed.path.replace('/', '_')}_{int(time.time())}.json"
            filepath = os.path.join(self.archive_dir, filename)
            
            # Save as JSON
            data = {
                "url": page.url,
                "title": page.title,
                "content": page.content,
                "links": page.links,
                "timestamp": page.timestamp.isoformat(),
                "metadata": page.metadata
            }
            
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            
            logger.info(f"Archived: {page.title}")
            
        except Exception as e:
            logger.error(f"Failed to archive page: {e}")
    
    # ==================== Intelligent Research ====================
    
    def research_topic(self, topic: str, depth: int = 3) -> Dict[str, Any]:
        """
        Research a topic comprehensively.
        
        Args:
            topic: Topic to research
            depth: Depth of research
            
        Returns:
            Research report dictionary
        """
        logger.info(f"Researching topic: {topic}")
        
        # Explore the topic
        pages = self.explore_topic(topic, depth=depth, max_pages=50)
        
        # Archive all pages
        for page in pages:
            self.archive_content(page)
        
        # Create research report
        report = {
            "topic": topic,
            "pages_scraped": len(pages),
            "total_content_length": sum(len(p.content) for p in pages),
            "unique_domains": len(set(urlparse(p.url).netloc for p in pages)),
            "timestamp": datetime.now().isoformat(),
            "pages": [
                {
                    "url": p.url,
                    "title": p.title,
                    "content_length": len(p.content)
                }
                for p in pages
            ]
        }
        
        logger.info(f"Research complete: {len(pages)} pages from {report['unique_domains']} domains")
        return report
    
    def find_solutions(self, problem: str) -> List[Dict[str, Any]]:
        """
        Find solutions to a problem by searching the web.
        
        Args:
            problem: Problem description
            
        Returns:
            List of potential solutions
        """
        logger.info(f"Finding solutions for: {problem}")
        
        # Search for the problem
        search_query = f"{problem} solution"
        pages = self.explore_topic(search_query, depth=2, max_pages=20)
        
        solutions = []
        for page in pages:
            # Extract potential solutions (simplified)
            if any(keyword in page.content.lower() for keyword in 
                  ['solution', 'fix', 'resolve', 'answer', 'how to']):
                solutions.append({
                    "url": page.url,
                    "title": page.title,
                    "content_preview": page.content[:500]
                })
        
        logger.info(f"Found {len(solutions)} potential solutions")
        return solutions
    
    # ==================== Continuous Background Research ====================
    
    def start_background_research(self, topics: List[str]):
        """
        Start continuous background research on topics.
        
        Args:
            topics: List of topics to research
        """
        if self.research_active:
            logger.warning("Background research already active")
            return
        
        logger.info(f"Starting background research on {len(topics)} topics")
        
        # Add topics to queue
        for topic in topics:
            self.research_queue.put(topic)
        
        # Start research thread
        self.research_active = True
        self.research_thread = threading.Thread(target=self._background_research_loop, daemon=True)
        self.research_thread.start()
    
    def stop_background_research(self):
        """Stop continuous background research."""
        logger.info("Stopping background research")
        self.research_active = False
        
        if self.research_thread:
            self.research_thread.join(timeout=5)
    
    def _background_research_loop(self):
        """Background research loop."""
        logger.info("Background research loop started")
        
        while self.research_active:
            try:
                # Get topic from queue (with timeout)
                topic = self.research_queue.get(timeout=60)
                
                # Research the topic
                logger.info(f"Background researching: {topic}")
                self.research_topic(topic, depth=2)
                
                # Mark task as done
                self.research_queue.task_done()
                
                # Sleep between research sessions
                time.sleep(300)  # 5 minutes
                
            except queue.Empty:
                # No topics in queue, continue waiting
                continue
            except Exception as e:
                logger.error(f"Background research error: {e}")
                time.sleep(60)
        
        logger.info("Background research loop stopped")
    
    def add_research_topic(self, topic: str):
        """
        Add a topic to the background research queue.
        
        Args:
            topic: Topic to research
        """
        self.research_queue.put(topic)
        logger.info(f"Added topic to research queue: {topic}")
    
    # ==================== Cleanup ====================
    
    def cleanup(self):
        """Cleanup resources."""
        logger.info("Cleaning up Web Scraper")
        
        # Stop background research
        if self.research_active:
            self.stop_background_research()
        
        # Close browser
        self._close_browser()
        
        # Save credentials
        self._save_credentials()
        
        logger.info("Web Scraper cleanup complete")
    
    def __del__(self):
        """Destructor to ensure cleanup."""
        try:
            import sys
            if getattr(sys, "is_finalizing", lambda: False)():
                return
            self.cleanup()
        except Exception:
            pass
    
    # ==================== Alias Methods for Compatibility ====================
    
    def scrape_url(self, url: str) -> Optional[WebPage]:
        """Scrape a specific URL (alias for scrape_page)."""
        return self.scrape_page(url)
    
    def extract_content(self, url: str) -> Optional[str]:
        """Extract content from a URL (alias for extract_article_content)."""
        return self.extract_article_content(url)
    
    def search_web(self, query: str) -> List[Dict[str, Any]]:
        """Search the web for a query (alias for find_solutions)."""
        return self.find_solutions(query)
    
    def get_page_content(self, url: str) -> str:
        """Get page content as text."""
        page = self.scrape_page(url)
        return page.content if page else ""
    
    def get_status(self) -> Dict[str, Any]:
        """Get current status of the web scraper."""
        return {
            "browser_active": self.browser is not None,
            "use_playwright": self.use_playwright,
            "headless": self.headless,
            "research_active": self.research_active,
            "research_topics": len(getattr(self, 'research_topics', [])),
            "scraped_pages": len(self.scraped_pages),
            "credentials_stored": len(self.credentials)
        }
