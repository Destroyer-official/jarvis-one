"""
Browser and Web Tools v2.0 — IRONMAN+ Production Suite
4 production-grade browser/web tools for autonomous web interaction.
"""
import requests
from bs4 import BeautifulSoup
from urllib.parse import quote, urljoin
from jarvis_one.tools.tool_registry import jarvis_tool, ToolSafety

HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}


@jarvis_tool(category="browser", safety=ToolSafety.SAFE)
def fetch_url(url: str, max_chars: int = 8000) -> str:
    """Fetch and extract text content from a URL.
    url: The URL to fetch
    max_chars: Maximum characters to return (default 8000)
    """
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.extract()
        text = soup.get_text(separator='\n')
        lines = (line.strip() for line in text.splitlines())
        text = '\n'.join(chunk for chunk in lines if chunk)
        if len(text) > max_chars:
            return text[:max_chars] + "\n\n...[Content truncated]..."
        return text
    except Exception as e:
        return f"Error fetching URL {url}: {e}"


@jarvis_tool(category="browser", safety=ToolSafety.SAFE)
def duckduckgo_search(query: str, max_results: int = 5) -> str:
    """Search the web using DuckDuckGo (no API key required).
    query: Search query
    max_results: Maximum number of results (default 5)
    """
    try:
        url = f"https://html.duckduckgo.com/html/?q={quote(query)}"
        response = requests.get(url, headers=HEADERS, timeout=10)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        results = []
        for idx, result in enumerate(soup.find_all('div', class_='result'), 1):
            if idx > max_results:
                break
            title_tag = result.find('a', class_='result__url')
            snippet_tag = result.find('a', class_='result__snippet')
            if title_tag and snippet_tag:
                results.append(
                    f"{idx}. {title_tag.get_text(strip=True)}\n"
                    f"   URL: {title_tag.get('href', '')}\n"
                    f"   {snippet_tag.get_text(strip=True)}"
                )
        return "\n\n".join(results) if results else "No results found."
    except Exception as e:
        return f"Error performing search: {e}"


@jarvis_tool(category="browser", safety=ToolSafety.SAFE)
def download_file(url: str, save_path: str) -> str:
    """Download a file from a URL and save it locally.
    url: URL of the file to download
    save_path: Local path to save the downloaded file
    """
    try:
        from pathlib import Path
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        response = requests.get(url, headers=HEADERS, timeout=60, stream=True)
        response.raise_for_status()
        total = 0
        with open(save_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
                total += len(chunk)
        return f"Downloaded {total:,} bytes to {save_path}"
    except Exception as e:
        return f"Error downloading {url}: {e}"


@jarvis_tool(category="browser", safety=ToolSafety.SAFE)
def extract_links(url: str, filter_pattern: str = "") -> str:
    """Extract all links from a webpage, optionally filtered by pattern.
    url: The URL to extract links from
    filter_pattern: Only return links containing this text (case-insensitive)
    """
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        links = []
        for a in soup.find_all('a', href=True):
            href = a['href']
            if not href.startswith(('http://', 'https://')):
                href = urljoin(url, href)
            text = a.get_text(strip=True)[:60]
            if filter_pattern and filter_pattern.lower() not in href.lower():
                continue
            links.append(f"{text}: {href}")
        result = "\n".join(links[:50])
        if len(links) > 50:
            result += f"\n\n... [{len(links) - 50} more links]"
        return result if links else "No links found."
    except Exception as e:
        return f"Error extracting links: {e}"
