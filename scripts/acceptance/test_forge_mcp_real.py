"""
Real self-creation + MCP acceptance test (explicit opt-in).

Proves the whole loop on the live tree:
  1. forge.create (template) scaffolds `echo_probe`, validates it in a
     subprocess, and registers it disabled in configs/plugins.yaml.
  2. The generated plugin's own pytest file passes when run for real.
  3. A fresh PluginRegistry discovers it and `echo_probe.ping` answers.
  4. forge.enable/disable flips its config entry.
  5. A real MCP stdio client lists tools (incl. echo_probe.ping), calls it,
     calls safe `system.info`, and sees `system.shell` refused by policy.
  6. forge.create (llm) drafts `beacon_llm` via the local model router —
     either it validates and exists, or it is rejected + rolled back with
     the validation errors reported (both are PASS for the pipeline;
     a missing router/backend is a NOTE skip).
  7. Everything is removed again; config and tree are left clean.

    $env:JARVIS_ACCEPT_FORGE='1'
    artifacts\\venv\\Scripts\\python.exe scripts\\acceptance\\test_forge_mcp_real.py
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

OPT_IN = "JARVIS_ACCEPT_FORGE"
FAILURES: list[str] = []
TEMPLATE_NAME = "echo_probe"
LLM_NAME = "beacon_llm"


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


async def _mcp_exercise() -> dict:
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jarvis_one.cli.main", "mcp"],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONPATH": "src"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=180)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            names = [t.name for t in listed.tools]
            ping = await asyncio.wait_for(
                session.call_tool("echo_probe.ping", {"message": "mcp-hello"}), timeout=60
            )
            ping_payload = json.loads(ping.content[0].text) if ping.content else {}
            info = await asyncio.wait_for(session.call_tool("system.info", {}), timeout=120)
            info_payload = json.loads(info.content[0].text) if info.content else {}
            shell = await asyncio.wait_for(
                session.call_tool("system.shell", {"argv": ["echo", "hi"]}), timeout=60
            )
            shell_payload = json.loads(shell.content[0].text) if shell.content else {}
            return {"names": names, "ping": ping_payload, "info": info_payload, "shell": shell_payload}


async def run() -> int:
    if os.environ.get(OPT_IN) != "1":
        print(f"SKIP: set {OPT_IN}=1 to run the real forge + MCP acceptance test")
        return 0

    from jarvis_one.platform import plugin_forge as forge_ops
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.model_router import ModelRouter
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.platform.registry import PluginRegistry
    from jarvis_one.platform.settings import load_settings
    from jarvis_one.plugins.plugin_forge.plugin import PluginForgePlugin

    settings = load_settings()
    ctx = PluginContext(
        settings={
            **settings,
            "plugin_forge": {
                "enabled": True,
                "require_approval": True,
                "llm_attempts": 1,
                "llm_max_tokens": 800,
            },
        },
        events=EventBus(),
        models=ModelRouter(settings),
    )
    forge = PluginForgePlugin()
    await forge.setup(ctx)

    created_llm = False
    try:
        # clean slate if a previous crashed run left artefacts
        for leftover in (TEMPLATE_NAME, LLM_NAME):
            if (ROOT / "src/jarvis_one/plugins" / leftover).exists():
                forge_ops.remove_plugin(
                    leftover,
                    plugins_dir=forge.plugins_dir,
                    config_path=forge.config_path,
                    tests_dir=forge.tests_dir,
                )

        audit0 = await forge._tool_audit()
        check("forge.audit_before", TEMPLATE_NAME not in {p["name"] for p in audit0.get("plugins", [])})

        # 1) template create
        created = await forge._tool_create(
            name=TEMPLATE_NAME,
            description="Echo probe created by acceptance test",
            category="probe",
            mode="template",
            approved=True,
        )
        check("forge.create(template)", created.get("ok") is True, str(created.get("errors") or created.get("reason") or ""))
        if created.get("ok"):
            check("forge.created_disabled", created.get("enabled") is False)
            cfg_text = forge.config_path.read_text(encoding="utf-8")
            check("forge.config_registered_disabled", f"{TEMPLATE_NAME}:" in cfg_text)

        # 2) generated tests pass for real
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", f"tests/unit/test_{TEMPLATE_NAME}_plugin.py", "-q"],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": "src"},
            capture_output=True,
            text=True,
            timeout=300,
        )
        check("generated_plugin_tests", proc.returncode == 0, (proc.stdout + proc.stderr)[-400:])

        # 3) fresh registry discovers + calls it
        importlib.invalidate_caches()
        registry = PluginRegistry(PluginContext(settings=settings, events=EventBus(), models=ctx.models))
        discovered = registry.discover()
        check("registry_discovers_forged", TEMPLATE_NAME in discovered)
        ping_result = await registry.run_tool(f"{TEMPLATE_NAME}.ping", message="registry-hello")
        check("registry_ping", (ping_result or {}).get("pong") is True and ping_result.get("echo") == "registry-hello")

        # 4) enable/disable flips config
        enabled = await forge._tool_enable(name=TEMPLATE_NAME, approved=True)
        check("forge.enable", enabled.get("enabled") is True)
        disabled = await forge._tool_disable(name=TEMPLATE_NAME, approved=True)
        check("forge.disable", disabled.get("enabled") is False)
        await forge._tool_enable(name=TEMPLATE_NAME, approved=True)

        # 5) MCP stdio round-trip against the live tree
        mcp_result = await _mcp_exercise()
        check("mcp.list_tools", f"{TEMPLATE_NAME}.ping" in mcp_result["names"] and "system.info" in mcp_result["names"])
        check("mcp.call_forged_ping", mcp_result["ping"].get("pong") is True and mcp_result["ping"].get("echo") == "mcp-hello",
              str(mcp_result["ping"])[:200])
        check("mcp.call_system_info", mcp_result["info"].get("available") is True)
        check("mcp.shell_blocked", mcp_result["shell"].get("decision") == "blocked_policy",
              str(mcp_result["shell"])[:200])
        await forge._tool_disable(name=TEMPLATE_NAME, approved=True)

        # 6) LLM-drafted plugin via the local router (GGUF on this machine)
        llm_result = await forge._tool_create(
            name=LLM_NAME,
            description="A beacon plugin whose beacon ping returns pong with a counter that increments each call",
            category="beacon",
            mode="llm",
            approved=True,
        )
        if llm_result.get("available") is False:
            print(f"NOTE: LLM forge skipped ({llm_result.get('reason')})")
        elif llm_result.get("ok"):
            created_llm = True
            check("forge.create(llm)", True)
            print(f"       llm plugin validated on attempt {llm_result.get('attempt')}")
        else:
            rolled_back = llm_result.get("rolled_back") is True and not (
                ROOT / "src/jarvis_one/plugins" / LLM_NAME
            ).exists()
            check("forge.create(llm) rejected+rolled_back", rolled_back,
                  f"errors={llm_result.get('errors')} reason={llm_result.get('reason')}")
            print(f"       llm draft rejected safely: {llm_result.get('errors')}")

        # 7) sync_config repairs drift once, then is idempotent. (On this
        # tree the first sync legitimately registers vad/wake_word, which
        # were missing from plugins.yaml; they ignore the enabled flag.)
        sync = await forge._tool_sync_config(approved=True)
        sync_again = await forge._tool_sync_config(approved=True)
        check(
            "forge.sync_config_idempotent",
            sync.get("allowed") is True and sync_again.get("added") == [],
            f"first={sync.get('added')} second={sync_again.get('added')}",
        )

        # 8) self-improving tests: forge a smoke test for system_monitor.
        # The generated file is kept if it passes (it joins the suite).
        tests_result = await forge._tool_create_tests(name="system_monitor", approved=True)
        if tests_result.get("ok"):
            check("forge.create_tests(system_monitor)", True)
            print(f"       generated smoke test kept at {tests_result.get('path')}")
        elif "already exists" in str(tests_result.get("reason", "")):
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/unit/test_system_monitor_plugin.py", "-q"],
                cwd=str(ROOT),
                env={**os.environ, "PYTHONPATH": "src"},
                capture_output=True,
                text=True,
                timeout=300,
            )
            check("forge.create_tests(existing passes)", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        else:
            check("forge.create_tests(system_monitor)", False, str(tests_result.get("pytest_tail") or tests_result.get("reason") or "")[:300])
    finally:
        # cleanup: remove everything the acceptance created
        for leftover in (TEMPLATE_NAME, LLM_NAME):
            try:
                forge_ops.remove_plugin(
                    leftover,
                    plugins_dir=forge.plugins_dir,
                    config_path=forge.config_path,
                    tests_dir=forge.tests_dir,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"NOTE: cleanup of {leftover} reported {exc}")
        await forge.teardown()

    package_gone = not (ROOT / "src/jarvis_one/plugins" / TEMPLATE_NAME).exists()
    config_text = forge.config_path.read_text(encoding="utf-8")
    check("cleanup_package_and_config", package_gone and f"{TEMPLATE_NAME}:" not in config_text)

    if FAILURES:
        print(f"\nFAIL: {len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("\nPASS: real forge + MCP acceptance complete")
    return 0


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
