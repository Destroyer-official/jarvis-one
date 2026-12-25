"""Closed-Loop Self-Evolution: WikiSkill Anti-Amnesia, Critic->GEPA Miner, AutoHarness & Scorecard (Wave 3)."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from .paths import DATA_DIR, REPO_ROOT


class WikiSkillLedger:
    """Append-only anti-amnesia ledger recording root-cause -> verified-fix lessons."""

    def __init__(self, *, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "wikiskill.sqlite")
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
                CREATE TABLE IF NOT EXISTS lessons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pattern TEXT NOT NULL,
                    root_cause TEXT NOT NULL,
                    fix TEXT NOT NULL,
                    source_run_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ws_created ON lessons(created_at DESC);
                """
            )

    def record_lesson(
        self,
        pattern: str,
        root_cause: str,
        fix: str,
        *,
        source_run_id: str = "",
    ) -> dict[str, Any]:
        ts = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO lessons (pattern, root_cause, fix, source_run_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (str(pattern).strip(), str(root_cause).strip(), str(fix).strip(), str(source_run_id), ts),
            )
            lid = cur.lastrowid
        return {"id": lid, "pattern": pattern, "root_cause": root_cause, "fix": fix, "source_run_id": source_run_id, "created_at": ts}

    def lookup_lessons(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        terms = [t for t in re.findall(r"[a-z0-9_]{3,}", str(query or "").casefold())]
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, pattern, root_cause, fix, source_run_id, created_at FROM lessons ORDER BY id DESC LIMIT 100"
            ).fetchall()
        scored: list[tuple[int, dict[str, Any]]] = []
        for r in rows:
            blob = f"{r['pattern']} {r['root_cause']} {r['fix']}".casefold()
            score = sum(1 for t in terms if t in blob) if terms else 1
            if score > 0:
                scored.append((score, dict(r)))
        scored.sort(key=lambda x: (x[0], x[1]["id"]), reverse=True)
        return [item for _, item in scored[: max(1, int(limit or 5))]]

    def count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0])


def mine_critic_evals(
    *,
    critic_db: Optional[Path] = None,
    limit: int = 30,
    holdout_ratio: float = 0.2,
) -> dict[str, Any]:
    """Auto-mine failed critic_events into GEPA eval cases with an unseen holdout split."""
    db = Path(critic_db) if critic_db else (DATA_DIR / "memory" / "critic_harness.sqlite")
    cases: list[dict[str, Any]] = []
    if db.is_file():
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "critic_events" in tables:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(critic_events)").fetchall()}
                err_col = "error" if "error" in cols else "error_text"
                cls_col = "failure_class" if "failure_class" in cols else "error_type"
                rec_col = "recommendation" if "recommendation" in cols else "diagnosis"
                rows = conn.execute(
                    f"SELECT id, run_id, tool, {cls_col} AS err_type, {err_col} AS err_text, {rec_col} AS diag, recovered, created_at "
                    "FROM critic_events WHERE (recovered IS NULL OR recovered = 0) ORDER BY id DESC LIMIT ?",
                    (max(1, int(limit or 30)),),
                ).fetchall()
                for r in rows:
                    cases.append({
                        "case_id": f"critic_{r['id']}",
                        "run_id": r["run_id"],
                        "tool": r["tool"],
                        "error_type": r["err_type"],
                        "error_text": str(r["err_text"] or "")[:300],
                        "diagnosis": str(r["diag"] or "")[:300],
                        "created_at": r["created_at"],
                    })
        except Exception:
            pass
        finally:
            conn.close()

    split_idx = max(0, int(len(cases) * (1.0 - float(holdout_ratio))))
    if cases and split_idx == len(cases) and len(cases) >= 2:
        split_idx = len(cases) - 1
    return {
        "total_mined": len(cases),
        "train": cases[:split_idx],
        "holdout": cases[split_idx:],
    }


def synthesize_postcondition_check(goal: str, expected_paths: Sequence[str | Path] = ()) -> dict[str, Any]:
    """AutoHarness: synthesize deterministic Python post-condition assertions for a workflow."""
    paths = [str(p) for p in expected_paths if str(p).strip()]
    lines = [
        "from pathlib import Path",
        "",
        "def verify_postconditions() -> dict:",
        "    missing = []",
        "    empty = []",
    ]
    for p in paths:
        lines.append(f"    p = Path({p!r})")
        lines.append("    if not p.exists():")
        lines.append("        missing.append(str(p))")
        lines.append("    elif p.is_file() and p.stat().st_size == 0:")
        lines.append("        empty.append(str(p))")
    lines.extend([
        "    return {'ok': not missing and not empty, 'missing': missing, 'empty': empty}",
    ])
    code = "\n".join(lines) + "\n"
    compile(code, "<autoharness>", "exec")
    return {
        "ok": True,
        "goal": str(goal or "")[:160],
        "checked_paths": paths,
        "check_code": code,
    }


def metacognitive_scorecard(
    *,
    wikiskill: Optional[WikiSkillLedger] = None,
    critic_db: Optional[Path] = None,
    skills_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Aggregate weekly metacognitive scorecard across WikiSkill, Critic, and Skills Curator."""
    ws = wikiskill or WikiSkillLedger()
    c_db = Path(critic_db) if critic_db else (DATA_DIR / "memory" / "critic_harness.sqlite")
    s_db = Path(skills_db) if skills_db else (DATA_DIR / "memory" / "skills_curator.sqlite")

    critic_total = 0
    critic_recovered = 0
    if c_db.is_file():
        conn = sqlite3.connect(f"file:{c_db}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "critic_events" in tables:
                critic_total = int(conn.execute("SELECT COUNT(*) FROM critic_events").fetchone()[0])
                critic_recovered = int(conn.execute("SELECT COUNT(*) FROM critic_events WHERE recovered = 1").fetchone()[0])
        except Exception:
            pass
        finally:
            conn.close()

    skills_active = 0
    skills_flagged = 0
    if s_db.is_file():
        conn = sqlite3.connect(f"file:{s_db}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "skills" in tables:
                skills_active = int(conn.execute("SELECT COUNT(*) FROM skills WHERE archived = 0").fetchone()[0])
                skills_flagged = int(conn.execute("SELECT COUNT(*) FROM skills WHERE archived != 0").fetchone()[0])
        except Exception:
            pass
        finally:
            conn.close()

    recovery_rate = round(critic_recovered / critic_total, 3) if critic_total else 1.0
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "wikiskill_lessons": ws.count(),
        "critic_events_total": critic_total,
        "critic_recovered": critic_recovered,
        "critic_recovery_rate": recovery_rate,
        "skills_active": skills_active,
        "skills_archived": skills_flagged,
    }
