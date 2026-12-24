"""Parallel search and Ring-3-safe web research primitives.

The router deliberately separates official APIs, a local Rust search binary,
the Python search pool, and an offline SQLite cache.  GPU-free network I/O can
run concurrently while local model calls remain separately serialized.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import random
import shutil
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping, Optional, Sequence
from urllib.parse import urljoin, urlparse

import httpx

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    lane: str = ""
    intent: str = "general"


class ParallelSearchRouter:
    """Four-lane failover router with per-backend circuit breakers and SQLite cache."""

    BACKENDS = ("brave", "bing", "mojeek", "startpage", "duckduckgo", "yahoo", "wikipedia")

    def __init__(
        self,
        *,
        cache_db: Optional[Path] = None,
        rust_binary: Optional[str] = None,
        circuit_seconds: float = 300.0,
    ) -> None:
        self.cache_db = Path(cache_db) if cache_db else None
        self.rust_binary = rust_binary or shutil.which("free-search-mcp")
        self.circuit_seconds = circuit_seconds
        self._breaker_until: dict[str, float] = {}
        self._rr = 0
        self._backend_lock = asyncio.Lock()
        self._domain_locks: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(2))
        self._global_semaphore = asyncio.Semaphore(6)
        self._init_cache()

    def _init_cache(self) -> None:
        if self.cache_db is None:
            return
        self.cache_db.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.cache_db) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    query_hash TEXT PRIMARY KEY,
                    query TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )

    @staticmethod
    def normalize_query(query: str) -> str:
        return " ".join(str(query or "").lower().split())

    def _ttl(self, intent: str) -> float:
        return 900.0 if intent in {"news", "live"} else 86400.0

    def _cached(self, query: str, intent: str) -> Optional[list[SearchResult]]:
        if self.cache_db is None:
            return None
        key = hashlib.sha256(f"{self.normalize_query(query)}|{intent}".encode()).hexdigest()
        with sqlite3.connect(self.cache_db) as conn:
            row = conn.execute(
                "SELECT payload, expires_at FROM search_cache WHERE query_hash=?",
                (key,),
            ).fetchone()
        if not row or float(row[1]) < time.time():
            return None
        try:
            payload = json.loads(row[0])
        except json.JSONDecodeError:
            return None
        return [SearchResult(**item) for item in payload if isinstance(item, Mapping)]

    def _cache(self, query: str, intent: str, results: Sequence[SearchResult]) -> None:
        if self.cache_db is None:
            return
        key = hashlib.sha256(f"{self.normalize_query(query)}|{intent}".encode()).hexdigest()
        payload = json.dumps(
            [
                {
                    "title": item.title,
                    "url": item.url,
                    "snippet": item.snippet,
                    "lane": item.lane,
                    "intent": item.intent,
                }
                for item in results
            ]
        )
        with sqlite3.connect(self.cache_db) as conn:
            conn.execute(
                """
                INSERT INTO search_cache(query_hash, query, intent, payload, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(query_hash) DO UPDATE SET
                    payload=excluded.payload,
                    expires_at=excluded.expires_at
                """,
                (
                    key,
                    self.normalize_query(query),
                    intent,
                    payload,
                    time.time() + self._ttl(intent),
                ),
            )

    def _breaker_open(self, backend: str) -> bool:
        return time.time() < self._breaker_until.get(backend, 0.0)

    def trip_breaker(self, backend: str) -> None:
        self._breaker_until[backend] = time.time() + self.circuit_seconds

    async def _claim_backend(self, attempted: set[str]) -> Optional[str]:
        async with self._backend_lock:
            for offset in range(len(self.BACKENDS)):
                index = (self._rr + offset) % len(self.BACKENDS)
                backend = self.BACKENDS[index]
                if backend not in attempted and not self._breaker_open(backend):
                    self._rr = (index + 1) % len(self.BACKENDS)
                    return backend
        return None

    async def search_lane_a(self, query: str, intent: str) -> list[SearchResult]:
        if intent not in {"paper", "code", "docs"}:
            return []
        if intent == "paper":
            url = "https://export.arxiv.org/api/query"
            params = {"search_query": f'all:"{query}"', "start": 0, "max_results": 5}
        elif intent == "code":
            url = "https://api.github.com/search/repositories"
            params = {"q": query, "per_page": 5}
        else:
            url = "https://en.wikipedia.org/w/api.php"
            params = {"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 5}
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
        results: list[SearchResult] = []
        if intent == "paper":
            import xml.etree.ElementTree as ET

            root = ET.fromstring(response.text)
            ns = {"a": "http://www.w3.org/2005/Atom"}
            for entry in root.findall("a:entry", ns)[:5]:
                title = entry.findtext("a:title", "", ns).strip()
                link = entry.find("a:id", ns)
                if link is not None and link.text:
                    results.append(SearchResult(title, link.text.strip(), lane="official", intent=intent))
        elif intent == "code":
            data = response.json()
            for item in data.get("items", [])[:5]:
                results.append(
                    SearchResult(
                        str(item.get("full_name") or item.get("name") or ""),
                        str(item.get("html_url") or ""),
                        str(item.get("description") or ""),
                        "official",
                        intent,
                    )
                )
        else:
            data = response.json()
            for item in data.get("query", {}).get("search", [])[:5]:
                title = str(item.get("title") or "")
                results.append(SearchResult(title, f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}", lane="official", intent=intent))
        return results

    async def search_lane_c(self, query: str, intent: str, limit: int = 5) -> list[SearchResult]:
        try:
            from ddgs import DDGS
        except ImportError:
            return []

        def _run(backend: str) -> list[SearchResult]:
            rows = DDGS(timeout=8).text(query, backend=backend, max_results=limit)
            return [
                SearchResult(
                    str(row.get("title") or ""),
                    str(row.get("href") or ""),
                    str(row.get("body") or ""),
                    lane=f"ddgs:{backend}",
                    intent=intent,
                )
                for row in rows
                if str(row.get("href") or "").startswith(("http://", "https://"))
            ]

        attempted: set[str] = set()
        while len(attempted) < len(self.BACKENDS):
            backend = await self._claim_backend(attempted)
            if backend is None:
                break
            attempted.add(backend)
            try:
                rows = await asyncio.to_thread(_run, backend)
                return rows
            except Exception as exc:
                text = str(exc).lower()
                if "429" in text or "202" in text or "captcha" in text or "ratelimit" in text:
                    self.trip_breaker(backend)
                logger.warning("Search backend %s failed: %s", backend, exc)
        return []

    async def search(
        self,
        query: str,
        *,
        intent: str = "general",
        limit: int = 5,
    ) -> list[SearchResult]:
        query = str(query or "").strip()
        if not query:
            return []
        cached = self._cached(query, intent)
        if cached is not None:
            return cached[:limit]

        lane_results = await asyncio.gather(
            self.search_lane_a(query, intent),
            self.search_lane_c(query, intent, limit),
            return_exceptions=True,
        )
        results: list[SearchResult] = []
        for lane, outcome in zip(("official", "ddgs"), lane_results):
            if isinstance(outcome, BaseException):
                logger.warning("Search lane %s failed: %s", lane, outcome)
                continue
            results.extend(outcome)
        deduped: list[SearchResult] = []
        seen: set[str] = set()
        for item in results:
            if item.url not in seen:
                seen.add(item.url)
                deduped.append(item)
        deduped = deduped[:limit]
        self._cache(query, intent, deduped)
        return deduped

    async def fanout(
        self,
        subqueries: Iterable[tuple[str, str]],
        *,
        limit: int = 5,
    ) -> list[SearchResult]:
        tasks = [self.search(query, intent=intent, limit=limit) for query, intent in subqueries]
        batches = await asyncio.gather(*tasks, return_exceptions=True)
        results: list[SearchResult] = []
        seen: set[str] = set()
        for batch in batches:
            if isinstance(batch, BaseException):
                continue
            for item in batch:
                if item.url not in seen:
                    seen.add(item.url)
                    results.append(item)
        return results


@dataclass(frozen=True)
class FetchResult:
    url: str
    title: str
    text: str
    status: int
    fetched_at: str
    sha256: str
    quarantined: bool = False


class ParallelFetcher:
    """Bounded public-HTTP fetcher with SSRF protection and clean-text extraction."""

    def __init__(
        self,
        *,
        global_limit: int = 6,
        domain_limit: int = 2,
        timeout: float = 12.0,
    ) -> None:
        self._global = asyncio.Semaphore(global_limit)
        self._domain_locks: dict[str, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(domain_limit)
        )
        self.timeout = timeout

    @staticmethod
    def validate_public_url(url: str) -> Optional[str]:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme not in {"http", "https"}:
            return "only http/https URLs are allowed"
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return "missing hostname"
        if host in {"localhost", "127.0.0.1", "0.0.0.0"} or host.endswith(".localhost"):
            return "localhost is blocked"
        try:
            addresses = {ipaddress.ip_address(host)}
        except ValueError:
            try:
                import socket

                addresses = {
                    ipaddress.ip_address(str(item))
                    for item in socket.gethostbyname_ex(host)[2]
                }
            except (OSError, socket.gaierror, ValueError):
                return "hostname could not be resolved"
        if any(
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
            for address in addresses
        ):
            return "private, local, or reserved address is blocked"
        return None

    @staticmethod
    def _extract(text: str, url: str) -> tuple[str, str]:
        title = ""
        try:
            import trafilatura

            extracted = trafilatura.extract(
                text,
                url=url,
                include_comments=False,
                include_links=True,
                include_images=False,
                output_format="markdown",
            )
            metadata = trafilatura.extract_metadata(text, default_url=url)
            title = str(getattr(metadata, "title", "") or "")
            if extracted:
                return title, extracted
        except ImportError:
            pass
        from html.parser import HTMLParser

        class _TextParser(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.parts: list[str] = []

            def handle_data(self, data: str) -> None:
                if data.strip():
                    self.parts.append(data.strip())

        parser = _TextParser()
        parser.feed(text)
        clean = "\n".join(parser.parts)
        return title, clean

    async def fetch(self, url: str) -> Optional[FetchResult]:
        url = str(url or "").strip()
        delay = random.uniform(0.25, 0.70)
        await asyncio.sleep(delay)
        current_url = url
        response: Optional[httpx.Response] = None
        async with self._global:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                headers={"User-Agent": "JARVIS-ONE/1.1 research"},
            ) as client:
                for redirect_count in range(6):
                    if self.validate_public_url(current_url):
                        return None
                    host = (urlparse(current_url).hostname or "").lower()
                    async with self._domain_locks[host]:
                        response = await client.get(current_url)
                    if response.status_code not in {301, 302, 303, 307, 308}:
                        break
                    location = str(response.headers.get("location") or "").strip()
                    if not location or redirect_count == 5:
                        return None
                    current_url = urljoin(current_url, location)
                else:
                    return None
        if response is None:
            return None
        if response.status_code in {404, 410}:
            return None
        response.raise_for_status()
        title, text = self._extract(response.text, current_url)
        from jarvis_one.platform.injection_guard import sanitize_external_text

        sanitized = sanitize_external_text(text)
        sha = hashlib.sha256(sanitized.encode("utf-8")).hexdigest()
        quarantined = sanitized != text
        return FetchResult(
            url=current_url,
            title=title,
            text=sanitized,
            status=response.status_code,
            fetched_at=datetime.now(timezone.utc).isoformat(),
            sha256=sha,
            quarantined=quarantined,
        )

    async def fetch_many(self, urls: Sequence[str]) -> list[FetchResult]:
        tasks = [self.fetch(url) for url in urls]
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        return [item for item in outcomes if isinstance(item, FetchResult)]
