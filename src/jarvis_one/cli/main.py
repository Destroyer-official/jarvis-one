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
    import uvicorn

    from jarvis_one.platform.settings import load_settings

    settings = load_settings()
    gateway = settings.get("gateway") or {}
    host = args.host or gateway.get("host", "127.0.0.1")
    port = int(args.port or gateway.get("port", 8000))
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
        )
    except BackupError as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1
    if result.get("dry_run"):
        print(f"dry run: {result['files']} file(s), {result['conflicts']} conflict(s)")
    else:
        print(f"restored {result['files']} file(s) into {result['root']}")
    return 0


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
    restore.add_argument("--dry-run", action="store_true")
    restore.add_argument("--yes", action="store_true", help="skip confirmation")
    restore.set_defaults(func=_cmd_restore)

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
