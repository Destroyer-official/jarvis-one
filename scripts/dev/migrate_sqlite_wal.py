"""Inspect or opt-in migrate persistent data databases to SQLite WAL mode.

Stop JARVIS and other processes using the data directory before applying this
migration. Dry-run is the default and does not change database files.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any


def iter_data_databases(data_dir: Path) -> list[Path]:
    """Return regular .db and .sqlite files beneath the data directory."""
    paths = {
        path
        for pattern in ("*.db", "*.sqlite")
        for path in data_dir.rglob(pattern)
        if path.is_file() and not path.is_symlink()
    }
    return sorted(paths)


def migrate_database(path: Path, *, apply: bool = False) -> dict[str, Any]:
    """Check integrity and optionally change a single SQLite file to WAL mode."""
    resolved = path.resolve()
    mode = "ro" if not apply else "rw"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            f"{resolved.as_uri()}?mode={mode}",
            uri=True,
            timeout=5.0,
        )
        integrity = str(conn.execute("PRAGMA quick_check").fetchone()[0])
        if integrity != "ok":
            return {"path": str(path), "ok": False, "error": f"quick_check failed: {integrity}"}

        current = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        if current == "wal":
            return {"path": str(path), "ok": True, "mode": current, "changed": False}
        if not apply:
            return {"path": str(path), "ok": True, "mode": current, "would_change": "wal"}

        updated = str(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
        if updated != "wal":
            return {"path": str(path), "ok": False, "mode": updated, "error": "SQLite refused WAL mode"}
        integrity = str(conn.execute("PRAGMA quick_check").fetchone()[0])
        if integrity != "ok":
            return {"path": str(path), "ok": False, "mode": updated, "error": f"quick_check failed after migration: {integrity}"}
        return {"path": str(path), "ok": True, "mode": updated, "changed": True}
    except sqlite3.Error as exc:
        return {"path": str(path), "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if conn is not None:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=root / "data")
    parser.add_argument("--apply", action="store_true", help="change non-WAL databases after verifying integrity")
    args = parser.parse_args(argv)

    results = [
        migrate_database(path, apply=args.apply)
        for path in iter_data_databases(args.data_dir)
    ]
    print(json.dumps(results, indent=2))
    return 1 if any(not result["ok"] for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
