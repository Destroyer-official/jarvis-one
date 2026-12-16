"""
Real Burp MCP acceptance test (explicit opt-in).

The synthetic MCP server in `scripts/dev/test_mcp_sse_client.py` verifies the
protocol. This script verifies a real Burp instance that exposes an MCP SSE
endpoint:

    $env:JARVIS_BURP_MCP_URL='http://127.0.0.1:9876/sse'
    artifacts\\venv\\Scripts\\python.exe scripts\\acceptance\\test_burp_real.py

It only lists tools and runs a local scope check; it never sends an active
request. All remote calls are approval-gated by the plugin.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

ENV = "JARVIS_BURP_MCP_URL"


async def run() -> int:
    url = os.environ.get(ENV, "").strip()
    if not url:
        print(f"SKIP: set {ENV} to a running Burp MCP SSE endpoint")
        return 0

    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.security_burp.plugin import BurpSecurityPlugin

    plugin = BurpSecurityPlugin()
    await plugin.setup(
        PluginContext(
            settings={
                "security_burp": {
                    "enabled": True,
                    "mcp_url": url,
                    "scope_file": "configs/security_scope.yaml",
                    "allow_active": False,
                    "require_approval": True,
                    "connect_timeout": 15.0,
                    "call_timeout": 30.0,
                }
            },
            events=EventBus(),
        )
    )

    try:
        status = await plugin._tool_status(probe=True)
        probe = status.get("probe") or {}
        if not probe.get("connected"):
            print(f"FAIL: Burp MCP probe failed: {probe.get('error') or status}")
            return 1
        print("PASS: connected to Burp MCP")

        listing = await plugin._tool_list_tools()
        tools = listing.get("tools") or []
        if not tools:
            print("FAIL: Burp MCP returned no tools")
            return 1
        print(f"PASS: Burp MCP exposed {len(tools)} tool(s)")

        scope = await plugin._tool_scope_check("http://127.0.0.1/")
        if not scope.get("in_scope", scope.get("allowed")):
            print(f"FAIL: localhost should be inside the default lab scope: {scope}")
            return 1
        print("PASS: scope policy allows the configured lab host")

        denied = await plugin._tool_scope_check("https://example.com/")
        if denied.get("in_scope", denied.get("allowed")):
            print(f"FAIL: out-of-scope host was allowed: {denied}")
            return 1
        print("PASS: scope policy denies an unlisted host")

        # Active calls must stay blocked without approval even if configured.
        blocked = await plugin._tool_call(tool="send_request", arguments={}, approved=False, dry_run=True)
        if blocked.get("allowed"):
            print(f"FAIL: active call was not gated: {blocked}")
            return 1
        print("PASS: active/write calls remain approval-gated")

        print(f"PASS: real Burp acceptance complete ({url})")
        return 0
    finally:
        client = plugin._client
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
