"""
Real OS-level acceptance test (explicit opt-in, local machine).

Exercises the actual host: system info, processes, disks, network, user,
installed/running apps, a clipboard round-trip (original text saved and
restored), autostart set/get/remove (prior state restored), a real argv
shell echo through the plugin, a real scheduler job executing `system.info`
through the plugin registry, a power dry-run plan, and a desktop
notification. Nothing is downloaded and no power action is executed.

    $env:JARVIS_ACCEPT_SYSTEM='1'
    artifacts\\venv\\Scripts\\python.exe scripts\\acceptance\\test_system_real.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

OPT_IN = "JARVIS_ACCEPT_SYSTEM"
FAILURES: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


async def run() -> int:
    if os.environ.get(OPT_IN) != "1":
        print(f"SKIP: set {OPT_IN}=1 to run the real OS-level acceptance test")
        return 0

    from jarvis_one.platform import system_ops
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.platform.registry import PluginRegistry
    from jarvis_one.plugins.system_os.plugin import SystemOSPlugin
    from jarvis_one.plugins.system_scheduler.plugin import SystemSchedulerPlugin

    tmp_dir = Path(tempfile.mkdtemp(prefix="jarvis-system-accept-"))
    settings = {
        "system_os": {"enabled": True, "require_approval": True},
        "system_scheduler": {
            "enabled": True,
            "require_approval": True,
            "file": str(tmp_dir / "schedules.json"),
            "audit_log": str(tmp_dir / "scheduler_audit.jsonl"),
            "poll_seconds": 60,
        },
    }
    ctx = PluginContext(settings=settings, events=EventBus())
    registry = PluginRegistry(ctx)  # wires ctx.tool_resolver / tool_runner
    registry.discover()

    system_plugin = SystemOSPlugin()
    await system_plugin.setup(ctx)
    scheduler = SystemSchedulerPlugin()
    await scheduler.setup(ctx)

    try:
        # ── read-only views ─────────────────────────────────────────────
        info = await system_plugin._tool_info()
        check("system.info", bool(info.get("os")), str(info.get("reason", "")))
        print(f"       {info.get('os')} {info.get('os_release')} · {info.get('hostname')} · user {info.get('username')}")

        processes = await system_plugin._tool_processes(limit=5)
        check("system.processes", processes.get("available") is True and len(processes.get("processes", [])) > 0)

        disks = await system_plugin._tool_disks()
        check("system.disks", disks.get("available") is True and len(disks.get("disks", [])) > 0)

        network = await system_plugin._tool_network()
        check("system.network", network.get("available") is True)

        user = await system_plugin._tool_user()
        check("system.user", bool(user.get("username")))

        installed = await system_plugin._tool_apps_installed(limit=20)
        check("system.apps_installed", installed.get("available") is True,
              str(installed.get("reason", "")))
        print(f"       {installed.get('count')} installed app(s) sampled via {installed.get('source')}")

        running = await system_plugin._tool_apps_running(limit=20)
        check("system.apps_running", running.get("available") is True,
              str(running.get("reason", "")))
        print(f"       {len(running.get('windows', []))} running window(s)/process(es) via {running.get('source')}")

        # ── clipboard round-trip (restore original afterwards) ──────────
        original = system_ops.clipboard_read()
        if original.get("available"):
            marker = f"JARVIS_CLIP_{uuid.uuid4().hex[:8]}"
            written = await system_plugin._tool_clipboard_write(text=marker, approved=True)
            back = system_ops.clipboard_read()
            check("system.clipboard_write+read", written.get("available") is True and marker in (back.get("text") or ""))
            restored = system_ops.clipboard_write(original.get("text") or "")
            check("system.clipboard_restored", restored.get("available") is True)
        else:
            print(f"NOTE: clipboard unavailable here ({original.get('reason')}); skipped round-trip")

        # ── autostart round-trip (restore prior state) ──────────────────
        before = await system_plugin._tool_autostart_get()
        was_installed = bool(before.get("installed"))
        set_result = await system_plugin._tool_autostart_set(approved=True)
        mid = await system_plugin._tool_autostart_get()
        check("system.autostart_set", set_result.get("available") is True and mid.get("installed") is True,
              str(set_result.get("reason", "")))
        removed = await system_plugin._tool_autostart_remove(approved=True)
        after = await system_plugin._tool_autostart_get()
        check("system.autostart_remove", removed.get("available") is True and after.get("installed") is False)
        if was_installed:
            await system_plugin._tool_autostart_set(approved=True)
            print("       restored pre-existing autostart entry")

        # ── real shell echo (argv, no shell) ────────────────────────────
        shell = await system_plugin._tool_shell(
            argv=[sys.executable, "-c", "print('JARVIS_SHELL_OK')"],
            approved=True,
            timeout=30,
        )
        check("system.shell", shell.get("ok") is True and "JARVIS_SHELL_OK" in (shell.get("stdout") or ""),
              str(shell.get("stderr") or shell.get("reason") or ""))

        # ── power dry run (never executed) ──────────────────────────────
        plan = await system_plugin._tool_power(action="sleep", dry_run=True)
        check("system.power_dry_run", plan.get("decision") == "dry_run" and bool(plan.get("argv")))

        # ── scheduler executing a real tool through the registry ────────
        created = await scheduler._tool_create(
            name="acceptance-info",
            tool="system.info",
            schedule={"kind": "interval", "seconds": 3600},
            arguments={},
            approved=True,
        )
        if created.get("allowed"):
            job_id = created["job"]["id"]
            ran = await scheduler._tool_run_now(job_id=job_id, approved=True)
            job = ran.get("job") or {}
            check("schedules.run_now(system.info)", job.get("last_status") == "ok",
                  str(job.get("last_result_summary", ""))[:200])
            deleted = await scheduler._tool_delete(job_id=job_id, approved=True)
            check("schedules.delete", deleted.get("allowed") is True)
        else:
            check("schedules.create", False, str(created.get("reason", "")))

        # ── desktop notification ────────────────────────────────────────
        notified = await system_plugin._tool_notify(
            title="JARVIS ONE",
            message="System acceptance test notification",
            approved=True,
        )
        check("system.notify", notified.get("available") is True,
              str(notified.get("reason", "")))
        if notified.get("available"):
            print(f"       via {notified.get('mechanism')}")
    finally:
        await scheduler.teardown()
        await system_plugin.teardown()

    if FAILURES:
        print(f"\nFAIL: {len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("\nPASS: real OS-level acceptance complete")
    return 0


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
