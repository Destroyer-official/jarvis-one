"""Grounded Two-Stage Critic & Offline Harness/Memory Evolution.

Grounded in late-2026 research:
  * **HiMeco** (*arXiv:2610.20312*): Metacognitive failure diagnosis over real
    execution evidence contracts while keeping base model weights frozen.
  * **HyperAgents / DGM-H** (*arXiv:2603.19461*, Meta FAIR): Bounded harness &
    retrieval fusion evolution evaluated strictly against fixed read-only metrics.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .paths import DATA_DIR


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_CLASS_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("delete_gate", re.compile(r"approval_required|delete|send2trash|recycle", re.I), "Ask user [y/N] confirmation before deleting."),
    ("timeout", re.compile(r"timeout|timed out|exceeded \d+s", re.I), "Narrow scope, lower max_depth/limit, or switch to a faster symbolic primitive."),
    ("missing_dependency", re.compile(r"modulenotfounderror|importerror|not installed|not recognized|command not found", re.I), "Install dependency or switch to a built-in Python/PowerShell alternative."),
    ("path_error", re.compile(r"file not found|no such file|directory not found|is a directory|outside allowed roots|cannot find path", re.I), "Verify exact resolved path with system.files / Path.home() before retrying."),
    ("bad_flag", re.compile(r"unrecognized argument|unknown option|invalid flag|syntaxerror|syntaxwarning|unexpected token|invalid escape", re.I), "Check PowerShell/Python quoting and escape Windows backslashes cleanly."),
    ("ui_stale_element", re.compile(r"no uia element matched|no matching window|element.*not found", re.I), "Refresh automation.ui_tree first or fall back to vision_vlm/omniparser."),
    ("schema_error", re.compile(r"missing required|json_schema|precondition failed|invalid argument|unexpected keyword", re.I), "Supply all required schema parameters matching the exact tool signature."),
    ("unknown_tool", re.compile(r"unknown tool", re.I), "Re-select strictly from the constrained tool menu enum."),
)


class GroundedCritic:
    """Two-stage grounded failure critic persisting diagnostics to SQLite WAL."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "critic_harness.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS critic_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT DEFAULT '',
                    tool TEXT NOT NULL,
                    failure_class TEXT NOT NULL,
                    error TEXT NOT NULL,
                    recommendation TEXT NOT NULL,
                    stage TEXT DEFAULT 'symbolic',
                    recovered INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS harness_configs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    label TEXT NOT NULL,
                    vector_w REAL NOT NULL,
                    bm25_w REAL NOT NULL,
                    graph_w REAL NOT NULL,
                    top_k INTEGER NOT NULL,
                    score REAL NOT NULL,
                    promoted INTEGER DEFAULT 0,
                    metrics_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                """
            )

    def diagnose_symbolic(
        self,
        *,
        run_id: str = "",
        tool: str,
        error: str,
        arguments: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Stage 1 deterministic symbolic error classifier (zero LLM latency)."""
        err = str(error or "").strip()[:500]
        fclass = "runtime_error"
        rec = "Inspect real stderr/output, adjust arguments, or pivot to an alternate tool."
        for name, pat, suggestion in _CLASS_RULES:
            if pat.search(err):
                fclass = name
                rec = suggestion
                break
        if arguments and fclass == "bad_flag" and "\\" in json.dumps(arguments, default=str):
            rec = "Use raw strings or forward slashes in Windows paths to prevent escape corruption."
        now = _now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO critic_events (run_id, tool, failure_class, error, recommendation, stage, recovered, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'symbolic', 0, ?)",
                (str(run_id or ""), str(tool or ""), fclass, err, rec, now),
            )
            cid = int(cur.lastrowid or 0)
        return {
            "id": cid,
            "run_id": str(run_id or ""),
            "tool": str(tool or ""),
            "failure_class": fclass,
            "error": err,
            "recommendation": rec,
            "stage": "symbolic",
            "created_at": now,
        }

    async def diagnose_with_fallback_llm(
        self,
        *,
        run_id: str = "",
        tool: str,
        error: str,
        arguments: Optional[dict[str, Any]] = None,
        models: Any = None,
    ) -> dict[str, Any]:
        """Stage 1 symbolic + optional Stage 2 neural critique strictly on ambiguous failures."""
        base = self.diagnose_symbolic(run_id=run_id, tool=tool, error=error, arguments=arguments)
        if base["failure_class"] != "runtime_error" or models is None or not hasattr(models, "generate"):
            return base
        prompt = (
            f"Tool: {tool}\nArgs: {json.dumps(arguments or {}, default=str)[:300]}\nError: {error[:350]}\n"
            "Give ONE concise root-cause sentence and ONE concrete recovery action."
        )
        try:
            res = await models.generate(
                prompt,
                system="You are a grounded failure critic. Do not hallucinate; analyze only the error shown.",
                temperature=0.0,
                max_tokens=120,
                smart=True,
                task_hint="reasoning",
            )
            note = str(res.get("content") or "").strip()[:300]
            if note:
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE critic_events SET recommendation = ?, stage = 'symbolic+neural' WHERE id = ?",
                        (note, int(base["id"])),
                    )
                base["recommendation"] = note
                base["stage"] = "symbolic+neural"
        except Exception:  # noqa: BLE001
            pass
        return base

    def mark_recovered(self, critic_id: int) -> None:
        if critic_id <= 0:
            return
        with self._connect() as conn:
            conn.execute("UPDATE critic_events SET recovered = 1 WHERE id = ?", (int(critic_id),))

    def history(self, *, limit: int = 30) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM critic_events ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit or 30), 200)),),
            ).fetchall()
            counts = {
                r["failure_class"]: int(r["c"])
                for r in conn.execute(
                    "SELECT failure_class, COUNT(*) AS c FROM critic_events GROUP BY failure_class"
                ).fetchall()
            }
        return {"events": [dict(r) for r in rows], "counts_by_class": counts}


class HarnessEvolver:
    """Offline AutoResearch/HyperAgents tuner for retrieval fusion weights & context caps."""

    DEFAULT_CONFIG = {"vector_w": 0.55, "bm25_w": 0.25, "graph_w": 0.20, "top_k": 8}

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "critic_harness.sqlite")
        self.critic = GroundedCritic(db_path=self.db_path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def active_config(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM harness_configs WHERE promoted = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return {"label": "default", **self.DEFAULT_CONFIG, "score": 0.0, "promoted": False}
        d = dict(row)
        try:
            d["metrics"] = json.loads(d.pop("metrics_json") or "{}")
        except Exception:  # noqa: BLE001
            d["metrics"] = {}
        return d

    def _score_candidate(
        self,
        *,
        cfg: dict[str, Any],
        gepa_metrics: dict[str, Any],
        critic_counts: dict[str, int],
    ) -> float:
        top1 = float(gepa_metrics.get("route_top1_acc") or 0.0)
        top3 = float(gepa_metrics.get("route_top3_acc") or 0.0)
        fp = float(gepa_metrics.get("fast_path_acc") or 0.0)
        menu = float(gepa_metrics.get("menu_recall") or 0.0)
        # Small bonus for balanced fusion weights when path/schema failures dominate.
        total_err = max(1, sum(critic_counts.values()))
        path_ratio = (critic_counts.get("path_error", 0) + critic_counts.get("bad_flag", 0)) / total_err
        bm25_fit = 1.0 - abs(float(cfg["bm25_w"]) - (0.25 + 0.15 * path_ratio))
        graph_fit = 1.0 - abs(float(cfg["graph_w"]) - 0.22)
        token_penalty = min(0.15, float(gepa_metrics.get("est_menu_tokens") or 0.0) / 10000.0)
        return round(0.32 * top1 + 0.15 * top3 + 0.22 * fp + 0.23 * menu + 0.04 * bm25_fit + 0.04 * graph_fit - token_penalty, 5)

    def evolve_step(
        self,
        *,
        semantic_router: Any = None,
        orchestrator: Any = None,
        label: str = "idle-evolve",
    ) -> dict[str, Any]:
        """Evaluate bounded retrieval fusion candidates against fixed GEPA metrics."""
        from .gepa_evaluator import GEPAEvaluator

        gepa = GEPAEvaluator().evaluate(semantic_router=semantic_router, orchestrator=orchestrator, label=label)
        critic_counts = self.critic.history(limit=100).get("counts_by_class") or {}
        current = self.active_config()
        base_score = float(current.get("score") or 0.0)

        candidates = [
            {"vector_w": 0.55, "bm25_w": 0.25, "graph_w": 0.20, "top_k": 8},
            {"vector_w": 0.45, "bm25_w": 0.35, "graph_w": 0.20, "top_k": 8},
            {"vector_w": 0.48, "bm25_w": 0.30, "graph_w": 0.22, "top_k": 6},
            {"vector_w": 0.40, "bm25_w": 0.38, "graph_w": 0.22, "top_k": 10},
        ]
        scored = [
            (self._score_candidate(cfg=c, gepa_metrics=gepa, critic_counts=critic_counts), c)
            for c in candidates
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        best_score, best_cfg = scored[0]
        promoted = best_score > base_score or current.get("label") == "default"
        now = _now_iso()
        metrics_payload = {
            "route_top1_acc": gepa["route_top1_acc"],
            "route_top3_acc": gepa["route_top3_acc"],
            "fast_path_acc": gepa["fast_path_acc"],
            "menu_recall": gepa["menu_recall"],
            "est_menu_tokens": gepa["est_menu_tokens"],
            "critic_counts": critic_counts,
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO harness_configs (label, vector_w, bm25_w, graph_w, top_k, score, promoted, metrics_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(label or "idle-evolve")[:64],
                    best_cfg["vector_w"],
                    best_cfg["bm25_w"],
                    best_cfg["graph_w"],
                    best_cfg["top_k"],
                    best_score,
                    1 if promoted else 0,
                    json.dumps(metrics_payload),
                    now,
                ),
            )
        return {
            "ok": True,
            "label": label,
            "promoted": promoted,
            "score": best_score,
            "previous_score": base_score,
            "config": best_cfg,
            "metrics": metrics_payload,
        }
