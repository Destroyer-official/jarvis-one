"""Unit tests for the approval-gated deep research plugin."""

from __future__ import annotations

import asyncio
import time

from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.platform.registry import PluginRegistry
from jarvis_one.plugins.research_deep.plugin import ResearchDeepPlugin


class FakeRouter:
    __jarvis_router__ = True

    def __init__(self, ready: bool = True) -> None:
        self.ready = ready

    async def status(self):
        return {
            "router": True,
            "ready": self.ready,
            "available": ["fake"] if self.ready else [],
            "default": "fake",
        }


class FakePipeline:
    def __init__(self, report: str = "deep report") -> None:
        self.report = report
        self.calls: list[tuple[str, int]] = []
        self.error: Exception | None = None
        self.delay = 0.0

    def run_deep_research(self, topic: str, depth: int = 2) -> str:
        self.calls.append((topic, depth))
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return self.report


def make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), models=FakeRouter())


def make_plugin(router=None, **overrides) -> ResearchDeepPlugin:
    plugin = ResearchDeepPlugin()
    settings = {
        "research_deep": {
            "enabled": True,
            "require_approval": True,
            "max_depth": 2,
            "timeout": 30,
            **overrides,
        }
    }
    context = PluginContext(
        settings=settings,
        events=EventBus(),
        models=router if router is not None else FakeRouter(),
    )
    asyncio.run(plugin.setup(context))
    return plugin


# ── registration ────────────────────────────────────────────────────────────

def test_plugin_is_discovered():
    registry = PluginRegistry(make_context())
    discovered = registry.discover()
    assert "research_deep" in discovered
    assert isinstance(registry.plugins["research_deep"], ResearchDeepPlugin)


def test_tools_are_declared():
    plugin = make_plugin()
    assert {spec.name for spec in plugin.tools()} == {
        "research.deep_status",
        "research.deep_run",
        "research.fetch_url",
    }
    run = next(spec for spec in plugin.tools() if spec.name == "research.deep_run")
    assert run.safety == "caution"
    fetch = next(spec for spec in plugin.tools() if spec.name == "research.fetch_url")
    assert fetch.safety == "caution"


# ── gates ───────────────────────────────────────────────────────────────────

def test_disabled_plugin_blocks_run():
    plugin = make_plugin(enabled=False)
    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))
    assert result["decision"] == "disabled"


def test_run_requires_approval():
    plugin = make_plugin()
    result = asyncio.run(plugin._tool_run("quantum computing"))
    assert result["decision"] == "approval_required"


def test_run_rejects_short_topic():
    plugin = make_plugin()
    result = asyncio.run(plugin._tool_run("a", approved=True))
    assert result["decision"] == "invalid_topic"


def test_run_reports_missing_router():
    plugin = ResearchDeepPlugin()
    asyncio.run(
        plugin.setup(
            PluginContext(
                settings={"research_deep": {"enabled": True}},
                events=EventBus(),
                models=None,
            )
        )
    )
    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))
    assert result["decision"] == "unavailable"
    assert "not attached" in result["reason"]


def test_run_reports_unready_router():
    plugin = make_plugin(router=FakeRouter(ready=False))
    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))
    assert result["decision"] == "unavailable"
    assert "no local model" in result["reason"]


# ── execution ───────────────────────────────────────────────────────────────

def test_run_executes_pipeline_and_clamps_depth():
    plugin = make_plugin(max_depth=2)
    source_url = "https://research.example/reference"
    pipeline = FakePipeline(f"Final report citing {source_url}")
    pipeline.sources = [{"title": "Reference", "url": source_url}]
    plugin.pipeline_factory = lambda router: pipeline

    result = asyncio.run(
        plugin._tool_run("quantum computing", depth=3, approved=True)
    )

    assert result["available"] is True
    assert result["decision"] == "completed"
    assert result["depth"] == 2
    assert result["report"] == f"Final report citing {source_url}"
    assert result["chars"] == len(result["report"])
    assert pipeline.calls == [("quantum computing", 2)]


def test_run_rejects_report_omitting_a_retrieved_source():
    plugin = make_plugin(max_depth=2)
    cited_url = "https://research.example/cited"
    uncited_url = "https://research.example/uncited"
    pipeline = FakePipeline(f"Report cites {cited_url}")
    pipeline.sources = [
        {"title": "Cited", "url": cited_url},
        {"title": "Omitted", "url": uncited_url},
    ]
    plugin.pipeline_factory = lambda router: pipeline

    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))

    assert result["available"] is False
    assert result["decision"] == "incomplete_report"
    assert result["uncited_sources"] == [uncited_url]


def test_run_returns_pipeline_error_honestly():
    plugin = make_plugin()
    pipeline = FakePipeline()
    pipeline.error = RuntimeError("network down")
    plugin.pipeline_factory = lambda router: pipeline

    result = asyncio.run(plugin._tool_run("quantum computing", approved=True))

    assert result["available"] is False
    assert result["decision"] == "error"
    assert "network down" in result["error"]


def test_run_times_out():
    plugin = make_plugin()
    plugin.timeout = 1
    pipeline = FakePipeline()
    pipeline.delay = 1.2
    plugin.pipeline_factory = lambda router: pipeline

    result = asyncio.run(
        plugin._tool_run("quantum computing", approved=True)
    )

    assert result["available"] is False
    assert result["decision"] == "timeout"


def test_status_reports_router_readiness():
    plugin = make_plugin()
    status = asyncio.run(plugin._tool_status())
    assert status["enabled"] is True
    assert status["router_attached"] is True
    assert status["router_ready"] is True
    assert status["available_backends"] == ["fake"]


def test_fetch_url_ssrf_and_html_extraction(monkeypatch):
    import socket
    from jarvis_one.plugins.research_deep import plugin as rd_mod

    plugin = make_plugin()
    # Approval gate
    unapproved = asyncio.run(plugin._tool_fetch_url(url="https://example.com"))
    assert unapproved["decision"] == "approval_required"

    # Blocks local/private IPs & non-HTTP schemes
    local_blocked = asyncio.run(plugin._tool_fetch_url(url="http://127.0.0.1:8080/v1/models", approved=True))
    assert local_blocked["decision"] == "blocked_ssrf"

    meta_blocked = asyncio.run(plugin._tool_fetch_url(url="http://169.254.169.254/latest/meta-data", approved=True))
    assert meta_blocked["decision"] == "blocked_ssrf"

    scheme_blocked = asyncio.run(plugin._tool_fetch_url(url="file:///etc/passwd", approved=True))
    assert scheme_blocked["decision"] == "blocked_ssrf"

    # Mock DNS + HTTP client for deterministic HTML extraction test
    monkeypatch.setattr(
        rd_mod.socket,
        "getaddrinfo",
        lambda host, port, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    class _FakeResp:
        encoding = "utf-8"
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def aiter_bytes(self, chunk_size):
            yield self.text.encode()

        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        text = "<html><head><title>Example Doc</title><script>evil()</script></head><body><h1>Hello JARVIS</h1></body></html>"

    class _FakeClient:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        def stream(self, method, url, headers=None): return _FakeResp()

    monkeypatch.setattr(rd_mod.httpx, "AsyncClient", _FakeClient)
    fetched = asyncio.run(plugin._tool_fetch_url(url="https://example.com/doc", approved=True))
    assert fetched["ok"] is True
    assert fetched["title"] == "Example Doc"
    assert "Hello JARVIS" in fetched["text"]
    assert "evil()" not in fetched["text"]


def test_extract_pdf_text_preserves_page_boundaries(monkeypatch):
    plugin = make_plugin()

    class _FakePage:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    class _FakeReader:
        def __init__(self, payload):
            self.pages = [_FakePage("Heading\nTable row"), _FakePage("Second page")]

    monkeypatch.setitem(__import__("sys").modules, "pypdf", type("PypdfModule", (), {"PdfReader": _FakeReader}))

    extracted = plugin._extract_pdf_text(b"%PDF-1.7")
    assert "Page 1\nHeading\nTable row" in extracted
    assert "Page 2\nSecond page" in extracted


def test_fetch_url_follows_public_redirect_and_blocks_private_destination(monkeypatch):
    import socket
    from jarvis_one.plugins.research_deep import plugin as rd_mod

    plugin = make_plugin()

    def resolve(host, port, type=None):
        ip = "127.0.0.1" if host == "internal.test" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(rd_mod.socket, "getaddrinfo", resolve)

    class _FakeResp:
        encoding = "utf-8"

        def __init__(self, status_code, headers, text=""):
            self.status_code = status_code
            self.headers = headers
            self.text = text

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_bytes(self, chunk_size):
            if self.text:
                yield self.text.encode()

    class _FakeClient:
        responses = []
        requests = []

        def __init__(self, **kwargs):
            self.responses = type(self).responses
            self.requests = type(self).requests
            self.index = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None):
            self.requests.append(url)
            response = self.responses[self.index]
            self.index += 1
            return response

    monkeypatch.setattr(rd_mod.httpx, "AsyncClient", _FakeClient)
    _FakeClient.requests = []
    _FakeClient.responses = [
        _FakeResp(307, {"location": "/latest", "content-type": "text/plain"}),
        _FakeResp(200, {"content-type": "text/plain"}, "Final document"),
    ]

    followed = asyncio.run(
        plugin._tool_fetch_url(url="https://example.com/start", approved=True)
    )
    assert followed["ok"] is True
    assert followed["url"] == "https://example.com/latest"
    assert followed["text"] == "Final document"
    assert _FakeClient.requests == [
        "https://example.com/start",
        "https://example.com/latest",
    ]

    _FakeClient.requests = []
    _FakeClient.responses = [
        _FakeResp(302, {"location": "http://internal.test/private"}),
    ]
    blocked = asyncio.run(
        plugin._tool_fetch_url(url="https://example.com/start", approved=True)
    )
    assert blocked["decision"] == "blocked_ssrf"
    assert blocked["url"] == "http://internal.test/private"
    assert _FakeClient.requests == ["https://example.com/start"]


def test_transient_empty_search_recovers_with_attributed_source(monkeypatch):
    from jarvis_one.skills.web_research_pipeline import WebResearchPipeline
    pipeline = WebResearchPipeline(None)
    source = {"url": "https://example.org/docs", "title": "Reference", "snippet": "Evidence"}
    batches = iter([[], [source, source]])
    monkeypatch.setattr(pipeline, "_real_web_search", lambda query: next(batches))
    monkeypatch.setattr(pipeline.cancelled, "wait", lambda timeout: False)
    monkeypatch.setattr(pipeline, "_generate_final_report", lambda topic, data: " ".join(data))
    report = pipeline.run_deep_research("documentation", depth=1)
    assert report.count(source["url"]) == 1
    assert pipeline.sources == [{"url": source["url"], "title": "Reference"}]


def test_classify_search_intent_routes_releases_to_docs_and_news_to_news():
    from jarvis_one.skills.web_research_pipeline import classify_search_intent

    assert classify_search_intent("the latest stable Python 3.13 release version") == "docs"
    assert classify_search_intent("latest SQLite WAL documentation") == "docs"
    assert classify_search_intent("breaking news today tech headlines") == "news"


def test_filter_relevant_results_drops_off_topic_hits():
    from jarvis_one.skills.web_research_pipeline import filter_relevant_results

    results = [
        {"title": "Blockchain deployment patterns", "url": "https://news.ycombinator.com/item?id=1", "snippet": "AI startup funding"},
        {"title": "Python Release Python 3.13.12", "url": "https://www.python.org/downloads/release/python-31312/", "snippet": "Python 3.13.12 maintenance release"},
        {"title": "What's New In Python 3.13", "url": "https://docs.python.org/3.13/whatsnew/3.13.html", "snippet": "Python 3.13 release highlights"},
    ]
    kept = filter_relevant_results("the latest stable Python 3.13 release version", results)
    assert len(kept) == 2
    assert all("python.org" in item["url"] for item in kept)
    assert all("blockchain" not in item["title"].lower() for item in kept)


def test_generate_final_report_appends_missing_retrieved_source_urls():
    from types import SimpleNamespace
    from jarvis_one.skills.web_research_pipeline import WebResearchPipeline

    fake_llm = SimpleNamespace(
        chat_silent=lambda history, use_smart_routing=True: "Python 3.13.12 is a maintenance release (https://www.python.org/downloads/release/python-31312/)."
    )
    pipeline = WebResearchPipeline(fake_llm)
    pipeline.max_depth = 1
    pipeline.sources = [
        {"title": "Python 3.13.12", "url": "https://www.python.org/downloads/release/python-31312/"},
        {"title": "What's New in 3.13", "url": "https://docs.python.org/3.13/whatsnew/3.13.html"},
    ]
    report = pipeline._generate_final_report("Python 3.13 release", ["snippet 1", "snippet 2"])
    assert "https://www.python.org/downloads/release/python-31312/" in report
    assert "https://docs.python.org/3.13/whatsnew/3.13.html" in report
