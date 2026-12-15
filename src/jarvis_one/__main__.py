#!/usr/bin/env python3
"""
JARVIS ONE — main entry point.

Usage:
    python -m jarvis_one
    python src/jarvis_one/__main__.py

Phase 1: boots the kernel, integrates available modules, prints honest status.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path

# Allow `python src/jarvis_one/__main__.py` from a source checkout.
SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jarvis_one.core.final_integration import FinalSystemIntegration
from jarvis_one.platform.paths import ensure_runtime_dirs, LOG_DIR
from jarvis_one.platform.settings import load_settings


def setup_logging(settings: dict) -> None:
    """Configure logging to both console and file."""
    log_dir = Path(settings.get("paths", {}).get("data", "data")) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "jarvis.log"

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        handlers=[
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
            ),
            logging.StreamHandler(sys.stderr),
        ],
        force=True,
    )


def print_banner() -> None:
    ascii_art = """
      ██╗ █████╗ ██████╗ ██╗   ██╗██╗███████╗
      ██║██╔══██╗██╔══██╗██║   ██║██║██╔════╝
      ██║███████║██████╔╝██║   ██║██║██████╗
  ██    ██║██╔══██║██╔══██╗╚██╗ ██╔╝██║╚════██║
  ███████║██║  ██║██║  ██║ ╚███╔╝ ██║███████║
      ╚═╝╚═╝  ╚═╝╚═══╝ ╚═╝  ╚══╝ ╚═╝╚══════╝
  =========================================
   JARVIS ONE — Unified Local AI Platform
  =========================================
"""
    print(ascii_art)


def main() -> int:
    settings = load_settings()
    setup_logging(settings)
    logger = logging.getLogger("jarvis_one")

    ensure_runtime_dirs()
    print_banner()

    logger.info("JARVIS ONE boot starting")
    print("Initializing JARVIS ONE kernel...\n")

    # Phase 1: Integrate available modules
    print("[1/2] Integrating kernel modules...")
    integration = FinalSystemIntegration()
    status = integration.integrate_all_components()

    if status.is_integrated:
        print("      ✓ All available modules integrated.\n")
    else:
        print(
            f"      ⚠ {status.integrated_modules}/{status.total_modules} modules loaded. "
            "Continuing with available modules.\n"
        )
        logger.warning("Partial integration: %d/%d modules", status.integrated_modules, status.total_modules)

    # Phase 2: Print honest status
    print("[2/2] System status")
    print("=" * 50)
    print(f"  Integrated : {'yes' if status.is_integrated else 'partial'}")
    print(f"  Modules    : {status.integrated_modules}/{status.total_modules}")
    print(f"  Log file   : {LOG_DIR / 'jarvis.log'}")
    if status.failed_modules:
        print(f"  Failed     : {', '.join(status.failed_modules)}")
    if status.import_failures:
        print(f"  Import issues: {len(status.import_failures)} (see log for details)")
    print("=" * 50)

    logger.info(
        "Boot complete: integrated=%s modules=%d/%d",
        status.is_integrated,
        status.integrated_modules,
        status.total_modules,
    )

    print("\nJARVIS ONE kernel is online.")
    print("Next: run 'jarvis doctor' for environment checks.")
    print("      (Phase 2: gateway, web UI, and CLI commands)\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
