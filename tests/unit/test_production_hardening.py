"""Regression tests for production hardening fixes across Phase 1-4 modules."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from urllib.parse import quote

import yaml

from jarvis_one.cli.main import build_parser
from jarvis_one.platform.activity_timeline import ActivityTimeline
from jarvis_one.platform.app_resolver import _CACHE_PATH
from jarvis_one.platform.biomimetic_memory import BiomimeticMemory
from jarvis_one.platform.brain_mcp_server import (
    DEFAULT_MCP_PORT,
    TRUST_RING_EXTERNAL,
    TRUST_RING_OWNER,
    TRUST_RING_WORKER,
    _resolve_agent_trust_ring,
)
from jarvis_one.platform.code_graph import _SKIP_DIRS, CodeGraph
from jarvis_one.platform.credential_broker import CredentialBroker
from jarvis_one.platform.paths import DATA_DIR


def test_mcp_port_collision_resolved_and_cli_defaults():
    assert DEFAULT_MCP_PORT == 8765
    parser = build_parser()
    args = parser.parse_args(["mcp"])
    assert args.port is None  # stdio forwarder -> 8765, standalone HTTP -> 8766


def test_brain_mcp_trust_ring_handles_bad_types():
    assert _resolve_agent_trust_ring("vscode", None) == TRUST_RING_OWNER
    assert _resolve_agent_trust_ring("vscode", True) == TRUST_RING_OWNER  # bool rejected safely
    assert _resolve_agent_trust_ring("vscode", "invalid") == TRUST_RING_OWNER  # type: ignore[arg-type]
    assert _resolve_agent_trust_ring("worker", 0) == TRUST_RING_WORKER  # cannot escalate
    assert _resolve_agent_trust_ring("external", 0) == TRUST_RING_EXTERNAL  # cannot escalate


def test_credential_broker_ipv6_and_url_redaction():
    broker = CredentialBroker()
    secret = "tok/abc+123=xyz"
    broker.register(
        "local.mcp",
        secret,
        allowed_hosts=["[::1]", "127.0.0.1"],
        allowed_scopes=["mcp"],
    )
    swapped = broker.resolve_for_outbound(
        "{{SECRET:local.mcp}}",
        destination="[::1]:8765/mcp",
        caller_scopes=["mcp"],
    )
    assert swapped == secret

    b64 = base64.b64encode(secret.encode()).decode()
    url_enc = quote(secret, safe="")
    redacted = broker.redact_text(f"r={secret} b={b64} u={url_enc}")
    assert secret not in redacted
    assert b64 not in redacted
    assert url_enc not in redacted
    assert "[REDACTED:local.mcp]" in redacted
    assert "[REDACTED_B64:local.mcp]" in redacted
    assert "[REDACTED_URL:local.mcp]" in redacted


def test_knowledge_ingestor_ssrf_and_sensitive_file_guards():
    # Pure module helpers avoid requiring httpx when absent in minimal Python envs.
    import ast

    src = Path("src/jarvis_one/platform/knowledge_ingestor.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn_names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "_validate_remote_url" in fn_names
    assert "_is_sensitive_local_path" in fn_names
    assert "SSRF blocked" in src
    assert "UPDATE chunks SET quarantined = 1 WHERE source_url = ?" in src


def test_playwright_mcp_url_and_screenshot_confinement():
    src = Path("src/jarvis_one/platform/playwright_mcp.py").read_text(encoding="utf-8")
    assert "_validate_browser_url" in src
    assert "relative_to(out_dir)" in src
    assert "is_closed" in src


def test_playwright_resizes_reused_page_to_requested_viewport(monkeypatch):
    from jarvis_one.platform import playwright_mcp

    class Page:
        def __init__(self):
            self.viewports = []

        def is_closed(self):
            return False

        async def set_viewport_size(self, viewport):
            self.viewports.append(viewport)

    page = Page()
    monkeypatch.setitem(playwright_mcp._STATE, "page", page)

    result_1440, error_1440 = asyncio.run(playwright_mcp._ensure_page(width=1440, height=900))
    result_390, error_390 = asyncio.run(playwright_mcp._ensure_page(width=390, height=844))

    assert error_1440 is None and result_1440 is page
    assert error_390 is None and result_390 is page
    assert page.viewports == [{"width": 1440, "height": 900}, {"width": 390, "height": 844}]


def test_playwright_extracts_all_matches_and_fragment_links(monkeypatch):
    from jarvis_one.platform import playwright_mcp

    class Locator:
        def __init__(self, parts):
            self.parts = parts

        async def count(self):
            return len(self.parts)

        def nth(self, i):
            return self.parts[i]

    class Element:
        def __init__(self, text):
            self.text = text

        async def inner_text(self, timeout):
            return self.text

    class Page:
        url = "https://fixture.example/spec"

        def is_closed(self):
            return False

        async def set_viewport_size(self, viewport):
            pass

        async def title(self):
            return "Fixture Spec"

        def locator(self, selector):
            return Locator([Element("First"), Element("Second")])

        async def eval_on_selector_all(self, selector, expression):
            assert selector == "a[href]"
            assert "slice(0," in expression
            return [
                {"text": "Section 1", "href": "https://fixture.example/spec#one", "fragment": "#one"},
                {"text": "Section 2", "href": "https://fixture.example/spec#two", "fragment": "#two"},
            ]

    page = Page()
    monkeypatch.setitem(playwright_mcp._STATE, "page", page)
    result = asyncio.run(playwright_mcp.handle_browser_tool(
        "browser_extract",
        {"selector": "article", "max_chars": 4000, "max_links": 2000},
    ))

    assert result["ok"] is True
    assert result["text"] == "First\n\nSecond"
    assert len(result["links"]) == 2
    assert [link["fragment"] for link in result["links"]] == ["#one", "#two"]


def test_playwright_open_honors_http_status_and_challenge(monkeypatch):
    from jarvis_one.platform import playwright_mcp

    class Response:
        def status(self):
            return 403

    class Page:
        url = "https://fixture.example/login"

        def is_closed(self):
            return False

        async def set_viewport_size(self, viewport):
            pass

        async def goto(self, url, **kwargs):
            return Response()

        async def title(self):
            return "Sign in"

        async def inner_text(self, selector):
            return "Verify you are human"

        async def evaluate(self, expression):
            return {"password_field": True, "captcha_text": True}

    page = Page()
    monkeypatch.setitem(playwright_mcp._STATE, "page", page)
    result = asyncio.run(playwright_mcp.handle_browser_tool(
        "browser_open",
        {"url": "https://fixture.example/login", "timeout_ms": 1000},
    ))
    assert result["ok"] is False
    assert result["status_code"] == 403
    assert result["requires_user_action"] is True
    assert "pause" in result["challenge"]


def test_playwright_navigation_timeout_closes_browser(monkeypatch):
    from jarvis_one.platform import playwright_mcp

    class TimeoutError(Exception):
        pass

    class Page:
        def __init__(self):
            self.closed = False

        def is_closed(self):
            return self.closed

        async def set_viewport_size(self, viewport):
            pass

        async def goto(self, url, **kwargs):
            raise TimeoutError("navigation exceeded timeout")

        async def close(self):
            self.closed = True

    page = Page()
    monkeypatch.setitem(playwright_mcp._STATE, "page", page)
    result = asyncio.run(playwright_mcp.handle_browser_tool(
        "browser_open",
        {"url": "https://fixture.example/slow", "timeout_ms": 1000},
    ))

    assert result["ok"] is False
    assert "timeout" in result["error"].lower()
    assert page.closed is True
    assert playwright_mcp._STATE["page"] is None


def test_playwright_extracts_tables_and_code_blocks(monkeypatch):
    from jarvis_one.platform import playwright_mcp

    class Locator:
        async def count(self):
            return 1

        @property
        def first(self):
            return Element("Reference")

    class Element:
        def __init__(self, text):
            self.text = text

        async def inner_text(self, timeout):
            return self.text

    class Page:
        url = "https://fixture.example/reference"

        def is_closed(self):
            return False

        async def set_viewport_size(self, viewport):
            pass

        async def title(self):
            return "Reference"

        def locator(self, selector):
            return Locator()

        async def eval_on_selector_all(self, selector, expression):
            if selector == "table":
                return [{"headers": ["Code", "Meaning"], "rows": [["404", "Not found"]]}]
            return [{"language": "python", "code": "print('ok')\n"}]

    page = Page()
    monkeypatch.setitem(playwright_mcp._STATE, "page", page)
    result = asyncio.run(playwright_mcp.handle_browser_tool(
        "browser_extract",
        {"format": "table", "tables": True},
    ))
    assert result["tables"] == [{"headers": ["Code", "Meaning"], "rows": [["404", "Not found"]]}]

    code_result = asyncio.run(playwright_mcp.handle_browser_tool(
        "browser_extract",
        {"format": "code_blocks", "code_blocks": True},
    ))
    assert code_result["code_blocks"] == [{"language": "python", "code": "print('ok')\n"}]


def test_playwright_scroll_target_reports_position(monkeypatch):
    from jarvis_one.platform import playwright_mcp

    class Target:
        async def scroll_into_view_if_needed(self, timeout):
            pass

    class LocatorSet:
        first = Target()

    class Page:
        url = "https://fixture.example/docs"

        def is_closed(self):
            return False

        async def set_viewport_size(self, viewport):
            pass

        async def title(self):
            return "Docs"

        def locator(self, selector):
            class Locator:
                async def count(self):
                    return 1

                @property
                def first(self):
                    class Element:
                        async def inner_text(self, timeout):
                            return "Encoders and Decoders"
                    return Element()
            return Locator()

        def get_by_text(self, text, exact=False):
            return LocatorSet()

        async def eval_on_selector_all(self, selector, expression):
            return []

        async def evaluate(self, expression):
            return 420

    page = Page()
    monkeypatch.setitem(playwright_mcp._STATE, "page", page)
    result = asyncio.run(playwright_mcp.handle_browser_tool(
        "browser_extract",
        {"scroll_to": "Encoders", "max_chars": 4000},
    ))
    assert result["ok"] is True
    assert result["scroll_target"] == "Encoders"
    assert result["scrollY"] == 420


def test_playwright_tab_selection(monkeypatch):
    from jarvis_one.platform import playwright_mcp

    class Page:
        def __init__(self, title):
            self.url = "https://fixture.example/"
            self._title = title

        def is_closed(self):
            return False

        async def title(self):
            return self._title

    first = Page("First")
    second = Page("Second")
    monkeypatch.setitem(playwright_mcp._STATE, "page", first)
    monkeypatch.setitem(playwright_mcp._STATE, "tabs", [first, second])
    monkeypatch.setitem(playwright_mcp._STATE, "active_tab", 0)

    result = asyncio.run(playwright_mcp.handle_browser_tool(
        "browser_select_tab",
        {"index": 1},
    ))
    assert result["ok"] is True
    assert result["tab"] == 1
    assert playwright_mcp._STATE["page"] is second


def test_hotkey_bar_defaults_dangerous_approval_false():
    src = Path("src/jarvis_one/desktop/hotkey_bar.py").read_text(encoding="utf-8")
    assert "approved_dangerous: bool = False" in src
    assert '"approved_dangerous": bool(approved_dangerous)' in src


def test_app_resolver_cache_path_uses_data_dir():
    assert _CACHE_PATH == DATA_DIR / "cache" / "app_index.json"


def test_models_yaml_matches_llama_swap_context_windows():
    models = yaml.safe_load(Path("configs/models.yaml").read_text(encoding="utf-8"))
    by_id = {m["id"]: m["context"] for m in models["local_gguf"]["models"]}
    assert by_id["minicpm5-2b"] == 8192
    assert by_id["qwen3.5-4b"] == 8192


def test_code_graph_excludes_legacy_integrations_and_apps_web(tmp_path: Path):
    assert "legacy" in _SKIP_DIRS
    assert "integrations" in _SKIP_DIRS

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "live.py").write_text("def live_fn():\n    return 1\n", encoding="utf-8")
    (tmp_path / "legacy").mkdir()
    (tmp_path / "legacy" / "dead.py").write_text("def dead_fn():\n    return 2\n", encoding="utf-8")
    (tmp_path / "integrations" / "burp").mkdir(parents=True)
    (tmp_path / "integrations" / "burp" / "ext.py").write_text("def burp_fn():\n    return 3\n", encoding="utf-8")
    (tmp_path / "apps" / "web" / "src").mkdir(parents=True)
    (tmp_path / "apps" / "web" / "src" / "helper.py").write_text("def web_fn():\n    return 4\n", encoding="utf-8")

    cg = CodeGraph(db_path=tmp_path / "cg.sqlite")
    res = cg.index_directory(tmp_path)
    assert res["indexed_files"] == 1
    assert len(cg.search_symbols("live_fn")) == 1
    assert cg.search_symbols("dead_fn") == []
    assert cg.search_symbols("burp_fn") == []
    assert cg.search_symbols("web_fn") == []


def test_biomimetic_export_graph_excludes_superseded_and_quarantined(tmp_path: Path):
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    n1 = bio.retain("owner prefers WAL mode", network="world", entity="db", slot="mode", bypass_gate=True)["node_id"]
    n2 = bio.retain("Python 3.12 runs CI", network="experience", entity="ci", slot="py", bypass_gate=True)["node_id"]
    bio.link(n1, n2, "supports", weight=0.9)
    bio.add_triple("user", "PREFERS", "WAL", wing="global_user", trust_ring=0)

    # Mark one node quarantined directly to verify export filtering.
    with bio._connect() as conn:
        conn.execute(
            "INSERT INTO nodes (network, content, valid_from, last_accessed, quarantined) VALUES ('observation', 'bad', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', 1)"
        )

    g = bio.export_graph(max_nodes=20, max_edges=20)
    assert g["ok"] is True
    assert len(g["nodes"]) == 2
    assert len(g["edges"]) == 1
    assert len(g["triples"]) == 1
    assert all(n["content"] != "bad" for n in g["nodes"])


def test_activity_timeline_thread_safe_dedupe(tmp_path: Path):
    tl = ActivityTimeline(db_path=tmp_path / "tl.sqlite", enabled=True)
    r1 = tl.record_event(process="code.exe", title="orchestrator.py")
    r2 = tl.record_event(process="code.exe", title="orchestrator.py")
    r3 = tl.record_event(process="code.exe", title=".env - Notepad")
    assert r1["recorded"] is True
    assert r2["recorded"] is False and r2["reason"] == "unchanged_window"
    assert r3["recorded"] is False and r3["blocked"] is True
