"""
Multi-Source Research Engine v1.0 — arXiv + GitHub + Web Integration.

IRONMAN+ Phase 3: Extends the research pipeline with academic paper search (arXiv)
and code repository search (GitHub) for deep technical research capabilities.

Sources:
  1. arXiv — Academic papers (search, download abstracts, key findings)
  2. GitHub — Code repositories (search repos, analyze READMEs, extract patterns)
  3. Web — General web search (existing WebResearchPipeline)
"""

import json
import os
import time
import re
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field

from jarvis_one.core.errors import get_logger, log_info, log_warning

logger = get_logger()


@dataclass
class ResearchSource:
    """A single research source result."""
    source_type: str     # "arxiv", "github", "web"
    title: str
    url: str
    summary: str
    relevance_score: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ResearchReport:
    """Complete research report from multi-source investigation."""
    query: str
    sources: List[ResearchSource] = field(default_factory=list)
    synthesis: str = ""
    key_findings: List[str] = field(default_factory=list)
    total_sources: int = 0
    research_time_seconds: float = 0.0


class ArxivResearcher:
    """Search and analyze academic papers from arXiv."""

    def __init__(self):
        self._arxiv = None
        try:
            import arxiv
            self._arxiv = arxiv
            logger.info("arXiv researcher initialized")
        except ImportError:
            logger.warning("arXiv package not installed. Academic paper search unavailable.")

    def search(self, query: str, max_results: int = 5) -> List[ResearchSource]:
        """Search arXiv for academic papers."""
        if not self._arxiv:
            return []

        results = []
        try:
            client = self._arxiv.Client()
            search = self._arxiv.Search(
                query=query,
                max_results=max_results,
                sort_by=self._arxiv.SortCriterion.Relevance
            )

            for paper in client.results(search):
                # Build summary from abstract
                abstract = paper.summary[:500] if paper.summary else ""
                authors = ", ".join([a.name for a in paper.authors[:3]])
                if len(paper.authors) > 3:
                    authors += f" et al. ({len(paper.authors)} authors)"

                results.append(ResearchSource(
                    source_type="arxiv",
                    title=paper.title,
                    url=paper.entry_id,
                    summary=abstract,
                    relevance_score=0.8,
                    metadata={
                        "authors": authors,
                        "published": str(paper.published.date()) if paper.published else "",
                        "updated": str(paper.updated.date()) if paper.updated else "",
                        "primary_category": paper.primary_category or "",
                        "categories": paper.categories or [],
                        "pdf_url": paper.pdf_url or "",
                    }
                ))

            logger.info(f"arXiv search for '{query[:50]}': {len(results)} results")

        except Exception as e:
            logger.warning(f"arXiv search failed: {e}")

        return results


class GitHubResearcher:
    """Search and analyze code repositories from GitHub."""

    def __init__(self):
        self._github = None
        self._token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GITHUB_PERSONAL_ACCESS_TOKEN")
        try:
            from github import Github
            if self._token:
                self._github = Github(self._token)
            else:
                self._github = Github()  # Unauthenticated (lower rate limits)
            logger.info("GitHub researcher initialized")
        except ImportError:
            logger.warning("PyGithub package not installed. GitHub repository search unavailable.")

    def search_repos(self, query: str, max_results: int = 5) -> List[ResearchSource]:
        """Search GitHub repositories."""
        if not self._github:
            return []

        results = []
        try:
            repos = self._github.search_repositories(
                query=query,
                sort="stars",
                order="desc"
            )

            for repo in list(repos[:max_results]):
                # Build summary
                description = repo.description or "No description"
                topics = repo.get_topics() if hasattr(repo, 'get_topics') else []

                results.append(ResearchSource(
                    source_type="github",
                    title=repo.full_name,
                    url=repo.html_url,
                    summary=description[:500],
                    relevance_score=0.7,
                    metadata={
                        "stars": repo.stargazers_count,
                        "forks": repo.forks_count,
                        "language": repo.language or "Unknown",
                        "topics": topics[:5] if topics else [],
                        "last_updated": str(repo.updated_at.date()) if repo.updated_at else "",
                        "open_issues": repo.open_issues_count,
                        "license": repo.license.name if repo.license else "Unknown",
                    }
                ))

            logger.info(f"GitHub search for '{query[:50]}': {len(results)} results")

        except Exception as e:
            logger.warning(f"GitHub search failed: {e}")

        return results

    def analyze_repo(self, repo_url: str) -> Optional[Dict[str, Any]]:
        """Analyze a GitHub repository's README and structure."""
        if not self._github:
            return None

        try:
            # Extract owner/repo from URL
            match = re.search(r'github\.com/([^/]+/[^/]+)', repo_url)
            if not match:
                return None

            repo = self._github.get_repo(match.group(1))

            # Get README
            readme_content = ""
            try:
                readme = repo.get_readme()
                readme_content = readme.decoded_content.decode('utf-8')[:3000]
            except:
                pass

            # Get file tree (top level)
            file_tree = []
            try:
                contents = repo.get_contents("")
                for item in contents[:20]:
                    file_tree.append({
                        "name": item.name,
                        "type": item.type,
                        "size": item.size
                    })
            except:
                pass

            return {
                "name": repo.full_name,
                "description": repo.description or "",
                "stars": repo.stargazers_count,
                "language": repo.language or "Unknown",
                "readme": readme_content[:2000],
                "file_tree": file_tree,
            }

        except Exception as e:
            logger.warning(f"GitHub repo analysis failed: {e}")
            return None


class MultiSourceResearcher:
    """
    Orchestrates research across multiple sources: arXiv, GitHub, and Web.
    
    Combines results with relevance scoring and LLM-powered synthesis.
    """

    def __init__(self, llm_agent=None, web_research_pipeline=None):
        self.llm_agent = llm_agent
        self.web_pipeline = web_research_pipeline

        self.arxiv = ArxivResearcher()
        self.github = GitHubResearcher()

        self._stats = {
            "total_researches": 0,
            "arxiv_searches": 0,
            "github_searches": 0,
            "web_searches": 0,
        }

    def research(self, query: str, sources: Optional[List[str]] = None,
                 max_results_per_source: int = 3) -> ResearchReport:
        """
        Conduct multi-source research on a topic.
        
        Args:
            query: Research query
            sources: Which sources to use (default: all available)
                     Options: ["arxiv", "github", "web"]
            max_results_per_source: Max results from each source
            
        Returns:
            Comprehensive ResearchReport with synthesis
        """
        start_time = time.time()
        sources = sources or ["arxiv", "github", "web"]
        all_results = []

        self._stats["total_researches"] += 1

        # 1. arXiv search
        if "arxiv" in sources:
            arxiv_results = self.arxiv.search(query, max_results=max_results_per_source)
            all_results.extend(arxiv_results)
            self._stats["arxiv_searches"] += 1

        # 2. GitHub search
        if "github" in sources:
            github_results = self.github.search_repos(query, max_results=max_results_per_source)
            all_results.extend(github_results)
            self._stats["github_searches"] += 1

        # 3. Web search (using existing pipeline)
        if "web" in sources and self.web_pipeline:
            try:
                web_result = self.web_pipeline.research(query)
                if web_result:
                    all_results.append(ResearchSource(
                        source_type="web",
                        title="Web Research Summary",
                        url="",
                        summary=web_result[:1000] if isinstance(web_result, str) else str(web_result)[:1000],
                        relevance_score=0.7,
                    ))
                    self._stats["web_searches"] += 1
            except Exception as e:
                logger.warning(f"Web research failed: {e}")

        # 4. Sort by relevance
        all_results.sort(key=lambda x: x.relevance_score, reverse=True)

        # 5. Synthesize findings
        synthesis = ""
        key_findings = []
        if all_results and self.llm_agent:
            synthesis, key_findings = self._synthesize(query, all_results)

        report = ResearchReport(
            query=query,
            sources=all_results,
            synthesis=synthesis,
            key_findings=key_findings,
            total_sources=len(all_results),
            research_time_seconds=time.time() - start_time,
        )

        logger.info(
            f"[Research] '{query[:50]}': {len(all_results)} sources, "
            f"{len(key_findings)} findings, {report.research_time_seconds:.1f}s"
        )

        return report

    def _synthesize(self, query: str, sources: List[ResearchSource]) -> tuple:
        """Use LLM to synthesize research findings."""
        if not self.llm_agent:
            return "", []

        # Build source summaries
        source_texts = []
        for i, source in enumerate(sources[:10], 1):
            meta = ""
            if source.metadata:
                if source.source_type == "arxiv":
                    meta = f" (Authors: {source.metadata.get('authors', '')}, Published: {source.metadata.get('published', '')})"
                elif source.source_type == "github":
                    meta = f" (Stars: {source.metadata.get('stars', 0)}, Language: {source.metadata.get('language', '')})"

            source_texts.append(
                f"[{source.source_type.upper()} {i}] {source.title}{meta}\n"
                f"  URL: {source.url}\n"
                f"  Summary: {source.summary[:300]}"
            )

        sources_str = "\n\n".join(source_texts)

        prompt = f"""Synthesize these research findings into a comprehensive summary.

RESEARCH QUERY: {query}

SOURCES:
{sources_str}

Provide:
1. A synthesis paragraph (2-3 sentences combining key insights)
2. A JSON array of key findings (3-5 bullet points)

Format your response as:
SYNTHESIS: [your synthesis paragraph]
FINDINGS: ["finding 1", "finding 2", "finding 3"]"""

        try:
            response = self.llm_agent.chat_silent(
                history=[{"role": "user", "content": prompt}],
                use_smart_routing=True
            )

            if not response:
                return "", []

            # Parse synthesis
            synthesis = ""
            findings = []

            synth_match = re.search(r'SYNTHESIS:\s*(.+?)(?=FINDINGS:|$)', response, re.DOTALL)
            if synth_match:
                synthesis = synth_match.group(1).strip()

            # Parse findings
            findings_match = re.search(r'FINDINGS:\s*\[(.+?)\]', response, re.DOTALL)
            if findings_match:
                try:
                    findings = json.loads(f"[{findings_match.group(1)}]")
                except:
                    # Simple split fallback
                    findings = [f.strip().strip('"').strip("'") for f in findings_match.group(1).split(",")]

            return synthesis, findings

        except Exception as e:
            logger.warning(f"Research synthesis failed: {e}")
            return "", []

    def get_stats(self) -> Dict[str, Any]:
        """Get research statistics."""
        return dict(self._stats)
