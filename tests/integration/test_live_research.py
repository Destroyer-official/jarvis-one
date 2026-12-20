"""Opt-in real inference and retrieval. Only the fixed public URL is authorized."""
import asyncio
import json
import os

import httpx
import pytest

from jarvis_one.plugins.research_deep.plugin import ResearchDeepPlugin


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("JARVIS_LIVE_RESEARCH") != "1", reason="requires llama-swap and internet")
def test_live_tool_selection_and_retrieval():
    url = "https://docs.python.org/3/library/subprocess.html"
    plugin = ResearchDeepPlugin()
    plugin.enabled = True
    tool = next(spec for spec in plugin.tools() if spec.name == "research.fetch_url")
    response = httpx.post(
        "http://127.0.0.1:8080/v1/chat/completions",
        timeout=60,
        json={
            "model": "gguf-fast", "temperature": 0, "max_tokens": 128,
            "messages": [{"role": "user", "content": f"Use a tool to retrieve {url}"}],
            "tools": [{"type": "function", "function": {
                "name": "fetch_url", "description": "Retrieve a public document",
                "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
            }}],
        },
    )
    response.raise_for_status()
    call = response.json()["choices"][0]["message"]["tool_calls"][0]["function"]
    assert call["name"] == tool.name.split(".")[-1]
    args = json.loads(call["arguments"])
    if args != {"url": url}:
        pytest.fail("Model selected an unauthorized destination")
    result = asyncio.run(plugin._tool_fetch_url(**args, approved=True))
    assert result["ok"] and "subprocess" in result["title"].lower()


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("JARVIS_LIVE_RESEARCH") != "1", reason="requires search and llama-swap")
def test_live_search_and_synthesis():
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.model_router import ModelRouter
    from jarvis_one.platform.plugin import PluginContext

    async def exercise():
        settings = {
            "research_deep": {"enabled": True, "timeout": 180},
            "model_backends": {"default": "gguf-fast", "legacy": [
                {"name": "gguf-fast", "kind": "openai_compat", "base_url": "http://127.0.0.1:8080/v1"},
            ]},
        }
        plugin = ResearchDeepPlugin()
        await plugin.setup(PluginContext(settings=settings, events=EventBus(), models=ModelRouter(settings)))
        result = await plugin._tool_run("Python subprocess.run timeout documentation", depth=1, approved=True)
        assert result["available"], result
        assert result["sources"] and "timeout" in result["report"].lower()

    asyncio.run(exercise())
