import asyncio
import sys
import types
from pathlib import Path

import pytest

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
