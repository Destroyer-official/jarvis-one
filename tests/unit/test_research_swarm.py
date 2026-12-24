import asyncio
import socket
import sys
import types
from pathlib import Path

import pytest

from jarvis_one.platform.knowledge_ingestor import KnowledgeIngestor
from jarvis_one.platform.research_swarm import (
    ParallelFetcher,
    ParallelSearchRouter,
    SearchResult,
)


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/win.ini",
        "http://localhost/",
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
    ],
)
def test_fetcher_rejects_ssrf_urls(url: str) -> None:
    assert ParallelFetcher.validate_public_url(url) is not None


def test_fetcher_rejects_hostname_resolving_to_private_ipv6(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve_private(_host: str, port: int, **_kwargs: object) -> list[tuple[object, ...]]:
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::1", port, 0, 0))
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve_private)

    assert ParallelFetcher.validate_public_url("https://rebound.example/path") == (
        "private, local, or reserved address is blocked"
    )


def test_search_cache_round_trip(tmp_path: Path) -> None:
    router = ParallelSearchRouter(cache_db=tmp_path / "external_sources.sqlite")
    result = SearchResult(
        title="WAL",
        url="https://example.com/wal",
        snippet="WAL details",
        lane="ddgs:test",
        intent="docs",
    )
    router._cache("  SQLite   WAL ", "docs", [result])

    cached = router._cached("sqlite wal", "docs")

    assert cached is not None
    assert cached[0].url == "https://example.com/wal"


def test_circuit_breaker_is_per_backend() -> None:
    router = ParallelSearchRouter(circuit_seconds=300)

    router.trip_breaker("duckduckgo")

    assert router._breaker_open("duckduckgo") is True
    assert router._breaker_open("brave") is False


def test_fetcher_revalidates_redirect_destinations(monkeypatch: pytest.MonkeyPatch) -> None:
    requested_urls: list[str] = []

    class RedirectResponse:
        status_code = 302
        headers = {"location": "http://127.0.0.1/admin"}

    class FakeClient:
        def __init__(self, **_: object) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def get(self, url: str) -> RedirectResponse:
            requested_urls.append(url)
            return RedirectResponse()

    def validate_url(url: str) -> str | None:
        if url.startswith("https://public.example/"):
            return None
        return "private destination is blocked"

    monkeypatch.setattr(ParallelFetcher, "validate_public_url", staticmethod(validate_url))
    monkeypatch.setattr("jarvis_one.platform.research_swarm.httpx.AsyncClient", FakeClient)

    result = asyncio.run(ParallelFetcher().fetch("https://public.example/start"))

    assert result is None
    assert requested_urls == ["https://public.example/start"]


def test_search_uses_ddgs_when_official_lane_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    router = ParallelSearchRouter()
    expected = SearchResult("Result", "https://example.com/result", intent="general")

    async def fail_official_lane(query: str, intent: str) -> list[SearchResult]:
        raise RuntimeError("official API unavailable")

    async def working_ddgs_lane(
        query: str, intent: str, limit: int = 5
    ) -> list[SearchResult]:
        return [expected]

    monkeypatch.setattr(router, "search_lane_a", fail_official_lane)
    monkeypatch.setattr(router, "search_lane_c", working_ddgs_lane)

    results = asyncio.run(router.search("a query"))

    assert results == [expected]


def test_concurrent_fanout_rotates_across_ddgs_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selected_backends: list[str] = []

    class FakeDDGS:
        def __init__(self, **_: object) -> None:
            pass

        def text(self, query: str, *, backend: str, max_results: int) -> list[dict[str, str]]:
            selected_backends.append(backend)
            return []

    fake_ddgs = types.ModuleType("ddgs")
    fake_ddgs.DDGS = FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", fake_ddgs)
    router = ParallelSearchRouter()

    asyncio.run(router.fanout([("query one", "general"), ("query two", "general")]))

    assert len(selected_backends) == 2
    assert selected_backends[0] != selected_backends[1]


def test_offline_fts_lane_finds_only_ingested_clean_chunks(tmp_path: Path) -> None:
    db_path = tmp_path / "external_sources.sqlite"
    ingestor = KnowledgeIngestor(db_path=db_path)
    article = tmp_path / "offline.md"
    article.write_text(
        "# Offline SQLite Index\n\n"
        "SQLite WAL preserves durable offline research cache citations.",
        encoding="utf-8",
    )
    assert ingestor.ingest_local_file(article)["stored"] is True

    router = ParallelSearchRouter(cache_db=db_path)
    results = asyncio.run(router.search_lane_d("durable offline research", "docs"))

    assert len(results) == 1
    assert results[0].lane == "offline:fts5"
    assert results[0].url == article.as_uri()


def test_extract_search_keywords_strips_filler_words() -> None:
    query = (
        "What are the top 5 latest AI engineering or local-LLM news stories "
        "from the past 7 days? Cite URLs and dates."
    )
    assert ParallelSearchRouter._extract_search_keywords(query, max_terms=4) == (
        "AI engineering local LLM"
    )


def test_search_lane_a_live_uses_search_by_date_and_keyword_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    class FakeResponse:
        def __init__(self, hits: list[dict[str, object]]) -> None:
            self._hits = hits

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"hits": self._hits}

    class FakeClient:
        def __init__(self, **_: object) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def get(self, url: str, params: dict[str, object] | None = None) -> FakeResponse:
            calls.append((url, dict(params or {})))
            if len(calls) == 1:
                return FakeResponse([])
            return FakeResponse(
                [{"title": "Local LLM Story", "url": "https://example.com/llm", "story_text": "summary"}]
            )

    monkeypatch.setattr("jarvis_one.platform.research_swarm.httpx.AsyncClient", FakeClient)
    router = ParallelSearchRouter()
    results = asyncio.run(
        router.search_lane_a(
            "What are the top 5 latest AI engineering or local-LLM news stories?",
            "live",
        )
    )

    assert len(calls) == 2
    assert calls[0][0] == "https://hn.algolia.com/api/v1/search_by_date"
    assert calls[0][1]["query"] == "AI engineering local LLM"
    assert calls[1][1]["query"] == "AI engineering"
    assert len(results) == 1
    assert results[0].url == "https://example.com/llm"
    assert results[0].lane == "official:hn"


def test_search_lane_c_retries_with_httpx_on_dns_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_base = types.ModuleType("ddgs.base")

    class OriginalHttpClient:
        pass

    fake_base.HttpClient = OriginalHttpClient  # type: ignore[attr-defined]

    class FakeDDGS:
        def __init__(self, **_: object) -> None:
            pass

        def text(self, query: str, *, backend: str, max_results: int) -> list[dict[str, str]]:
            if fake_base.HttpClient is OriginalHttpClient:  # type: ignore[attr-defined]
                raise RuntimeError("DNSError: error resolving DNS > Query Refused")
            return [
                {
                    "title": "Live AI News",
                    "href": "https://example.com/ai-news",
                    "body": f"Found via {backend} for {query}",
                }
            ]

    fake_ddgs = types.ModuleType("ddgs")
    fake_ddgs.DDGS = FakeDDGS  # type: ignore[attr-defined]
    fake_ddgs.base = fake_base  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ddgs", fake_ddgs)
    monkeypatch.setitem(sys.modules, "ddgs.base", fake_base)

    router = ParallelSearchRouter()
    results = asyncio.run(router.search_lane_c("AI engineering local LLM", "live", limit=3))

    assert len(results) == 1
    assert results[0].url == "https://example.com/ai-news"
    assert fake_base.HttpClient is not OriginalHttpClient  # type: ignore[attr-defined]
