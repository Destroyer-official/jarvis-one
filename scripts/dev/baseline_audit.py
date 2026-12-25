#!/usr/bin/env python3
"""
Phase 0 baseline audit for the JARVIS ONE unification.

Scans the repository for:
  1. Python syntax errors.
  2. Unresolved first-party imports (e.g. `from src.core.missing import X`).
  3. Third-party imports and whether they are installed in this interpreter.
  4. A per-project file/line inventory.

Writes:
  docs/BASELINE.md         — human-readable report
  docs/reports/baseline.json — machine-readable snapshot

Usage:
  python scripts/dev/baseline_audit.py
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_MD = ROOT / "docs" / "BASELINE.md"
OUT_JSON = ROOT / "docs" / "reports" / "baseline.json"

SKIP_PARTS = {
    ".git", ".venv", "venv", "jarvis_env", "my_jarvis_models", "models",
    "archive", "backups", "legacy", "node_modules", "dist",
    "build", ".next", "__pycache__", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", ".hypothesis", "data", "logs", "screenshots",
}

PROJECTS = [
    "src/jarvis_one",
    "scripts",
    "integrations",
]

# Names that are internal packages in at least one project. If an absolute
# import starts with one of these and cannot be resolved on disk, it is a
# broken internal import (not a third-party dependency).
FIRST_PARTY_ROOTS = {
    "jarvis_one", "core", "agents", "memory", "skills", "tools", "safety",
    "ui", "platform", "plugins",
}

STDLIB = set(getattr(sys, "stdlib_module_names", ()))


def iter_py(base: Path):
    if not base.exists():
        return
    for path in base.rglob("*.py"):
        if any(part in SKIP_PARTS for part in path.parts):
            continue
        yield path


def module_name_for(path: Path, base: Path) -> str:
    rel = path.relative_to(base)
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def module_candidates(dotted: str) -> list[Path]:
    rel = Path(*dotted.split("."))
    return [rel.with_suffix(".py"), rel / "__init__.py"]


def resolves(dotted: str, roots) -> bool:
    """Resolve a dotted module against one or more project roots on disk."""
    return any(
        (root / candidate).exists()
        for root in roots
        for candidate in module_candidates(dotted)
    )


def search_roots(base: Path, path: Path) -> list[Path]:
    """
    Roots to resolve imports against.

    For a `src/` package, imports are written as `src.x.y`, so the project
    root (its parent) is the correct root — not `src/` itself.
    """
    if base.name == "src":
        return [base.parent, path.parent]
    return [base, base.parent, path.parent]


def main() -> int:
    inventory = {}
    syntax_errors = []
    unresolved_first_party = defaultdict(list)   # module -> [files]
    third_party = Counter()
    third_party_files = defaultdict(set)

    for project in PROJECTS:
        base = ROOT / project
        files = list(iter_py(base))
        lines = 0
        parsed = 0

        for path in files:
            try:
                source = path.read_text(encoding="utf-8", errors="replace")
                lines += source.count("\n") + 1
                tree = ast.parse(source, filename=str(path))
                parsed += 1
            except SyntaxError as exc:
                syntax_errors.append({
                    "file": str(path.relative_to(ROOT)),
                    "line": exc.lineno,
                    "message": exc.msg,
                })
                continue
            except Exception as exc:  # noqa: BLE001 - audit must not crash
                syntax_errors.append({
                    "file": str(path.relative_to(ROOT)),
                    "line": None,
                    "message": f"{type(exc).__name__}: {exc}",
                })
                continue

            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    names = [node.module]

                for name in names:
                    top = name.split(".")[0]
                    if top in STDLIB or top in {"__future__"}:
                        continue
                    # New unified package: `jarvis_one.core.x`
                    if top == "jarvis_one":
                        if not resolves(name, search_roots(base, path)):
                            unresolved_first_party[project].append(
                                {"module": name, "file": str(path.relative_to(ROOT))}
                            )
                        continue
                    # Bare internal imports like `from core.models import X`
                    if top in FIRST_PARTY_ROOTS:
                        if not resolves(name, roots := search_roots(base, path)):
                            unresolved_first_party[project].append(
                                {"module": name, "file": str(path.relative_to(ROOT))}
                            )
                        continue
                    # Old top-level project packages are now legacy; skip them
                    # so they are not mistaken for third-party dependencies.
                    if top in {"apps", "scripts", "AGI", "tts", "personal_assistance"}:
                        continue
                    roots = search_roots(base, path)
                    # Absolute imports of sibling/local modules are first-party,
                    # not third-party: resolve against the project and file dir.
                    if resolves(name, roots):
                        continue
                    third_party[top] += 1
                    third_party_files[top].add(str(path.relative_to(ROOT)))

        inventory[project] = {
            "py_files": len(files),
            "lines": lines,
            "parsed": parsed,
        }

    installed = {}
    for name in sorted(third_party):
        try:
            installed[name] = importlib.util.find_spec(name) is not None
        except Exception:  # noqa: BLE001
            installed[name] = False

    snapshot = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "interpreter": {
            "version": sys.version.split()[0],
            "executable": sys.executable,
            "platform": sys.platform,
        },
        "inventory": inventory,
        "syntax_errors": syntax_errors,
        "unresolved_first_party": {k: v for k, v in unresolved_first_party.items()},
        "third_party": {
            "counts": dict(third_party.most_common()),
            "installed": installed,
        },
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")

    # ── Markdown report ─────────────────────────────────────────────────────
    md = []
    md.append("# Baseline Audit — Phase 0\n")
    md.append(f"Generated: `{snapshot['generated_at']}`\n")
    md.append("## Interpreter\n")
    md.append(f"- Python: **{snapshot['interpreter']['version']}**")
    md.append(f"- Executable: `{snapshot['interpreter']['executable']}`")
    md.append(f"- Platform: `{snapshot['interpreter']['platform']}`\n")

    md.append("## Code inventory\n")
    md.append("| Project | Python files | Lines | Parsed OK |")
    md.append("|---|---:|---:|---:|")
    for project, info in inventory.items():
        md.append(
            f"| `{project}` | {info['py_files']} | {info['lines']:,} | {info['parsed']} |"
        )
    md.append("")

    md.append("## Syntax errors\n")
    if syntax_errors:
        md.append("| File | Line | Error |")
        md.append("|---|---:|---|")
        for err in syntax_errors:
            md.append(f"| `{err['file']}` | {err['line'] or '—'} | {err['message']} |")
    else:
        md.append("_None found._")
    md.append("")

    md.append("## Unresolved first-party imports (`src.*`)\n")
    if unresolved_first_party:
        md.append(
            "These imports point at modules that no longer exist on disk. "
            "They are the main reason `FinalSystemIntegration` silently reports a partial system.\n"
        )
        for project, entries in unresolved_first_party.items():
            md.append(f"### `{project}`\n")
            grouped = defaultdict(list)
            for entry in entries:
                grouped[entry["module"]].append(entry["file"])
            md.append("| Missing module | Referenced from |")
            md.append("|---|---|")
            for module, files in sorted(grouped.items()):
                unique = sorted(set(files))
                shown = "<br>".join(f"`{f}`" for f in unique[:3])
                if len(unique) > 3:
                    shown += f"<br>… +{len(unique) - 3} more"
                md.append(f"| `{module}` | {shown} |")
            md.append("")
    else:
        md.append("_None found._")
        md.append("")

    md.append("## Third-party imports\n")
    md.append("| Package | Import sites | Installed in this interpreter |")
    md.append("|---|---:|:---:|")
    for name, count in third_party.most_common():
        mark = "yes" if installed.get(name) else "**no**"
        md.append(f"| `{name}` | {count} | {mark} |")
    md.append("")
    md.append(
        "> `no` means the package is not importable from the current `python`. "
        "The old `personal_assistance/jarvis_env` targets a missing Python 3.10, "
        "so a fresh environment is required before runtime validation.\n"
    )

    OUT_MD.write_text("\n".join(md), encoding="utf-8")

    print(f"Wrote {OUT_MD.relative_to(ROOT)}")
    print(f"Wrote {OUT_JSON.relative_to(ROOT)}")
    print(
        f"Files: {sum(i['py_files'] for i in inventory.values())} | "
        f"Syntax errors: {len(syntax_errors)} | "
        f"Unresolved src imports: {sum(len(v) for v in unresolved_first_party.values())} | "
        f"Third-party packages: {len(third_party)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
