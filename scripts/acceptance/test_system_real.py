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
    from jarvis_one.plugins.system_monitor.plugin import SystemMonitorPlugin
    from jarvis_one.plugins.system_os.plugin import SystemOSPlugin
    from jarvis_one.plugins.system_scheduler.plugin import SystemSchedulerPlugin
    from jarvis_one.plugins.system_watcher.plugin import SystemWatcherPlugin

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

        # ── file operations in a sandbox under artifacts/ ───────────────
        import shutil

        sandbox = ROOT / "artifacts" / "tmp-system-accept"
        shutil.rmtree(sandbox, ignore_errors=True)
        sandbox.mkdir(parents=True)
        try:
            folder = sandbox / "bundle"
            made = await system_plugin._tool_mkdir(path=str(folder), approved=True)
            check("system.mkdir", made.get("ok") is True)
            original_file = folder / "note.txt"
            original_file.write_text("acceptance", encoding="utf-8")
            copied = await system_plugin._tool_file_copy(
                src=str(original_file), dst=str(folder / "note-copy.txt"), approved=True
            )
            check("system.file_copy", copied.get("ok") is True and (folder / "note-copy.txt").exists())
            archived = await system_plugin._tool_archive_create(
                src=str(folder), dst=str(sandbox / "bundle.zip"), approved=True
            )
            listed = await system_plugin._tool_archive_list(path=str(sandbox / "bundle.zip"))
            check(
                "system.archive_create+list",
                archived.get("ok") is True and set(listed.get("entries") or []) == {"note.txt", "note-copy.txt"},
                str(listed.get("reason", "")),
            )
            moved = await system_plugin._tool_file_move(
                src=str(folder / "note-copy.txt"), dst=str(folder / "moved.txt"), approved=True
            )
            check("system.file_move", moved.get("ok") is True and (folder / "moved.txt").exists())
            trashed = await system_plugin._tool_file_trash(path=str(folder / "moved.txt"), approved=True)
            check("system.file_trash", trashed.get("ok") is True and not (folder / "moved.txt").exists())
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)

        # ── wider inventory (read-only) ─────────────────────────────────
        startup = await system_plugin._tool_startup_items()
        check("system.startup_items", startup.get("available") is True)
        print(f"       {startup.get('count')} startup item(s)")

        services = await system_plugin._tool_services(limit=5)
        check("system.services", services.get("available") is True and services.get("count", 0) > 0,
              str(services.get("reason", "")))

        users = await system_plugin._tool_users(limit=5)
        check("system.users", users.get("available") is True and users.get("count", 0) > 0)

        wifi = await system_plugin._tool_wifi()
        print(f"       wifi: available={wifi.get('available')} ssid={wifi.get('ssid')} ({wifi.get('reason') or wifi.get('source')})")

        scheme = await system_plugin._tool_power_scheme()
        print(f"       power scheme: available={scheme.get('available')} {scheme.get('name') or scheme.get('percent') or scheme.get('reason')}")
        check("system.power_scheme", scheme.get("available") is True)

        logs = await system_plugin._tool_logs(name="")
        if logs.get("files"):
            tailed = await system_plugin._tool_logs(name=logs["files"][0], lines=3)
            check("system.logs", tailed.get("available") is True)
        else:
            print("NOTE: no log files to tail")

        appearance = await system_plugin._tool_appearance_get()
        check("system.appearance_get", appearance.get("available") is True)
        print(f"       appearance mode: {appearance.get('mode')}")

        volume = await system_plugin._tool_volume_get()
        print(f"       volume: available={volume.get('available')} ({volume.get('percent')}%) {volume.get('reason') or ''}")

        # ── registry read + user env round-trip (Windows) ───────────────
        if sys.platform == "win32":
            reg = await system_plugin._tool_registry_read(
                key_path=r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run", approved=True
            )
            check("system.registry_read", reg.get("available") is True, str(reg.get("reason", "")))
            env_name = "JARVIS_ACCEPT_ENV"
            await system_plugin._tool_env_set(name=env_name, value="accept-marker", approved=True)
            env_key = await system_plugin._tool_registry_read(key_path=r"HKCU\Environment", approved=True)
            env_names = {v["name"] for v in env_key.get("values", [])}
            check("system.env_set", env_name in env_names)
            await system_plugin._tool_env_set(name=env_name, value="", approved=True)
            env_after = await system_plugin._tool_registry_read(key_path=r"HKCU\Environment", approved=True)
            check("system.env_unset", env_name not in {v["name"] for v in env_after.get("values", [])})
        else:
            print("NOTE: registry/env sections are Windows-only")

        # ── monitor sampling ────────────────────────────────────────────
        monitor = SystemMonitorPlugin()
        await monitor.setup(
            PluginContext(
                settings={"system_monitor": {"enabled": False, "poll_seconds": 60}},
                events=EventBus(),
            )
        )
        sampled = await monitor._tool_sample_now()
        check("monitor.sample_now", sampled.get("available") is True and "cpu_percent" in (sampled.get("sample") or {}))
        await monitor.teardown()

        # ── folder watcher on a sandbox dir ─────────────────────────────
        import shutil as _shutil

        watch_dir = ROOT / "artifacts" / "tmp-watch-accept"
        _shutil.rmtree(watch_dir, ignore_errors=True)
        watch_dir.mkdir(parents=True)
        watcher = SystemWatcherPlugin()
        watcher_ctx = PluginContext(
            settings={
                "system_watcher": {
                    "enabled": False,
                    "require_approval": True,
                    "paths": [str(watch_dir)],
                    "notify_on_event": False,
                }
            },
            events=EventBus(),
        )
        await watcher.setup(watcher_ctx)
        try:
            started = await watcher._tool_start(approved=True)
            check("watcher.start", started.get("ok") is True, str(started.get("reason", "")))
            (watch_dir / "probe.txt").write_text("x", encoding="utf-8")
            seen = False
            for _ in range(24):
                await asyncio.sleep(0.35)
                events_now = await watcher._tool_events(limit=10)
                if any(e.get("name") == "probe.txt" for e in events_now.get("events", [])):
                    seen = True
                    break
            check("watcher.file_event", seen)
            stopped = await watcher._tool_stop(approved=True)
            check("watcher.stop", stopped.get("ok") is True)
        finally:
            await watcher.teardown()
            _shutil.rmtree(watch_dir, ignore_errors=True)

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
