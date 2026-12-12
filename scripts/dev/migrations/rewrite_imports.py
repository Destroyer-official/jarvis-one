#!/usr/bin/env python3
"""
One-shot migration: rewrite `src.*` imports to `jarvis_one.*`.

Run from the repository root:
    python scripts/dev/migrations/rewrite_imports.py
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "src" / "jarvis_one"

PATTERNS = [
    (re.compile(r"(?m)^(\s*)from src\.", re.MULTILINE), r"\1from jarvis_one."),
    (re.compile(r"(?m)^(\s*)import src\.", re.MULTILINE), r"\1import jarvis_one."),
    (re.compile(r"(?m)^(\s*)from src import", re.MULTILINE), r"\1from jarvis_one import"),
]

# Bare absolute imports of internal packages (e.g. `from core.models import X`).
INTERNAL = ("core", "agents", "memory", "skills", "tools", "safety", "ui")
for name in INTERNAL:
    PATTERNS.append(
        (re.compile(rf"(?m)^(\s*)from {name}\.", re.MULTILINE), rf"\1from jarvis_one.{name}.")
    )
    PATTERNS.append(
        (re.compile(rf"(?m)^(\s*)import {name}\.", re.MULTILINE), rf"\1import jarvis_one.{name}.")
    )

# Dynamic string imports such as importlib.import_module("src.core.x")
STRING_SRC = re.compile(r"([\"'])src\.")


def main() -> int:
    changed = 0
    total = 0
    for path in PACKAGE.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        total += 1
        original = path.read_text(encoding="utf-8", errors="replace")
        text = original
        for pattern, replacement in PATTERNS:
            text = pattern.sub(replacement, text)
        text = STRING_SRC.sub(r"\1jarvis_one.", text)

        # platform/rag.py used a sibling absolute import from src/utils.
        if path.name == "rag.py" and "from app_utils import load_config" in text:
            text = text.replace(
                "from app_utils import load_config",
                "from jarvis_one.platform.storage import load_config",
            )

        if text != original:
            path.write_text(text, encoding="utf-8")
            changed += 1

    print(f"Scanned {total} files; rewrote {changed}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
