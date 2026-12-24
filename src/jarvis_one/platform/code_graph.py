"""Zero-LLM structural codebase knowledge graph + unified `pc_search` / `pc_read_chunk`.

Builds a persistent local SQLite WAL graph of Python files, classes, functions,
signatures, docstrings, line ranges, and call edges using stdlib `ast` (zero LLM
calls, zero Docker). Transparently detects external native binaries
(`codebase-memory-mcp`, Everything `es.exe`) and reports honestly when absent.
"""

from __future__ import annotations

import ast
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Optional

from . import system_ops
from .paths import DATA_DIR, REPO_ROOT

_SKIP_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
        "artifacts",
        "models",
        "data",
        ".pytest_cache",
        "dist",
        "build",
        "legacy",
        "integrations",
        "apps",
        "web",
        "burp",
    }
)


def detect_pc_search_backends() -> dict[str, Any]:
    repo_root = system_ops.REPO_ROOT
    es_local = repo_root / "artifacts" / "tools" / "es" / "es.exe"
    cbm_local = repo_root / "artifacts" / "tools" / "codebase-memory-mcp" / "codebase-memory-mcp.exe"
    es_bin = shutil.which("es") or shutil.which("es.exe") or (str(es_local) if es_local.is_file() else None)
    cbm_bin = shutil.which("codebase-memory-mcp") or (str(cbm_local) if cbm_local.is_file() else None)
    return {
        "everything_cli": es_bin,
        "codebase_memory_mcp": cbm_bin,
        "file_search_engine": "everything_cli" if es_bin else "system_ops_walk",
        "code_graph_engine": "codebase_memory_mcp" if cbm_bin else "sqlite_ast",
    }


class CodeGraph:
    """Persistent zero-LLM structural AST symbol & call graph backed by SQLite WAL."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "code_graph.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS symbols (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    qualname TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    signature TEXT DEFAULT '',
                    docstring TEXT DEFAULT '',
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
                CREATE INDEX IF NOT EXISTS idx_symbols_path ON symbols(path);
                CREATE TABLE IF NOT EXISTS calls (
                    caller_qualname TEXT NOT NULL,
                    caller_path TEXT NOT NULL,
                    callee_name TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_calls_caller ON calls(caller_qualname);
                CREATE INDEX IF NOT EXISTS idx_calls_callee ON calls(callee_name);
                """
            )

    @staticmethod
    def _format_args(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        parts = [a.arg for a in node.args.args]
        if node.args.vararg:
            parts.append(f"*{node.args.vararg.arg}")
        for a in node.args.kwonlyargs:
            parts.append(a.arg)
        if node.args.kwarg:
            parts.append(f"**{node.args.kwarg.arg}")
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        return f"{prefix} {node.name}({', '.join(parts)})"

    def _index_python_file(self, conn: sqlite3.Connection, path: Path, mtime: float, size: int) -> tuple[int, int]:
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError):
            return 0, 0

        pstr = str(path)
        conn.execute("DELETE FROM symbols WHERE path = ?", (pstr,))
        conn.execute("DELETE FROM calls WHERE caller_path = ?", (pstr,))
        conn.execute(
            "INSERT OR REPLACE INTO files (path, mtime, size) VALUES (?, ?, ?)",
            (pstr, mtime, size),
        )

        sym_count = 0
        call_count = 0

        def _walk_scope(stmts: list[ast.stmt], prefix: str = "") -> None:
            nonlocal sym_count, call_count
            for stmt in stmts:
                if isinstance(stmt, ast.ClassDef):
                    qual = f"{prefix}.{stmt.name}" if prefix else stmt.name
                    doc = (ast.get_docstring(stmt) or "").splitlines()[0][:180] if ast.get_docstring(stmt) else ""
                    conn.execute(
                        "INSERT INTO symbols (path, name, qualname, kind, signature, docstring, start_line, end_line) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (pstr, stmt.name, qual, "class", f"class {stmt.name}", doc, stmt.lineno, getattr(stmt, "end_lineno", stmt.lineno)),
                    )
                    sym_count += 1
                    _walk_scope(stmt.body, qual)
                elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{prefix}.{stmt.name}" if prefix else stmt.name
                    doc = (ast.get_docstring(stmt) or "").splitlines()[0][:180] if ast.get_docstring(stmt) else ""
                    conn.execute(
                        "INSERT INTO symbols (path, name, qualname, kind, signature, docstring, start_line, end_line) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (pstr, stmt.name, qual, "function", self._format_args(stmt), doc, stmt.lineno, getattr(stmt, "end_lineno", stmt.lineno)),
                    )
                    sym_count += 1
                    seen_callees: set[str] = set()
                    for sub in ast.walk(stmt):
                        if isinstance(sub, ast.Call):
                            cname = ""
                            if isinstance(sub.func, ast.Name):
                                cname = sub.func.id
                            elif isinstance(sub.func, ast.Attribute):
                                cname = sub.func.attr
                            if cname and cname not in seen_callees:
                                seen_callees.add(cname)
                                conn.execute(
                                    "INSERT INTO calls (caller_qualname, caller_path, callee_name) VALUES (?, ?, ?)",
                                    (qual, pstr, cname),
                                )
                                call_count += 1
                    _walk_scope(stmt.body, qual)

        _walk_scope(tree.body)
        return sym_count, call_count

    def index_directory(self, root_dir: Path | str | None = None, *, max_files: int = 800) -> dict[str, Any]:
        root = Path(root_dir) if root_dir is not None else (REPO_ROOT / "src")
        if not root.is_dir():
            return {"ok": False, "reason": f"directory not found: {root}", "indexed_files": 0}
        indexed = 0
        skipped = 0
        symbols = 0
        calls = 0
        with self._connect() as conn:
            existing = {
                row["path"]: float(row["mtime"])
                for row in conn.execute("SELECT path, mtime FROM files").fetchall()
            }
            for cur_root, dirs, files in os.walk(root):
                cur_parts = Path(cur_root).parts
                in_apps = len(cur_parts) > 0 and cur_parts[-1].lower() == "apps"
                dirs[:] = [
                    d
                    for d in dirs
                    if d not in _SKIP_DIRS and not (in_apps and d.lower() == "web")
                ]
                for fname in files:
                    if not fname.endswith(".py"):
                        continue
                    if indexed + skipped >= max_files:
                        break
                    fpath = (Path(cur_root) / fname).resolve()
                    try:
                        st = fpath.stat()
                    except OSError:
                        continue
                    if existing.get(str(fpath)) == st.st_mtime:
                        skipped += 1
                        continue
                    sc, cc = self._index_python_file(conn, fpath, st.st_mtime, st.st_size)
                    indexed += 1
                    symbols += sc
                    calls += cc
        return {
            "ok": True,
            "engine": "sqlite_ast",
            "root": str(root),
            "indexed_files": indexed,
            "unchanged_files": skipped,
            "symbols_added": symbols,
            "calls_added": calls,
        }

    def search_graph(self, query: str, *, limit: int = 15) -> list[dict[str, Any]]:
        q = str(query or "").strip()
        if not q:
            return []
        like = f"%{q}%"
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT path, name, qualname, kind, signature, docstring, start_line, end_line
                FROM symbols
                WHERE name LIKE ? OR qualname LIKE ? OR docstring LIKE ?
                ORDER BY CASE WHEN lower(name) = lower(?) THEN 0 WHEN name LIKE ? THEN 1 ELSE 2 END, length(name)
                LIMIT ?
                """,
                (like, like, like, q, f"{q}%", max(1, min(int(limit or 15), 100))),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_symbols(self, query: str, *, limit: int = 15) -> list[dict[str, Any]]:
        """Search code symbols preferring native `codebase-memory-mcp` (0.13.0) with SQLite AST fallback."""
        q = str(query or "").strip()
        if not q:
            return []
        cap = max(1, min(int(limit or 15), 100))
        backends = detect_pc_search_backends()
        cbm_bin = backends.get("codebase_memory_mcp")
        # `codebase-memory-mcp` runs as a persistent MCP stdio server; its CLI
        # `search` subcommand blocks waiting on stdio unless explicitly opted in.
        if cbm_bin and os.environ.get("JARVIS_USE_CBM_CLI", "0") == "1":
            try:
                proc = subprocess.run(
                    [cbm_bin, "search", q, "--limit", str(cap), "--json"],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    import json

                    parsed = json.loads(proc.stdout)
                    items = parsed if isinstance(parsed, list) else (parsed.get("results") or parsed.get("symbols") or [])
                    if isinstance(items, list) and items:
                        return [
                            {**row, "engine": "codebase_memory_mcp"} if isinstance(row, dict) else {"value": str(row), "engine": "codebase_memory_mcp"}
                            for row in items[:cap]
                        ]
            except Exception:  # noqa: BLE001 - honest fallback to SQLite AST graph
                pass
        return [{**row, "engine": "sqlite_ast"} for row in self.search_graph(q, limit=cap)]

    def trace_path(self, symbol_name: str, *, limit: int = 20) -> dict[str, Any]:
        name = str(symbol_name or "").strip()
        cap = max(1, min(int(limit or 20), 100))
        with self._connect() as conn:
            callers = [
                dict(r)
                for r in conn.execute(
                    "SELECT caller_qualname, caller_path FROM calls WHERE callee_name = ? LIMIT ?",
                    (name, cap),
                ).fetchall()
            ]
            callees = [
                dict(r)
                for r in conn.execute(
                    "SELECT DISTINCT callee_name FROM calls WHERE caller_qualname = ? OR caller_qualname LIKE ? LIMIT ?",
                    (name, f"%.{name}", cap),
                ).fetchall()
            ]
        return {
            "symbol": name,
            "callers": callers,
            "callees": [c["callee_name"] for c in callees],
        }

    def stats(self) -> dict[str, int]:
        with self._connect() as conn:
            files = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
            symbols = int(conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0])
            calls = int(conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0])
        return {"files": files, "symbols": symbols, "calls": calls}

    def get_code_snippet(
        self,
        path: str,
        *,
        symbol: Optional[str] = None,
        start_line: Optional[int] = None,
        end_line: Optional[int] = None,
        max_lines: int = 160,
    ) -> dict[str, Any]:
        raw = str(path or "").strip()
        if not raw and symbol:
            hits = self.search_graph(symbol, limit=1)
            if not hits:
                return {"ok": False, "reason": f"symbol not found: {symbol}"}
            raw = hits[0]["path"]
            start_line = hits[0]["start_line"]
            end_line = hits[0]["end_line"]
        target = system_ops._resolve_within(raw, full_pc_access=True)
        if target is None or not target.is_file():
            return {"ok": False, "reason": f"file not found: {path}"}
        if symbol and (start_line is None or end_line is None):
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT start_line, end_line, qualname FROM symbols WHERE path = ? AND (name = ? OR qualname = ?) LIMIT 1",
                    (str(target), symbol, symbol),
                ).fetchone()
            if row is not None:
                start_line = int(row["start_line"])
                end_line = int(row["end_line"])
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        s = max(1, int(start_line or 1))
        e = min(len(lines), int(end_line or (s + max_lines - 1)))
        e = min(e, s + max(1, int(max_lines or 160)) - 1)
        snippet = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, e + 1))
        return {
            "ok": True,
            "path": str(target),
            "symbol": symbol,
            "start_line": s,
            "end_line": e,
            "total_lines": len(lines),
            "content": snippet,
        }


def pc_search(
    query: str,
    *,
    folder: str = ".",
    limit: int = 20,
    code_graph: Optional[CodeGraph] = None,
    full_pc_access: bool = True,
) -> dict[str, Any]:
    """Unified whole-PC file + structural code symbol search facade."""
    q = str(query or "").strip()
    backends = detect_pc_search_backends()
    files: list[dict[str, Any]] = []
    file_engine = "system_ops_walk"

    if backends["everything_cli"] and q and folder in {".", "", "all", "pc"}:
        cap = str(max(1, min(int(limit or 20), 100)))
        for extra_args in ((), ("-instance", "1.5a")):
            try:
                proc = subprocess.run(
                    [backends["everything_cli"], *extra_args, "-n", cap, q],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    file_engine = "everything_cli_1.5a" if extra_args else "everything_cli"
                    for line in proc.stdout.splitlines():
                        p = line.strip()
                        if p:
                            files.append({"name": Path(p).name, "path": p})
                    break
            except Exception:  # noqa: BLE001
                continue
        if not files:
            file_engine = "system_ops_walk"

    if not files:
        is_drive_root = len(str(folder or "").strip()) <= 3 and ":" in str(folder or "")
        res = system_ops.search_files(
            folder=folder or "home",
            query=q,
            limit=limit,
            max_depth=2 if is_drive_root else 4,
            max_dirs=400 if is_drive_root else 1200,
            max_seconds=2.5,
            full_pc_access=full_pc_access,
        )
        files = list(res.get("files") or [])

    symbols: list[dict[str, Any]] = []
    if code_graph is not None and q:
        try:
            symbols = code_graph.search_graph(q, limit=min(10, limit))
        except Exception:  # noqa: BLE001
            symbols = []

    return {
        "ok": True,
        "query": q,
        "folder": folder,
        "file_engine": file_engine,
        "code_graph_engine": backends["code_graph_engine"],
        "files": files[:limit],
        "symbols": symbols,
    }
