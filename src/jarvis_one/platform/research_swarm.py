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
import re
import shutil
import socket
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
    fetched_at: str = ""


class ParallelSearchRouter:
    """Four-lane failover router with per-backend circuit breakers and SQLite cache."""

    BACKENDS = ("auto", "duckduckgo", "yahoo", "startpage", "brave", "mojeek", "wikipedia")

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

    _STOPWORDS = frozenset(
        {
            "a", "about", "an", "and", "are", "as", "at", "be", "by", "can",
            "cite", "current", "date", "dates", "day", "days", "find", "for",
            "from", "give", "how", "in", "is", "last", "latest", "link", "links",
            "list", "me", "month", "months", "new", "news", "now", "of", "on",
            "or", "past", "please", "recent", "show", "source", "sources",
            "stories", "story", "tell", "that", "the", "these", "this", "those",
            "to", "today", "top", "update", "updates", "url", "urls", "week",
            "weeks", "what", "when", "where", "which", "who", "why", "with",
            "year", "years", "you",
        }
    )

    @classmethod
    def _extract_search_keywords(cls, query: str, max_terms: int = 6) -> str:
        tokens = re.findall(r"[A-Za-z0-9]+", str(query or ""))
        kept: list[str] = []
        seen: set[str] = set()
        for token in tokens:
            low = token.lower()
            if low in cls._STOPWORDS or token.isdigit():
                continue
            if low not in seen:
                seen.add(low)
                kept.append(token)
            if len(kept) >= max_terms:
                break
        return " ".join(kept) if kept else str(query or "").strip()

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
                    "fetched_at": item.fetched_at,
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
        if intent not in {"paper", "code", "docs", "news", "package", "live"}:
            return []
        if intent == "paper":
            url = "https://export.arxiv.org/api/query"
            params = {"search_query": f'all:"{query}"', "start": 0, "max_results": 5}
        elif intent == "code":
            url = "https://api.github.com/search/repositories"
            params = {"q": query, "per_page": 5}
        elif intent in {"news", "live"}:
            url = "https://hn.algolia.com/api/v1/search_by_date"
            clean_query = self._extract_search_keywords(query, max_terms=4)
            params = {"query": clean_query, "tags": "story", "hitsPerPage": 5}
        elif intent == "package":
            package = re.search(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", query)
            if package is None:
                return []
            url = f"https://pypi.org/pypi/{package.group(0)}/json"
            params = {}
        else:
            url = "https://en.wikipedia.org/w/api.php"
            params = {"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 5}
        req_headers = {
            "User-Agent": (
                "JARVIS-ONE/1.0 (local-research-assistant; "
                "+https://github.com/Destroyer-official/jarvis-one)"
            )
        }
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False, headers=req_headers) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
            if intent in {"news", "live"} and not response.json().get("hits"):
                terms = str(params.get("query") or "").split()
                if len(terms) > 2:
                    fallback_params = {
                        "query": " ".join(terms[:2]),
                        "tags": "story",
                        "hitsPerPage": 5,
                    }
                    response = await client.get(url, params=fallback_params)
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
        elif intent in {"news", "live"}:
            for item in response.json().get("hits", [])[:5]:
                title = str(item.get("title") or item.get("story_title") or "")
                href = str(item.get("url") or "")
                if not href:
                    object_id = str(item.get("objectID") or "")
                    href = f"https://news.ycombinator.com/item?id={object_id}" if object_id else ""
                if href:
                    results.append(
                        SearchResult(
                            title,
                            href,
                            str(item.get("story_text") or ""),
                            "official:hn",
                            intent,
                        )
                    )
        elif intent == "package":
            data = response.json()
            info = data.get("info") or {}
            name = str(info.get("name") or "")
            if name:
                results.append(
                    SearchResult(
                        name,
                        f"https://pypi.org/project/{name}/",
                        str(info.get("summary") or ""),
                        "official:pypi",
                        intent,
                    )
                )
        else:
            data = response.json()
            for item in data.get("query", {}).get("search", [])[:5]:
                title = str(item.get("title") or "")
                results.append(SearchResult(title, f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}", lane="official", intent=intent))
        return results

    async def search_lane_d(self, query: str, intent: str, limit: int = 5) -> list[SearchResult]:
        """Search cached, non-quarantined ingested sources through their FTS5 index."""
        if self.cache_db is None or not self.cache_db.is_file():
            return []
        tokens = re.findall(r"[A-Za-z0-9_]{2,}", query)
        if not tokens:
            return []
        match = " OR ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens[:12])
        cutoff = time.time() - self._ttl(intent)

        def _query() -> list[SearchResult]:
            try:
                with sqlite3.connect(self.cache_db) as conn:
                    rows = conn.execute(
                        """
                        SELECT c.source_url, c.title, c.content, c.fetched_at
                        FROM external_chunks_fts f
                        JOIN chunks c ON c.id = f.rowid
                        WHERE external_chunks_fts MATCH ? AND c.quarantined = 0
                        ORDER BY bm25(external_chunks_fts)
                        LIMIT ?
                        """,
                        (match, max(1, min(int(limit or 5), 20))),
                    ).fetchall()
            except sqlite3.OperationalError as exc:
                logger.debug("Offline FTS5 search unavailable: %s", exc)
                return []
            found = []
            for source_url, title, content, fetched_at in rows:
                try:
                    parsed_at = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00"))
                    if parsed_at.tzinfo is None:
                        parsed_at = parsed_at.replace(tzinfo=timezone.utc)
                    fetched_ts = parsed_at.timestamp()
                except (TypeError, ValueError, OverflowError):
                    continue
                if intent in {"news", "live"} and fetched_ts < cutoff:
                    continue
                found.append(
                    SearchResult(
                        str(title or ""),
                        str(source_url or ""),
                        str(content or "")[:600],
                        "offline:fts5",
                        intent,
                        str(fetched_at or ""),
                    )
                )
            return found

        return await asyncio.to_thread(_query)

    @staticmethod
    def _install_httpx_ddgs_client() -> bool:
        try:
            import ddgs.base as ddgs_base
        except ImportError:
            return False
        if getattr(ddgs_base.HttpClient, "__name__", "") == "_HttpxDdgsHttpClient":
            return False

        class _HttpxDdgsResponse:
            __slots__ = ("status_code", "content", "text")

            def __init__(self, resp: httpx.Response) -> None:
                self.status_code = resp.status_code
                self.content = resp.content
                self.text = resp.text

        class _HttpxDdgsInner:
            def __init__(
                self,
                proxy: Optional[str] = None,
                timeout: Optional[int] = 10,
                verify: bool | str = True,
            ) -> None:
                self.headers: dict[str, str] = {
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    )
                }
                self.cookies = httpx.Cookies()
                self.timeout = timeout or 10
                self.verify = verify
                self.proxy = proxy

            def headers_update(self, headers: Optional[Mapping[str, str]]) -> None:
                if headers:
                    self.headers.update(headers)

            def set_cookies(self, _url: str, cookies: object) -> None:
                if isinstance(cookies, Mapping):
                    for key, value in cookies.items():
                        self.cookies.set(str(key), str(value))

            def request(self, method: str, url: str, **kwargs: object) -> _HttpxDdgsResponse:
                req_headers = dict(self.headers)
                extra_headers = kwargs.pop("headers", None)
                if isinstance(extra_headers, Mapping):
                    req_headers.update({str(k): str(v) for k, v in extra_headers.items()})
                with httpx.Client(
                    timeout=self.timeout,
                    verify=self.verify,
                    proxy=self.proxy,
                    follow_redirects=True,
                    headers=req_headers,
                    cookies=self.cookies,
                ) as client:
                    return _HttpxDdgsResponse(client.request(method, url, **kwargs))  # type: ignore[arg-type]

        class _HttpxDdgsHttpClient:
            def __init__(
                self,
                proxy: Optional[str] = None,
                timeout: Optional[int] = 10,
                *,
                verify: bool | str = True,
            ) -> None:
                self.client = _HttpxDdgsInner(proxy=proxy, timeout=timeout, verify=verify)

            def request(self, *args: object, **kwargs: object) -> _HttpxDdgsResponse:
                return self.client.request(*args, **kwargs)  # type: ignore[arg-type]

            def get(self, url: str, *args: object, **kwargs: object) -> _HttpxDdgsResponse:
                return self.request("GET", url, *args, **kwargs)

            def post(self, url: str, *args: object, **kwargs: object) -> _HttpxDdgsResponse:
                return self.request("POST", url, *args, **kwargs)

        ddgs_base.HttpClient = _HttpxDdgsHttpClient  # type: ignore[misc]
        return True

    async def search_lane_c(self, query: str, intent: str, limit: int = 5) -> list[SearchResult]:
        try:
            from ddgs import DDGS
        except ImportError:
            return []

        search_query = (
            self._extract_search_keywords(query, max_terms=6)
            if len(query.split()) > 8
            else query
        )

        def _run(backend: str) -> list[SearchResult]:
            rows = DDGS(timeout=5).text(search_query, backend=backend, max_results=limit)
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
        t_lane_start = time.monotonic()
        while len(attempted) < len(self.BACKENDS) and (time.monotonic() - t_lane_start) < 20.0:
            backend = await self._claim_backend(attempted)
            if backend is None:
                break
            attempted.add(backend)
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(_run, backend), timeout=7.0)
                if rows:
                    return rows
                self.trip_breaker(backend)
                await asyncio.sleep(0.2)
            except Exception as exc:
                text = str(exc).lower()
                if ("dnserror" in text or "error resolving dns" in text or "query refused" in text) and self._install_httpx_ddgs_client():
                    try:
                        rows = await asyncio.wait_for(asyncio.to_thread(_run, backend), timeout=7.0)
                        if rows:
                            return rows
                    except Exception as retry_exc:
                        exc = retry_exc
                        text = str(exc).lower()
                if any(
                    tok in text
                    for tok in ("429", "202", "captcha", "ratelimit", "500", "502", "503", "inkapi", "server error", "timeout", "timed out")
                ):
                    self.trip_breaker(backend)
                logger.warning("Search backend %s failed: %s", backend, exc)
                await asyncio.sleep(0.2)
        return await self._http_fallback_search(search_query, intent, limit)

    async def _http_fallback_search(self, query: str, intent: str, limit: int = 5) -> list[SearchResult]:
        """Resilient non-DDGS HTTP fallback (Bing RSS / DuckDuckGo Lite) on 429/empty hits."""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        }
        results: list[SearchResult] = []
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False, headers=headers) as client:
                resp = await client.get("https://www.bing.com/search", params={"q": query, "format": "rss"})
                if resp.status_code == 200 and "<item>" in resp.text:
                    import xml.etree.ElementTree as ET

                    root = ET.fromstring(resp.text)
                    for item in root.findall(".//item")[:limit]:
                        title = str(item.findtext("title") or "").strip()
                        link = str(item.findtext("link") or "").strip()
                        desc = str(item.findtext("description") or "").strip()
                        if link.startswith(("http://", "https://")):
                            results.append(SearchResult(title, link, desc[:220], lane="http_fallback:bing_rss", intent=intent))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bing RSS fallback failed: %s", exc)
        return results[:limit]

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

        search_query = (
            self._extract_search_keywords(query, max_terms=6)
            if len(query.split()) > 7
            else query
        )
        lane_results = await asyncio.gather(
            self.search_lane_a(search_query, intent),
            self.search_lane_b(search_query, intent, limit),
            self.search_lane_c(search_query, intent, limit),
            self.search_lane_d(search_query, intent, limit),
            return_exceptions=True,
        )
        results: list[SearchResult] = []
        for lane, outcome in zip(("official", "rust", "ddgs", "offline"), lane_results):
            if isinstance(outcome, BaseException):
                logger.warning("Search lane %s failed: %s", lane, outcome)
                continue
            results.extend(outcome)
        if not results:
            try:
                fb = await self._http_fallback_search(search_query, intent, limit)
                results.extend(fb)
            except Exception as exc:  # noqa: BLE001
                logger.warning("HTTP fallback search failed: %s", exc)
        if not results and intent != "general":
            try:
                results.extend(await self.search_lane_a(search_query, "general"))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Fallback general official lane failed: %s", exc)
        deduped: list[SearchResult] = []
        seen: set[str] = set()
        for item in results:
            if item.url not in seen:
                seen.add(item.url)
                deduped.append(item)
        deduped = deduped[:limit]
        self._cache(query, intent, deduped)
        return deduped

    async def search_lane_b(
        self, query: str, intent: str, limit: int = 5
    ) -> list[SearchResult]:
        """Call an installed Rust MCP search server using its advertised tool schema."""
        if not self.rust_binary:
            return []
        proc = None

        async def _read_response(request_id: int) -> dict[str, object]:
            if proc is None or proc.stdout is None:
                raise RuntimeError("free-search-mcp stdout is unavailable")
            while True:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=8.0)
                if not line:
                    raise RuntimeError("free-search-mcp exited before replying")
                message = json.loads(line.decode("utf-8"))
                if message.get("id") == request_id:
                    if message.get("error"):
                        raise RuntimeError(f"free-search-mcp RPC error: {message['error']}")
                    result = message.get("result")
                    return result if isinstance(result, dict) else {}

        async def _request(request_id: int, method: str, params: dict[str, object]) -> dict[str, object]:
            if proc is None or proc.stdin is None:
                raise RuntimeError("free-search-mcp stdin is unavailable")
            request = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
            proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
            await proc.stdin.drain()
            return await _read_response(request_id)

        try:
            proc = await asyncio.create_subprocess_exec(
                self.rust_binary,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await _request(
                1,
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "jarvis-one", "version": "0.1.0"},
                },
            )
            if proc.stdin is None:
                raise RuntimeError("free-search-mcp stdin is unavailable")
            proc.stdin.write(
                (json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode("utf-8")
            )
            await proc.stdin.drain()
            listing = await _request(2, "tools/list", {})
            tools = listing.get("tools")
            search_tool = next(
                (
                    item for item in tools if isinstance(item, dict)
                    and "search" in str(item.get("name") or "").casefold()
                ),
                None,
            ) if isinstance(tools, list) else None
            if search_tool is None:
                raise RuntimeError("free-search-mcp advertises no search tool")
            schema = search_tool.get("inputSchema")
            properties = schema.get("properties") if isinstance(schema, dict) else {}
            properties = properties if isinstance(properties, dict) else {}
            query_key = next(
                (key for key in ("query", "q", "search_query", "query_text") if key in properties),
                None,
            )
            if query_key is None:
                raise RuntimeError("free-search-mcp search tool has no supported query field")
            arguments: dict[str, object] = {query_key: query}
            for key in ("limit", "max_results", "num_results"):
                if key in properties:
                    arguments[key] = max(1, min(int(limit or 5), 10))
            called = await _request(
                3,
                "tools/call",
                {"name": str(search_tool.get("name")), "arguments": arguments},
            )
            if called.get("isError"):
                raise RuntimeError(f"free-search-mcp tool failed: {called.get('content')}")
            payload: object = called.get("structuredContent")
            if payload is None:
                content = called.get("content")
                if isinstance(content, list):
                    for item in content:
                        if isinstance(item, dict) and isinstance(item.get("text"), str):
                            try:
                                payload = json.loads(item["text"])
                                break
                            except json.JSONDecodeError:
                                continue
            if isinstance(payload, dict):
                payload = payload.get("results") or payload.get("items") or payload.get("hits") or []
            if not isinstance(payload, list):
                return []
            results: list[SearchResult] = []
            for item in payload[:max(1, min(int(limit or 5), 10))]:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or item.get("href") or "")
                if url.startswith(("http://", "https://")):
                    results.append(
                        SearchResult(
                            str(item.get("title") or ""),
                            url,
                            str(item.get("snippet") or item.get("description") or item.get("body") or ""),
                            "rust:free-search-mcp",
                            intent,
                        )
                    )
            return results
        except (OSError, RuntimeError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
            logger.warning("Rust search lane failed: %s", exc)
            return []
        finally:
            if proc is not None and proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()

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
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:
            return "invalid URL port"
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return "missing hostname"
        if host in {"localhost", "127.0.0.1", "0.0.0.0"} or host.endswith(".localhost"):
            return "localhost is blocked"
        try:
            addresses = {ipaddress.ip_address(host)}
        except ValueError:
            try:
                addresses = {
                    ipaddress.ip_address(info[4][0].split("%", 1)[0])
                    for info in socket.getaddrinfo(
                        host,
                        port,
                        type=socket.SOCK_STREAM,
                    )
                }
            except (OSError, ValueError):
                return "hostname could not be resolved"
        if not addresses:
            return "hostname resolved to no addresses"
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
            import rtrafilatura as _rtraf  # type: ignore[import-not-found]

            extracted = _rtraf.extract(text)
            if extracted:
                return title, str(extracted)
        except Exception:  # noqa: BLE001
            pass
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
        title, text = await asyncio.to_thread(self._extract, response.text, current_url)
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


def arex_verify_and_distill(
    query: str,
    fetched: Sequence[FetchResult],
    *,
    max_claims: int = 5,
) -> dict[str, Any]:
    """AREX cross-source verification & distillation over fetched live pages."""
    q_terms = {t for t in re.findall(r"[a-z0-9]{3,}", str(query or "").casefold())}
    valid = [f for f in fetched if getattr(f, "text", "") and not getattr(f, "quarantined", False)]
    sources = [
        {
            "url": getattr(f, "url", ""),
            "title": getattr(f, "title", ""),
            "fetched_at": getattr(f, "fetched_at", ""),
            "sha256": getattr(f, "sha256", ""),
        }
        for f in valid
    ]
    if not valid:
        return {"verified": False, "confidence": 0.0, "source_count": 0, "claims": [], "sources": []}

    # Score sentences across independent sources by query overlap and cross-source corroboration
    claim_candidates: list[tuple[float, str, list[str]]] = []
    for item in valid:
        for sent in re.split(r"(?<=[.!?])\s+", item.text[:3500]):
            s = " ".join(sent.split())
            if len(s) < 40 or len(s) > 320:
                continue
            s_terms = set(re.findall(r"[a-z0-9]{3,}", s.casefold()))
            q_overlap = len(q_terms & s_terms)
            if q_terms and q_overlap == 0:
                continue
            corroborating = [
                other.url for other in valid
                if other.url != item.url and len(s_terms & set(re.findall(r"[a-z0-9]{3,}", other.text[:3500].casefold()))) >= 3
            ]
            score = q_overlap + 1.5 * len(corroborating)
            claim_candidates.append((score, s, [item.url, *corroborating]))

    claim_candidates.sort(key=lambda x: x[0], reverse=True)
    claims: list[dict[str, Any]] = []
    seen_txt: set[str] = set()
    for score, s, urls in claim_candidates:
        norm = s[:80].casefold()
        if norm in seen_txt:
            continue
        seen_txt.add(norm)
        claims.append({"text": s, "score": round(score, 2), "citations": list(dict.fromkeys(urls))})
        if len(claims) >= max_claims:
            break

    corroborated = sum(1 for c in claims if len(c["citations"]) >= 2)
    confidence = min(1.0, round(0.35 * min(len(valid), 2) + 0.15 * corroborated, 3))
    return {
        "verified": len(valid) >= 1 and bool(claims),
        "confidence": confidence,
        "source_count": len(valid),
        "claims": claims,
        "sources": sources,
    }
