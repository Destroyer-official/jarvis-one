"""
Research Tools — IRONMAN+ Production Suite
4 production tools for autonomous research and information gathering.
"""
import json
import requests
from bs4 import BeautifulSoup
from urllib.parse import quote
from jarvis_one.tools.tool_registry import jarvis_tool, ToolSafety

HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}


@jarvis_tool(category="research", safety=ToolSafety.SAFE)
def web_research(query: str, depth: int = 3) -> str:
    """Perform deep web research: search + fetch top results + summarize.
    query: The research query
    depth: Number of pages to fetch and analyze (default 3)
    """
    try:
        # Step 1: Search DuckDuckGo
        search_url = f"https://html.duckduckgo.com/html/?q={quote(query)}"
        response = requests.get(search_url, headers=HEADERS, timeout=10)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')

        urls = []
        for result in soup.find_all('div', class_='result'):
            url_tag = result.find('a', class_='result__url')
            if url_tag and url_tag.get('href'):
                urls.append(url_tag['href'])
            if len(urls) >= depth:
                break

        if not urls:
            return f"No results found for: {query}"

        # Step 2: Fetch and extract from top pages
        research = [f"=== Research: {query} ===\n"]
        for i, url in enumerate(urls, 1):
            try:
                page = requests.get(url, headers=HEADERS, timeout=10)
                page.raise_for_status()
                page_soup = BeautifulSoup(page.text, 'html.parser')
                for tag in page_soup(["script", "style", "nav", "footer"]):
                    tag.extract()
                text = page_soup.get_text(separator='\n')
                clean = '\n'.join(line.strip() for line in text.splitlines() if line.strip())
                research.append(f"\n--- Source {i}: {url} ---")
                research.append(clean[:2000])
            except Exception:
                research.append(f"\n--- Source {i}: {url} (failed to fetch) ---")

        return "\n".join(research)
    except Exception as e:
        return f"Error performing research: {e}"


@jarvis_tool(category="research", safety=ToolSafety.SAFE)
def github_search(query: str, search_type: str = "repositories") -> str:
    """Search GitHub for repositories, code, or users.
    query: Search query
    search_type: Type of search: 'repositories', 'code', 'users'
    """
    try:
        url = f"https://api.github.com/search/{search_type}?q={quote(query)}&per_page=5"
        response = requests.get(url, headers={
            **HEADERS,
            'Accept': 'application/vnd.github.v3+json'
        }, timeout=10)
        response.raise_for_status()
        data = response.json()

        results = []
        if search_type == "repositories":
            for item in data.get('items', [])[:5]:
                results.append(
                    f"⭐ {item.get('full_name')} ({item.get('stargazers_count', 0)} stars)\n"
                    f"   {item.get('description', 'No description')[:100]}\n"
                    f"   URL: {item.get('html_url')}\n"
                    f"   Lang: {item.get('language', 'N/A')}"
                )
        elif search_type == "code":
            for item in data.get('items', [])[:5]:
                repo = item.get('repository', {}).get('full_name', 'unknown')
                results.append(f"📄 {repo}/{item.get('path', '')}\n   {item.get('html_url', '')}")
        elif search_type == "users":
            for item in data.get('items', [])[:5]:
                results.append(f"👤 {item.get('login')} — {item.get('html_url')}")

        return "\n\n".join(results) if results else "No results found."
    except Exception as e:
        return f"Error searching GitHub: {e}"


@jarvis_tool(category="research", safety=ToolSafety.SAFE)
def wikipedia_lookup(topic: str) -> str:
    """Look up a topic on Wikipedia and return the summary.
    topic: The topic to look up
    """
    try:
        url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(topic)}"
        response = requests.get(url, headers=HEADERS, timeout=10)
        if response.status_code == 200:
            data = response.json()
            title = data.get('title', topic)
            extract = data.get('extract', 'No summary available.')
            page_url = data.get('content_urls', {}).get('desktop', {}).get('page', '')
            return f"=== {title} ===\n{extract}\n\nSource: {page_url}"
        elif response.status_code == 404:
            return f"Wikipedia article not found for: {topic}"
        else:
            return f"Wikipedia API error: {response.status_code}"
    except Exception as e:
        return f"Error looking up Wikipedia: {e}"


@jarvis_tool(category="research", safety=ToolSafety.SAFE)
def fetch_github_readme(repo: str) -> str:
    """Fetch the README of a GitHub repository.
    repo: Repository in format 'owner/repo' (e.g. 'langchain-ai/langchain')
    """
    try:
        url = f"https://api.github.com/repos/{repo}/readme"
        response = requests.get(url, headers={
            **HEADERS,
            'Accept': 'application/vnd.github.v3.raw'
        }, timeout=10)
        if response.status_code == 200:
            content = response.text
            if len(content) > 5000:
                content = content[:5000] + "\n\n...[README truncated]..."
            return f"=== README: {repo} ===\n{content}"
        elif response.status_code == 404:
            return f"Repository '{repo}' not found or has no README."
        else:
            return f"GitHub API error: {response.status_code}"
    except Exception as e:
        return f"Error fetching README: {e}"
