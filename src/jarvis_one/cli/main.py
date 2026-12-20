"""
`jarvis` command-line interface.

    jarvis doctor            environment validation
    jarvis up                run the FastAPI gateway
    jarvis chat              interactive terminal shell
    jarvis status            kernel integration status
    jarvis smoke             doctor + kernel boot + route-table check
    jarvis backup [--out]    back up configs + data
    jarvis restore ARCHIVE   restore a backup (force optional)

All commands are local-first and never download models implicitly.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from jarvis_one import __version__


def _cmd_doctor(args: argparse.Namespace) -> int:
    from jarvis_one.cli import doctor

    checks = doctor.run_checks()
    required = [check for check in checks if not check[1] and not check[3]]
    if args.json:
        print(
            json.dumps(
                [
                    {"label": label, "ok": ok, "message": message, "optional": optional}
                    for label, ok, message, optional in checks
                ],
                indent=2,
            )
        )
    else:
        print("=" * 64)
        print(f"JARVIS ONE {__version__} — environment check")
        print("=" * 64)
        for label, ok, message, optional in checks:
            marker = "PASS" if ok else ("FAIL (optional)" if optional else "FAIL")
            print(f"  [{marker}] {label}: {message}")
        print("=" * 64)
        if required:
            print(f"\n{len(required)} required check(s) failed — fix these before booting.")
        else:
            print("\nAll required checks passed. Ready to boot JARVIS ONE.")
    return 1 if required else 0


def _cmd_up(args: argparse.Namespace) -> int:
    import os
    import uvicorn

    if getattr(args, "profile", None):
        os.environ["JARVIS_PROFILE"] = str(args.profile).strip()

    from jarvis_one.gateway.state import validate_bind_auth
    from jarvis_one.platform.settings import load_settings

    settings = load_settings()
    gateway = settings.get("gateway") or {}
    host = args.host or gateway.get("host", "127.0.0.1")
    port = int(args.port or gateway.get("port", 8000))
    try:
        validate_bind_auth(str(host))
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Starting JARVIS ONE {__version__} gateway on http://{host}:{port}")
    uvicorn.run(
        "jarvis_one.gateway.app:app",
        host=host,
        port=port,
        reload=args.reload,
        log_level=args.log_level,
    )
    return 0


def _cmd_chat(_: argparse.Namespace) -> int:
    from jarvis_one.cli.shell import JarvisShell

    JarvisShell().cmdloop()
    return 0


def _cmd_status(_: argparse.Namespace) -> int:
    from jarvis_one.core.final_integration import FinalSystemIntegration
    from jarvis_one.platform.paths import ensure_runtime_dirs

    ensure_runtime_dirs()
    status = FinalSystemIntegration().integrate_all_components()
    print(f"JARVIS ONE {__version__}")
    print(f"  Integrated : {'yes' if status.is_integrated else 'partial'}")
    print(f"  Modules    : {status.integrated_modules}/{status.total_modules}")
    print(f"  Failed     : {', '.join(status.failed_modules) or 'none'}")
    print(f"  Imports    : {len(status.import_failures)} issue(s)")
    return 0


def _cmd_smoke(_: argparse.Namespace) -> int:
    """Fast, side-effect-free acceptance check."""
    failures = 0

    def check(label: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))
        if not ok:
            failures += 1

    print(f"JARVIS ONE {__version__} — smoke test")
    from jarvis_one.cli import doctor

    checks = doctor.run_checks()
    required_failures = [c for c in checks if not c[1] and not c[3]]
    check("doctor", not required_failures, f"{len(required_failures)} required failure(s)")

    from jarvis_one.core.final_integration import FinalSystemIntegration

    status = FinalSystemIntegration().integrate_all_components()
    check("kernel boot", status.integrated_modules > 0, f"{status.integrated_modules}/{status.total_modules} modules")

    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.platform.registry import PluginRegistry
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.settings import load_settings

    registry = PluginRegistry(PluginContext(settings=load_settings(), events=EventBus()))
    discovered = registry.discover()
    check("plugin discovery", len(discovered) >= 8, f"{len(discovered)} plugins")

    from jarvis_one.gateway.app import app

    paths = app.openapi().get("paths", {})
    check("gateway routes", "/api/health" in paths and "/api/chat" in paths, f"{len(paths)} routes")
    return 1 if failures else 0


def _cmd_backup(args: argparse.Namespace) -> int:
    from jarvis_one.platform.backup import BackupError, create_backup

    try:
        result = create_backup(
            args.output,
            include_models=args.include_models,
            include_corpus=not args.no_corpus,
        )
    except BackupError as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"backup written: {result['path']}")
    print(f"  files : {result['files']}")
    print(f"  size  : {result['bytes'] / 1024 / 1024:.2f} MiB")
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    from jarvis_one.platform.backup import BackupError, restore_backup

    if not args.yes and not args.dry_run:
        print("Restore will overwrite files when --force is used.")
        answer = input("Continue? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("cancelled")
            return 1
    try:
        result = restore_backup(
            args.archive,
            force=args.force,
            dry_run=args.dry_run,
            safety_snapshot=not getattr(args, "no_safety_snapshot", False),
        )
    except BackupError as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1
    if result.get("dry_run"):
        print(f"dry run: {result['files']} file(s), {result['conflicts']} conflict(s)")
    else:
        print(f"restored {result['files']} file(s) into {result['root']}")
        if result.get("verified"):
            print("integrity: sha256 verified")
        if result.get("safety_snapshot"):
            print(f"safety snapshot: {result['safety_snapshot']}")
    return 0


def _cmd_system(args: argparse.Namespace) -> int:
    from jarvis_one.platform import system_ops

    topic = args.topic
    try:
        if topic == "info":
            payload = system_ops.get_system_info()
        elif topic == "processes":
            payload = system_ops.list_processes(limit=args.limit, name=args.name or None)
        elif topic == "apps":
            payload = (
                system_ops.running_windows(limit=args.limit)
                if args.running
                else system_ops.installed_apps(limit=args.limit)
            )
        elif topic == "disks":
            payload = system_ops.list_disks()
        elif topic == "network":
            payload = system_ops.network_info()
        elif topic == "user":
            payload = system_ops.user_info()
        else:  # pragma: no cover - argparse restricts choices
            payload = {"available": False, "reason": f"unknown topic {topic!r}"}
    except Exception as exc:  # noqa: BLE001
        print(f"system {topic} failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    elif topic == "info":
        print(f"JARVIS ONE {__version__} — system info")
        print(f"  OS       : {payload.get('os')} {payload.get('os_release')} ({payload.get('arch')})")
        print(f"  Python   : {payload.get('python')}  executable: {payload.get('executable')}")
        print(f"  Host     : {payload.get('hostname')}  user: {payload.get('username')}")
        cpu = payload.get("cpu") or {}
        print(f"  CPU      : {cpu.get('logical')} logical cores, {cpu.get('percent')}% busy")
        mem = payload.get("memory") or {}
        if mem:
            print(f"  Memory   : {mem.get('percent')}% used of {mem.get('total', 0) // (1024 ** 3)} GiB")
        disk = payload.get("disk") or {}
        if disk:
            print(f"  Disk {disk.get('path')}: {disk.get('percent')}% used, {disk.get('free', 0) // (1024 ** 3)} GiB free")
        if payload.get("uptime_seconds") is not None:
            print(f"  Uptime   : {payload['uptime_seconds'] // 3600}h {(payload['uptime_seconds'] % 3600) // 60}m")
        battery = payload.get("battery")
        if battery:
            print(f"  Battery  : {battery['percent']}% ({'plugged' if battery['plugged'] else 'on battery'})")
    elif topic == "processes":
        for proc in payload.get("processes", []):
            print(
                f"  {proc['pid']:>7}  {proc['memory_percent']:.1f}% mem  "
                f"{str(proc['name'])[:40]:40} {proc.get('username') or ''}"
            )
        if not payload.get("available"):
            print(f"  unavailable: {payload.get('reason')}")
    elif topic == "apps":
        key = "windows" if args.running else "apps"
        for item in payload.get(key, []):
            label = item.get("title") or item.get("name") or ""
            print(f"  {label}  {item.get('publisher') or item.get('pid') or ''}")
        if not payload.get("available"):
            print(f"  unavailable: {payload.get('reason')}")
    elif topic == "disks":
        for disk in payload.get("disks", []):
            print(
                f"  {disk['mountpoint']:24} {disk.get('fstype') or '':10} "
                f"{disk.get('percent')}% used, {disk.get('free', 0) // (1024 ** 3)} GiB free"
            )
        if not payload.get("available"):
            print(f"  unavailable: {payload.get('reason')}")
    elif topic == "network":
        print(f"  host: {payload.get('hostname')} ({payload.get('host_address')})")
        for iface, addrs in (payload.get("interfaces") or {}).items():
            ips = ", ".join(a["address"] for a in addrs)
            print(f"  {iface}: {ips}")
    elif topic == "user":
        print(f"  user: {payload.get('username')} uid={payload.get('uid')} gid={payload.get('gid')}")
        print(f"  home: {payload.get('home')} shell: {payload.get('shell')}")
        print(f"  cwd : {payload.get('cwd')} locale: {payload.get('locale')} tz: {payload.get('timezone')}")
    return 0 if payload.get("available", True) else 1


def _cmd_service(args: argparse.Namespace) -> int:
    from jarvis_one.platform import system_ops

    if args.action == "status":
        status = system_ops.service_status()
        if args.json:
            print(json.dumps(status, indent=2, default=str))
        else:
            print(f"JARVIS ONE {__version__} — background service")
            print(f"  mechanism: {status.get('mechanism')}")
            print(f"  installed: {'yes' if status.get('installed') else 'no'}")
            if status.get("path"):
                print(f"  path     : {status['path']}")
            if status.get("task_name"):
                print(f"  task     : {status['task_name']}")
            if status.get("winservice_name"):
                state = status.get("winservice_state") or ("installed" if status.get("winservice_installed") else "not installed")
                print(f"  service  : {status['winservice_name']} ({state})")
            if status.get("reason"):
                print(f"  note     : {status['reason']}")
        return 0 if status.get("available") else 1

    plan = system_ops.service_plan(
        action="install" if args.action == "install" else "uninstall",
        winservice=bool(getattr(args, "winservice", False)),
    )
    if not plan.get("available"):
        print(f"service {args.action} unavailable: {plan.get('reason')}", file=sys.stderr)
        return 1
    if not args.execute:
        print(f"dry run — service {args.action} plan ({plan['mechanism']}):")
        print(f"  command: {' '.join(plan['command'])}")
        for spec in plan.get("files", []):
            verb = "remove" if spec.get("remove") else "write"
            print(f"  {verb} file: {spec['path']}")
            if spec.get("content"):
                for line in spec["content"].splitlines()[:12]:
                    print(f"    | {line}")
        for argv in plan.get("commands", []):
            print(f"  run: {' '.join(argv)}")
        print("Re-run with --execute to apply.")
        return 0

    result = system_ops.service_apply(plan)
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(f"service {args.action}: {'ok' if result['ok'] else 'FAILED'} ({plan['mechanism']})")
        for entry in result.get("results", []):
            if "fallback" in entry:
                fb = entry.get("result") or {}
                print(f"  fallback autostart: installed={fb.get('installed')} {fb.get('reason') or ''}")
            elif "argv" in entry:
                line = f"  {' '.join(entry['argv'])} -> rc={entry.get('returncode', entry.get('error'))}"
                if entry.get("stderr"):
                    line += f" ({entry['stderr'].strip()[:120]})"
                print(line)
            else:
                print(f"  {entry}")
    return 0 if result.get("ok") else 1


def _cmd_mcp(args: argparse.Namespace) -> int:
    if args.transport == "stdio" and not getattr(args, "standalone", False):
        from jarvis_one.platform.brain_mcp_server import DEFAULT_MCP_PORT, run_stdio_forwarder

        port = args.port if args.port is not None else DEFAULT_MCP_PORT
        url = f"http://{args.host}:{port}/mcp"
        return int(run_stdio_forwarder(url=url))

    from jarvis_one.platform.mcp_server import main as mcp_main

    mcp_args = ["--transport", args.transport]
    if args.transport != "stdio":
        port = args.port if args.port is not None else 8766
        mcp_args += ["--host", args.host, "--port", str(port)]
    return int(mcp_main(mcp_args))


def _cmd_commandbar(args: argparse.Namespace) -> int:
    from jarvis_one.desktop.hotkey_bar import run_hotkey_bar

    return int(run_hotkey_bar(gateway_url=args.url))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jarvis",
        description="JARVIS ONE — unified local-first AI platform",
    )
    parser.add_argument("--version", action="version", version=f"JARVIS ONE {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    doctor = subparsers.add_parser("doctor", help="check the local environment")
    doctor.add_argument("--json", action="store_true", help="machine-readable output")
    doctor.set_defaults(func=_cmd_doctor)

    up = subparsers.add_parser("up", help="run the gateway")
    up.add_argument("--host")
    up.add_argument("--port", type=int)
    up.add_argument("--profile", help="optional config profile under configs/profiles/ (e.g. assistant)")
    up.add_argument("--reload", action="store_true")
    up.add_argument("--log-level", default="info")
    up.set_defaults(func=_cmd_up)

    chat = subparsers.add_parser("chat", help="interactive terminal shell")
    chat.set_defaults(func=_cmd_chat)

    status = subparsers.add_parser("status", help="kernel integration status")
    status.set_defaults(func=_cmd_status)

    smoke = subparsers.add_parser("smoke", help="doctor + kernel + routes smoke test")
    smoke.set_defaults(func=_cmd_smoke)

    backup = subparsers.add_parser("backup", help="back up configs + data")
    backup.add_argument("--output", "-o")
    backup.add_argument("--include-models", action="store_true", help="include model weights")
    backup.add_argument("--no-corpus", action="store_true", help="skip data/corpus")
    backup.set_defaults(func=_cmd_backup)

    restore = subparsers.add_parser("restore", help="restore a backup archive")
    restore.add_argument("archive")
    restore.add_argument("--force", action="store_true", help="overwrite existing files")
    restore.add_argument("--no-safety-snapshot", action="store_true", help="skip the pre-restore safety snapshot")
    restore.add_argument("--dry-run", action="store_true")
    restore.add_argument("--yes", action="store_true", help="skip confirmation")
    restore.set_defaults(func=_cmd_restore)

    system = subparsers.add_parser("system", help="OS-level information (read-only)")
    system.add_argument(
        "topic",
        choices=["info", "processes", "apps", "disks", "network", "user"],
        help="which system view to print",
    )
    system.add_argument("--limit", type=int, default=50, help="max rows (processes/apps)")
    system.add_argument("--name", help="filter processes by name substring")
    system.add_argument("--running", action="store_true", help="for apps: running windows instead of installed")
    system.add_argument("--json", action="store_true", help="machine-readable output")
    system.set_defaults(func=_cmd_system)

    service = subparsers.add_parser("service", help="install/uninstall the per-user background gateway service")
    service.add_argument("action", choices=["status", "install", "uninstall"])
    service.add_argument("--execute", action="store_true", help="apply the plan (default is a dry run)")
    service.add_argument("--winservice", action="store_true", help="Windows: true Service via sc.exe (requires elevation) instead of per-user logon startup")
    service.add_argument("--json", action="store_true", help="machine-readable output for status/apply")
    service.set_defaults(func=_cmd_service)

    mcp = subparsers.add_parser("mcp", help="connect to the single-owner Brain MCP server (thin stdio forwarder by default)")
    mcp.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    mcp.add_argument("--host", default="127.0.0.1")
    mcp.add_argument("--port", type=int, default=None, help="defaults to 8765 for Brain MCP stdio forwarder, 8766 for standalone HTTP")
    mcp.add_argument("--standalone", action="store_true", help="run legacy standalone MCP server instead of forwarding to 127.0.0.1:8765/mcp")
    mcp.set_defaults(func=_cmd_mcp)

    commandbar = subparsers.add_parser("commandbar", help="Windows global hotkey Command Bar (Ctrl+Alt+J) & Kill Switch (Ctrl+Alt+K)")
    commandbar.add_argument("--url", default="http://127.0.0.1:8000")
    commandbar.set_defaults(func=_cmd_commandbar)

    def _cmd_desktop(args: argparse.Namespace) -> int:
        import json as _json  # noqa: PLC0415
        from jarvis_one.desktop.six_clocks import SixClockProfiler, format_clocks_table, run_local_bench  # noqa: PLC0415

        if args.desktop_action == "replay":
            prof = SixClockProfiler()
            rid, recs = prof.last_run_records()
            print(format_clocks_table(recs, run_id=rid))
            return 0
        if args.desktop_action == "bench":
            res = run_local_bench()
            print(_json.dumps(res, indent=2))
            return 0
        print("Use: jarvis desktop replay | bench")
        return 1

    desktop_p = subparsers.add_parser("desktop", help="Hyperdrive desktop telemetry & local benchmarks")
    desktop_p.add_argument("desktop_action", choices=["replay", "bench"])
    desktop_p.set_defaults(func=_cmd_desktop)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
