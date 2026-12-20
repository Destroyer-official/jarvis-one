"""Offline GEPA-style Pareto evaluator & regression gate for JARVIS ONE.

Inspired by *GEPA: Reflective Prompt Evolution Can Outperform Reinforcement Learning*
(Agrawal et al., ICLR 2026 Oral) and process-centric benchmarking (*WindowsWorld*).
Measures real Layer 0 routing accuracy, deterministic fast-path coverage,
tool-menu recall, latency (ms), and estimated prompt token cost across a fixed
canonical benchmark suite, persisting Pareto frontier snapshots in SQLite.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from .paths import DATA_DIR


@dataclass(frozen=True)
class EvalCase:
    id: str
    query: str
    expected_category: str
    expected_tool_prefix: str = ""
    expect_fast_path: bool = False


CANONICAL_CASES: tuple[EvalCase, ...] = (
    EvalCase("os-time", "what time is it right now", "system", "system.time", True),
    EvalCase("os-sleep", "sleep my pc", "system", "system.power", True),
    EvalCase("os-mute", "mute volume", "system", "system.volume_set", True),
    EvalCase("files-scan", "list files on D:\\ drive", "files", "system.files", True),
    EvalCase("files-mkdir", "create folder jarvis_demo on desktop", "files", "system.mkdir", True),
    EvalCase("code-graph", "find class WorklistOrchestrator in repo", "files", "system.files", False),
    EvalCase("code-shell", "run pytest on unit tests using python", "coding", "system.shell", False),
    EvalCase("ui-shot", "take a screenshot of my screen", "automation", "automation.screenshot", True),
    EvalCase("ui-click", "click the Save button in notepad window", "automation", "automation.ui_action", False),
    EvalCase("wa-send", "send report.txt from desktop via whatsapp", "messaging", "whatsapp.send", False),
    EvalCase("mem-recall", "remember my preferred language is python", "memory", "memory.", False),
    EvalCase("web-research", "search the internet for python 3.13 release notes", "research", "research.", False),
)

# Unseen holdout split (never mined into training hints; guards against overfitting).
HOLDOUT_CASES: tuple[EvalCase, ...] = (
    EvalCase("holdout-disks", "check my disk space", "system", "system.disks", True),
    EvalCase("holdout-vol", "set volume to 40%", "system", "system.volume_set", True),
    EvalCase("holdout-info", "show system info", "system", "system.info", True),
    EvalCase("holdout-lock", "lock my computer", "system", "system.power", True),
)


def _dominates(a: dict[str, float], b: dict[str, float]) -> bool:
    """True when candidate `a` Pareto-dominates `b` (higher acc, lower lat & tokens)."""
    no_worse = (
        a["menu_recall"] >= b["menu_recall"]
        and a["route_top3_acc"] >= b["route_top3_acc"]
        and a["avg_latency_ms"] <= b["avg_latency_ms"]
        and a["est_menu_tokens"] <= b["est_menu_tokens"]
    )
    strictly_better = (
        a["menu_recall"] > b["menu_recall"]
        or a["route_top3_acc"] > b["route_top3_acc"]
        or a["avg_latency_ms"] < b["avg_latency_ms"]
        or a["est_menu_tokens"] < b["est_menu_tokens"]
    )
    return no_worse and strictly_better


class GEPAEvaluator:
    """Persistent SQLite Pareto tracker for routing, fast-path, and tool-menu evals."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "gepa_eval.sqlite")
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS gepa_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    label TEXT NOT NULL,
                    cases_count INTEGER NOT NULL,
                    route_top1_acc REAL NOT NULL,
                    route_top3_acc REAL NOT NULL,
                    fast_path_acc REAL NOT NULL,
                    menu_recall REAL NOT NULL,
                    avg_latency_ms REAL NOT NULL,
                    est_menu_tokens REAL NOT NULL,
                    is_pareto_improvement INTEGER NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def get_status(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, label, cases_count, route_top1_acc, route_top3_acc, fast_path_acc, "
                "menu_recall, avg_latency_ms, est_menu_tokens, is_pareto_improvement, created_at "
                "FROM gepa_runs ORDER BY id DESC LIMIT 10"
            ).fetchall()
        history = [dict(r) for r in rows]
        return {
            "available": True,
            "run_count": len(history),
            "canonical_cases": len(CANONICAL_CASES),
            "latest": history[0] if history else None,
            "history": history,
        }

    def evaluate(
        self,
        *,
        semantic_router: Any = None,
        orchestrator: Any = None,
        label: str = "baseline",
        cases: Sequence[EvalCase] = CANONICAL_CASES,
    ) -> dict[str, Any]:
        """Run deterministic offline eval across canonical JARVIS tasks and persist Pareto metrics."""
        if semantic_router is None:
            from .semantic_router import build_default_router

            semantic_router = build_default_router()

        catalog_by_name: dict[str, dict[str, Any]] = {}
        if orchestrator is not None and hasattr(orchestrator, "catalog"):
            try:
                catalog_by_name = {str(item["name"]): item for item in orchestrator.catalog()}
            except Exception:  # noqa: BLE001
                catalog_by_name = {}

        top1_hits = 0
        top3_hits = 0
        fast_hits = 0
        fast_total = 0
        menu_hits = 0
        menu_total = 0
        total_lat_ms = 0.0
        total_tokens = 0.0
        case_rows: list[dict[str, Any]] = []

        for case in cases:
            t0 = time.perf_counter()
            res = semantic_router.route(case.query, top_k=3, kind="category")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            total_lat_ms += lat_ms
            matches = list(res.get("matches") or [])
            cats = [str(m.get("category") or m.get("name") or "").lower() for m in matches]
            t1 = bool(cats and (case.expected_category in cats[0] or cats[0] in case.expected_category))
            t3 = any(case.expected_category in c or c in case.expected_category for c in cats[:3])
            top1_hits += int(t1)
            top3_hits += int(t3)

            fp_ok: Optional[bool] = None
            if case.expect_fast_path and orchestrator is not None and hasattr(orchestrator, "_try_fast_plan"):
                fast_total += 1
                try:
                    fp_ok = orchestrator._try_fast_plan(case.query, catalog_by_name) is not None
                except Exception:  # noqa: BLE001
                    fp_ok = False
                fast_hits += int(fp_ok)

            m_ok: Optional[bool] = None
            menu_names: list[str] = []
            if orchestrator is not None and hasattr(orchestrator, "select_tool_menu") and catalog_by_name:
                menu_total += 1
                try:
                    menu = list(orchestrator.select_tool_menu(case.query) or [])
                except Exception:  # noqa: BLE001
                    menu = []
                menu_names = [str(item.get("name") or "") for item in menu]
                est_chars = sum(len(json.dumps(item, default=str)) for item in menu)
                total_tokens += est_chars / 4.0
                if case.expected_tool_prefix:
                    m_ok = any(n.startswith(case.expected_tool_prefix) for n in menu_names)
                else:
                    m_ok = bool(menu_names)
                menu_hits += int(m_ok)

            case_rows.append(
                {
                    **asdict(case),
                    "top1_hit": t1,
                    "top3_hit": t3,
                    "fast_path_hit": fp_ok,
                    "menu_hit": m_ok,
                    "latency_ms": round(lat_ms, 3),
                    "top_matches": [m.get("name") for m in matches],
                    "menu_size": len(menu_names),
                }
            )

        n = max(1, len(cases))
        metrics = {
            "route_top1_acc": round(top1_hits / n, 4),
            "route_top3_acc": round(top3_hits / n, 4),
            "fast_path_acc": round(fast_hits / fast_total, 4) if fast_total else 1.0,
            "menu_recall": round(menu_hits / menu_total, 4) if menu_total else 0.0,
            "avg_latency_ms": round(total_lat_ms / n, 3),
            "est_menu_tokens": round(total_tokens / max(1, menu_total), 1) if menu_total else 0.0,
        }

        prev = self.get_status().get("latest")
        improved = True if prev is None else _dominates(metrics, prev)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO gepa_runs (
                    label, cases_count, route_top1_acc, route_top3_acc, fast_path_acc,
                    menu_recall, avg_latency_ms, est_menu_tokens, is_pareto_improvement,
                    details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(label or "baseline")[:64],
                    len(cases),
                    metrics["route_top1_acc"],
                    metrics["route_top3_acc"],
                    metrics["fast_path_acc"],
                    metrics["menu_recall"],
                    metrics["avg_latency_ms"],
                    metrics["est_menu_tokens"],
                    1 if improved else 0,
                    json.dumps(case_rows),
                    now,
                ),
            )
            run_id = int(cur.lastrowid or 0)

        return {
            "ok": True,
            "id": run_id,
            "label": label,
            "cases_count": len(cases),
            **metrics,
            "is_pareto_improvement": improved,
            "created_at": now,
            "cases": case_rows,
        }
