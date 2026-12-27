"""Plugin/MCP tool discovery, catalog formatting, and top-K tool menu selection."""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from typing import Any, Mapping, Optional, Sequence

import yaml

from .goal_classifiers import _tokenize
from .prompts_and_schemas import (
    _AGENT_SPECIALIST_CATALOG,
    _MEMORY_TOOL_CATALOG,
    _PINNED_UNIVERSAL_TOOLS,
    _UNIVERSAL_EXEC_CATALOG,
)

logger = logging.getLogger("jarvis_one.platform.orchestrator")


def collect_plugin_tools(self) -> list[dict[str, Any]]:
    if self.registry is None:
        return []
    catalog: list[dict[str, Any]] = []
    seen: set[str] = set()
    registered_tools = getattr(self.registry, "tools", None)
    if isinstance(registered_tools, Mapping) and registered_tools:
        for name, spec in registered_tools.items():
            tool_name = str(
                getattr(spec, "name", name)
                if not isinstance(spec, Mapping)
                else spec.get("name", name)
            )
            if tool_name in seen:
                continue
            seen.add(tool_name)
            catalog.append(
                {
                    "name": tool_name,
                    "description": str(
                        getattr(spec, "description", "")
                        if not isinstance(spec, Mapping)
                        else spec.get("description", "")
                    ),
                    "safety": str(
                        getattr(spec, "safety", "safe")
                        if not isinstance(spec, Mapping)
                        else spec.get("safety", "safe")
                    ),
                    "category": str(
                        getattr(spec, "category", "system")
                        if not isinstance(spec, Mapping)
                        else spec.get("category", "system")
                    ),
                    "parameters": dict(
                        (
                            getattr(spec, "parameters", {})
                            if not isinstance(spec, Mapping)
                            else spec.get("parameters", {})
                        )
                        or {}
                    ),
                    "source": "plugin",
                }
            )
    plugins = getattr(self.registry, "plugins", None) or {}
    failures = getattr(self.registry, "failures", None) or {}
    for name, plugin in plugins.items():
        if name in failures:
            continue
        try:
            specs = list(plugin.tools())
        except Exception:  # noqa: BLE001
            continue
        for spec in specs:
            if spec.name in seen:
                continue
            seen.add(spec.name)
            catalog.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "safety": spec.safety,
                    "category": spec.category,
                    "parameters": spec.parameters,
                    "source": "plugin",
                    "plugin": name,
                }
            )
    return catalog

def enabled_mcp_servers(self) -> list[dict[str, Any]]:
    if not self.mcp_config_path.is_file():
        return []
    try:
        payload = yaml.safe_load(self.mcp_config_path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return []
    servers = payload.get("servers") if isinstance(payload, Mapping) else None
    if not isinstance(servers, list):
        return []
    return [
        dict(entry)
        for entry in servers
        if isinstance(entry, Mapping) and entry.get("enabled")
    ]

async def stdio_mcp_request(
    self,
    srv: Mapping[str, Any],
    *,
    remote_tool: Optional[str] = None,
    arguments: Optional[dict[str, Any]] = None,
    timeout: float = 15.0,
) -> Any:
    """Run a scoped list_tools or call_tool against a stdio MCP server."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    from ..mcp_client import MCPCallError, _serialize_result, _serialize_tool

    raw_cmd = str(srv.get("command") or "")
    if raw_cmd == "__python__":
        raw_cmd = sys.executable
    params = StdioServerParameters(
        command=raw_cmd,
        args=[str(a) for a in (srv.get("args") or [])],
        env={str(k): str(v) for k, v in (srv.get("env") or {}).items()} or None,
    )

    async def _inner() -> Any:
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                if remote_tool is None:
                    res = await session.list_tools()
                    return [_serialize_tool(t) for t in getattr(res, "tools", []) or []]
                res = await session.call_tool(remote_tool, arguments or {})
                serialized = _serialize_result(res)
                if serialized.get("is_error"):
                    raise MCPCallError(
                        f"{remote_tool} failed: {serialized.get('text') or 'remote tool error'}"
                    )
                return serialized

    return await asyncio.wait_for(_inner(), timeout=timeout)

async def refresh_mcp_tools(self) -> list[dict[str, Any]]:
    """Discover tools from enabled SSE or stdio MCP servers in `configs/mcp_servers.yaml`."""
    servers = self._enabled_mcp_servers()
    if not servers:
        return []
    try:
        from ..mcp_client import MCP_SDK_AVAILABLE, MCPSSEClient
    except Exception:  # noqa: BLE001
        return []
    if not MCP_SDK_AVAILABLE:
        return []

    found: dict[str, dict[str, Any]] = {}
    for srv in servers:
        transport = str(srv.get("transport") or "sse").lower()
        srv_name = str(srv.get("name") or "mcp")
        timeout = float(srv.get("timeout") or 10.0)
        tools: list[dict[str, Any]] = []
        if transport == "sse":
            url = str(srv.get("url") or "").strip()
            if not url:
                continue
            client = MCPSSEClient(
                url,
                name=srv_name,
                connect_timeout=timeout,
                call_timeout=timeout,
            )
            try:
                await client.connect()
                tools = await client.list_tools(timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                logger.debug("MCP SSE discovery failed for %s (%s): %s", srv_name, url, exc)
                continue
            finally:
                try:
                    await client.close()
                except Exception:  # noqa: BLE001
                    pass
            server_spec: dict[str, Any] = {"transport": "sse", "server_url": url}
        elif transport == "stdio":
            if not str(srv.get("command") or "").strip():
                continue
            try:
                tools = await self._stdio_mcp_request(srv, timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                logger.debug("MCP stdio discovery failed for %s: %s", srv_name, exc)
                continue
            server_spec = {"transport": "stdio", "server_cfg": dict(srv)}
        else:
            continue

        for t in tools:
            tname = f"mcp:{srv_name}:{t['name']}"
            found[tname] = {
                "name": tname,
                "description": t.get("description") or f"MCP tool {t['name']} on {srv_name}",
                "safety": "caution",
                "category": f"mcp:{srv_name}",
                "parameters": t.get("input_schema") or {},
                "source": "mcp",
                "server": srv_name,
                "remote_tool": t["name"],
                "timeout": timeout,
                **server_spec,
            }
    self._mcp_tools_cache = found
    return list(found.values())

def catalog(self) -> list[dict[str, Any]]:
    items = self._collect_plugin_tools()
    seen = {item["name"] for item in items}
    for spec in _AGENT_SPECIALIST_CATALOG:
        if spec["name"] not in seen:
            items.append(dict(spec))
            seen.add(spec["name"])
    for spec in _UNIVERSAL_EXEC_CATALOG:
        if spec["name"] not in seen:
            items.append(dict(spec))
            seen.add(spec["name"])
    if self.memory is not None:
        for spec in _MEMORY_TOOL_CATALOG:
            if spec["name"] not in seen:
                items.append(dict(spec))
                seen.add(spec["name"])
    items.extend(self._mcp_tools_cache.values())
    return items

def select_tool_menu(
    self,
    goal: str,
    limit: Optional[int] = None,
    *,
    forbidden_tools: Sequence[str] = (),
    forbidden_prefixes: Sequence[str] = (),
    forbid_dangerous: bool = False,
    default_limit: int = 8,
) -> list[dict[str, Any]]:
    """Rank permitted tools by relevance to `goal` so small LLMs stay within budget."""
    limit = default_limit if limit is None else limit
    all_tools = [
        item
        for item in self.catalog()
        if self._is_tool_permitted(
            item,
            forbidden_tools=forbidden_tools,
            forbidden_prefixes=forbidden_prefixes,
            forbid_dangerous=forbid_dangerous,
        )
    ]
    if len(all_tools) <= limit:
        return all_tools

    goal_tokens = _tokenize(goal)
    # Heuristic boosts for common assistant intents
    boost_categories: set[str] = {"system"}
    lowered = goal.lower()
    if any(w in lowered for w in ("open", "launch", "click", "type", "window", "app", "screen", "mouse", "key", "screenshot")):
        boost_categories.update({"automation", "desktop", "computer-use", "vision"})
    if any(w in lowered for w in ("schedule", "every", "remind", "daily", "timer", "interval")):
        boost_categories.add("scheduler")
    if any(w in lowered for w in ("research", "paper", "web", "search", "verify")):
        boost_categories.add("research")
    if any(w in lowered for w in ("skill", "plugin", "create tool", "build tool", "forge", "self")):
        boost_categories.add("forge")
    if any(w in lowered for w in ("speak", "voice", "audio", "transcribe", "read aloud", "tts")):
        boost_categories.add("voice")
    if any(w in lowered for w in ("whatsapp", "message", "send")):
        boost_categories.add("whatsapp")

    wants_shell_file = (
        any(w in lowered for w in ("shell", "powershell", "cmd", "write it to", "writing json", "write json", "write to ", ".py", ".csv", ".json"))
        and not any(w in lowered for w in ("collaborate", "team", "agents"))
    )
    # Layer 0 semantic router boost (sub-10 ms, falls through cleanly when low-confidence)
    sem_boosts: dict[str, float] = {}
    sr = getattr(self, "semantic_router", None)
    if sr is not None:
        try:
            routed = sr.route(goal, top_k=6, kind="tool")
            for m in routed.get("matches") or []:
                sem_boosts[str(m.get("name") or "")] = float(m.get("score") or 0.0) * 3.5
        except Exception:  # noqa: BLE001
            pass
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for idx, item in enumerate(all_tools):
        if wants_shell_file and item["name"].startswith("agent."):
            continue
        hay = _tokenize(
            f"{item['name'].replace('.', ' ').replace(':', ' ')} "
            f"{item.get('category', '')} "
            f"{item.get('description', '')}"
        )
        overlap = len(goal_tokens & hay)
        score = overlap * 3.0 + sem_boosts.get(item["name"], 0.0)
        if item["category"] in boost_categories:
            score += 1.5
        if item.get("source") == "mcp" and ("mcp" in goal_tokens or overlap > 0):
            score += 2.0
        if item["name"].startswith("whatsapp.") and not any(
            w in lowered for w in ("whatsapp", "send message", "send a message")
        ):
            score -= 5.0
        if item["name"] == "research.deep_run" and any(
            w in lowered for w in ("web", "internet", "online", "google", "latest", "news", "weather", "current")
        ):
            score += 6.0
        if item["name"] == "research.fetch_url" and (
            "http://" in lowered or "https://" in lowered or any(w in lowered for w in ("fetch", "webpage", "website", "url"))
        ):
            score += 7.0
        if item["name"].startswith("memory.") and any(
            w in lowered for w in ("remember", "recall", "memory", "preference", "graph", "fact")
        ):
            score += 5.5
        if item["name"] == "document_paddleocr.parse" and any(
            w in lowered for w in ("pdf", "invoice", "document", "paddle")
        ):
            score += 5.0
        if item["name"] in {"vlm.describe", "vlm.ocr", "omniparser.ground", "automation.screenshot"} and any(
            w in lowered for w in ("screen", "screenshot", "see", "describe", "ocr", "text", "ui", "icon", "image")
        ):
            score += 4.0
        if item["name"] in {"forge.create", "forge.validate", "forge.enable", "forge.audit"} and any(
            w in lowered for w in ("plugin", "skill", "forge", "self", "create tool", "build tool", "make tool")
        ):
            score += 6.0
        if item["name"] == "agent.code" and wants_shell_file:
            score -= 10.0
        elif item["name"].startswith("agent.") and not wants_shell_file and any(
            w in lowered for w in (
                "think", "analyze", "architecture", "reason", "debug",
                "code", "script", "python", "collaborate", "team", "agents", "verify", "review",
            )
        ):
            score += 5.0
        if item["name"] in {"automation.ui_action", "automation.ui_tree"} and any(
            w in lowered for w in ("click", "button", "toggle", "checkbox", "menu", "tab", "window", "notepad", "type into", "uia", "focus")
        ):
            score += 7.0
        if item["name"] == "system.processes" and any(
            w in lowered for w in ("process", "processes")
        ):
            score += 4.0
        if item["name"] in {
            "system.files",
            "system.files_search",
            "system.file_read",
            "system.file_write",
            "system.mkdir",
            "system.file_copy",
            "whatsapp.send",
        } and any(
            w in lowered for w in ("file", "files", "txt", "pdf", "doc", "desktop", "downloads", "documents", "artifacts", "send", "whatsapp", "read", "folder", "folders", "directory", "csv", "json", "script")
        ):
            score += 5.0
        if item["name"] == "system.files" and any(
            w in lowered for w in ("list", "files", "folders", "directory", "contents", "downloads", "desktop", "documents", "artifacts")
        ):
            score += 3.0
        if item["name"] in {"system.archive_create", "system.archive_list"}:
            if any(w in lowered for w in ("zip", "archive", "tar", "compress", "unzip", "extract")):
                score += 5.5
            elif item["name"] == "system.archive_list":
                score -= 4.0
        if item["name"] == "system.time" and any(
            w in lowered for w in ("time", "day", "date", "clock", "today", "now")
        ):
            score += 6.0
        if item["name"] == "system.download_speed" and re.search(
            r"\b(speed ?test|bandwidth|throughput|(?:network|internet|download|wifi) speed|fast\.com)\b", lowered
        ):
            score += 12.0
        if item["name"] == "system.shell" and any(
            w in lowered for w in ("powershell", "shell", "python", "script", "compute", "write", "run ")
        ):
            score += 8.0 if wants_shell_file else 6.0
        if item["name"] in {
            "system.info",
            "system.disks",
            "system.processes",
            "system.apps_running",
            "system.apps_installed",
            "system.files",
            "system.files_search",
            "system.file_read",
            "system.file_write",
            "system.open",
            "system.launch",
            "system.shell",
            "whatsapp.send",
            "automation.screenshot",
            "automation.list_windows",
            "automation.arm",
            "automation.act",
            "schedules.create",
            "schedules.list",
            "research.deep_run",
            "forge.create",
            "forge.upgrade",
            "forge.validate",
            "forge.enable",
        }:
            score += 0.5
        if item["name"] in {"forge.upgrade", "forge.validate"} and any(
            w in lowered for w in ("upgrade", "improve", "self-upgrade", "fix plugin", "update plugin")
        ):
            score += 6.0
        # Keep Playwright MCP for real web-page/DOM/URL automation (not bare desktop-app launch requests)
        if str(item["name"]).startswith("mcp:playwright:") and not re.search(
            r"(https?://|www\.|\.[a-z]{2,4}\b|\b(website|webpage|web page|site|page|url|link|scrape|crawl|form|dom|playwright|login|navigate|tab)\b)",
            lowered,
        ):
            score -= 6.0
        scored.append((score, -idx, item))

    scored.sort(reverse=True)
    # Always pin the 7 universal core tools (when permitted), plus up to 3 dynamically scored specialists (<= 10 total).
    pinned_items: list[dict[str, Any]] = []
    pinned_names: set[str] = set()
    by_perm_name = {str(item["name"]): item for item in all_tools}
    for pname in _PINNED_UNIVERSAL_TOOLS:
        if pname in by_perm_name:
            pinned_items.append(by_perm_name[pname])
            pinned_names.add(pname)
    cap = max(len(pinned_items) + 3, int(limit or default_limit))
    cap = min(cap, 10)
    dynamic_items = [item for _, _, item in scored if str(item["name"]) not in pinned_names]
    return [*pinned_items, *dynamic_items[: max(0, cap - len(pinned_items))]]

def sync_dynamic_catalog(self) -> None:
    """Refresh capability registry from the current catalog before a run."""
    dynamic = getattr(self, "dynamic", None)
    if dynamic is None:
        return
    try:
        catalog = self.catalog()
        specs: dict[str, Any] = {}
        reg = self.registry
        if reg is not None:
            plugins = getattr(reg, "plugins", None) or {}
            failures = getattr(reg, "failures", None) or {}
            for pname, plugin in plugins.items():
                if pname in failures:
                    continue
                try:
                    tool_specs = list(plugin.tools())
                except Exception:  # noqa: BLE001
                    continue
                for spec in tool_specs:
                    name = str(getattr(spec, "name", "") or "")
                    if name:
                        specs[name] = spec
        dynamic.sync(catalog, specs)
    except Exception as exc:  # noqa: BLE001
        logger.debug("dynamic capability sync failed: %s", exc)
