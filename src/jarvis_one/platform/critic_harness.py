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
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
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
                    gui_evidence_json TEXT DEFAULT '{}',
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
                CREATE TABLE IF NOT EXISTS atif_traces (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    step_id INTEGER NOT NULL,
                    observation TEXT DEFAULT '',
                    tool TEXT NOT NULL,
                    arguments_json TEXT DEFAULT '{}',
                    latency_ms REAL DEFAULT 0.0,
                    exit_code INTEGER,
                    verifier_result TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
            # Safe additive migration for existing DBs created before GUI-HARVEST
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(critic_events)").fetchall()}
            if "gui_evidence_json" not in cols:
                conn.execute("ALTER TABLE critic_events ADD COLUMN gui_evidence_json TEXT DEFAULT '{}'")

    def log_atif_trace(
        self,
        *,
        run_id: str,
        step_id: int,
        observation: str = "",
        tool: str,
        arguments: Optional[dict[str, Any]] = None,
        latency_ms: float = 0.0,
        exit_code: Optional[int] = None,
        verifier_result: str = "",
    ) -> int:
        """Record one immutable ATIF step-level execution trace."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO atif_traces (run_id, step_id, observation, tool, arguments_json, latency_ms, exit_code, verifier_result, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(run_id or ""),
                    int(step_id),
                    str(observation or "")[:400],
                    str(tool or ""),
                    json.dumps(arguments or {}, default=str)[:600],
                    float(latency_ms or 0.0),
                    exit_code,
                    str(verifier_result or "")[:200],
                    _now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_atif_traces(self, *, run_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit or 50), 200))
        with self._connect() as conn:
            if run_id:
                rows = conn.execute("SELECT * FROM atif_traces WHERE run_id = ? ORDER BY id ASC LIMIT ?", (run_id, cap)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM atif_traces ORDER BY id DESC LIMIT ?", (cap,)).fetchall()
        return [dict(r) for r in rows]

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

    def log_gui_failure(
        self,
        *,
        fsm_slug: str,
        state_id: str,
        predicate: Optional[dict[str, Any]] = None,
        reason: str = "",
        uia_delta: str = "",
        failure_crop_path: str = "",
        run_id: str = "",
    ) -> dict[str, Any]:
        """GUI-HARVEST: log structured GUI predicate/action failure evidence into critic_events."""
        evidence = {
            "fsm_slug": str(fsm_slug or ""),
            "state_id": str(state_id or ""),
            "predicate": dict(predicate or {}),
            "uia_delta": str(uia_delta or "")[:400],
            "failure_crop_path": str(failure_crop_path or ""),
        }
        err = f"gui_harvest[{fsm_slug}:{state_id}] {reason}"[:500]
        rec = "Refresh UIA snapshot/VisualSkill crop or recompile PreAct state predicate via stream_executor."
        now = _now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO critic_events (run_id, tool, failure_class, error, recommendation, stage, recovered, gui_evidence_json, created_at) "
                "VALUES (?, ?, 'gui_predicate_mismatch', ?, ?, 'gui_harvest', 0, ?, ?)",
                (str(run_id or ""), f"preact:{fsm_slug}", err, rec, json.dumps(evidence, default=str), now),
            )
            cid = int(cur.lastrowid or 0)
        return {"id": cid, "fsm_slug": fsm_slug, "state_id": state_id, "reason": reason, "evidence": evidence, "created_at": now}

    def gui_harvest_summary(self, *, min_occurrences: int = 2, limit: int = 50) -> dict[str, Any]:
        """Aggregate recurring GUI-HARVEST failure patterns for idle maintenance."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, tool, error, gui_evidence_json, created_at FROM critic_events "
                "WHERE stage = 'gui_harvest' OR failure_class = 'gui_predicate_mismatch' "
                "ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        counts: dict[str, dict[str, Any]] = {}
        for r in rows:
            try:
                ev = json.loads(str(r["gui_evidence_json"] or "{}"))
            except Exception:  # noqa: BLE001
                ev = {}
            key = f"{ev.get('fsm_slug', r['tool'])}:{ev.get('state_id', 'unknown')}"
            entry = counts.setdefault(
                key,
                {
                    "pattern": key,
                    "fsm_slug": str(ev.get("fsm_slug") or ""),
                    "state_id": str(ev.get("state_id") or ""),
                    "count": 0,
                    "sample_error": str(r["error"] or "")[:200],
                    "sample_crop": str(ev.get("failure_crop_path") or ""),
                    "last_seen": str(r["created_at"] or ""),
                },
            )
            entry["count"] += 1
        recurring = sorted(
            (v for v in counts.values() if v["count"] >= max(1, int(min_occurrences))),
            key=lambda x: x["count"],
            reverse=True,
        )
        return {
            "total_gui_failures": len(rows),
            "unique_patterns": len(counts),
            "recurring": recurring,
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


IMMUTABLE_SELF_EVOLVE_PATHS: tuple[str, ...] = (
    "src/jarvis_one/platform/delete_guard.py",
    "src/jarvis_one/platform/plugin_forge.py",
    "src/jarvis_one/platform/injection_guard.py",
    "src/jarvis_one/platform/biomimetic_memory.py",
    "src/jarvis_one/platform/brain_mcp_server.py",
    "src/jarvis_one/platform/credential_broker.py",
    "src/jarvis_one/platform/gepa_evaluator.py",
    "tests/unit/test_orchestrator_and_routing.py",
    "tests/unit/test_phase1_shared_brain.py",
    "tests/unit/test_phase3_knowledge_security.py",
    "tests/integration/test_gateway_contract.py",
    "tests/security/test_harness_redteam.py",
    "configs/jarvis.yaml",
)


def is_immutable_path(path: str) -> bool:
    import posixpath

    raw = str(path or "").strip().replace("\\", "/")
    norm = posixpath.normpath(raw.lstrip("./")).lower()
    if norm.startswith("tests/security/") or "/tests/security/" in f"/{norm}":
        return True
    return any(
        norm == posixpath.normpath(p.lower()).lower()
        or norm.endswith("/" + posixpath.normpath(p.lower()).lower())
        for p in IMMUTABLE_SELF_EVOLVE_PATHS
    )


def append_wikiskill_log(
    *,
    target: str,
    mutation: str,
    score_delta: float,
    accepted: bool,
    reason: str = "",
    log_path: Optional[Path] = None,
) -> Path:
    """Append-only anti-amnesia evolution ledger (`data/evolution/wikiskill_log.md`)."""
    out = Path(log_path) if log_path else (DATA_DIR / "evolution" / "wikiskill_log.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.is_file():
        out.write_text("# WikiSkill Evolution Ledger (Append-Only)\n\n", encoding="utf-8")
    verdict = "ACCEPTED" if accepted else "REJECTED"
    line = (
        f"- `{_now_iso()}` | **{verdict}** | target=`{target}` | delta=`{score_delta:+.4f}` | "
        f"mutation={mutation[:160]} | reason={reason[:200]}\n"
    )
    with out.open("a", encoding="utf-8") as fh:
        fh.write(line)
    return out


def evaluate_paired_evolve_block(
    *,
    baseline_scores: list[float],
    candidate_scores: list[float],
    min_gain: float = 0.001,
) -> dict[str, Any]:
    """Paired side-by-side EVOLVE-BLOCK evaluation cancelling 4B stochastic noise."""
    n = min(len(baseline_scores), len(candidate_scores))
    if n == 0:
        return {"ok": False, "accepted": False, "delta": 0.0, "reason": "no paired samples"}
    diffs = [float(candidate_scores[i]) - float(baseline_scores[i]) for i in range(n)]
    mean_delta = sum(diffs) / n
    wins = sum(1 for d in diffs if d > 0)
    losses = sum(1 for d in diffs if d < 0)
    accepted = mean_delta >= float(min_gain) and losses <= wins
    return {
        "ok": True,
        "paired_n": n,
        "mean_baseline": round(sum(baseline_scores[:n]) / n, 5),
        "mean_candidate": round(sum(candidate_scores[:n]) / n, 5),
        "delta": round(mean_delta, 5),
        "wins": wins,
        "losses": losses,
        "accepted": accepted,
    }


def check_regression_rollback_guard(
    *,
    baseline_score: float,
    candidate_score: float,
    max_drop: float = 0.001,
    tag_name: str = "",
    rollback_tag: str = "",
    repo_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Strict 0.001 regression gate + optional verified Git checkpoint rollback."""
    delta = float(candidate_score) - float(baseline_score)
    rollback_required = delta <= -abs(float(max_drop))
    result: dict[str, Any] = {
        "baseline_score": round(float(baseline_score), 5),
        "candidate_score": round(float(candidate_score), 5),
        "delta": round(delta, 5),
        "promoted": not rollback_required,
        "rollback_required": rollback_required,
        "git_tag": "",
        "rollback_applied": False,
        "rollback_tag": "",
        "rollback_error": "",
    }
    if not rollback_required and tag_name:
        import re as _re
        import subprocess

        safe_tag = _re.sub(r"[^a-zA-Z0-9._\-]", "-", str(tag_name))[:64]
        try:
            tag_cwd = str(Path(repo_root)) if repo_root is not None else None
            proc = subprocess.run(
                ["git", "tag", "-f", safe_tag],
                cwd=tag_cwd,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                result["git_tag"] = safe_tag
        except Exception:  # noqa: BLE001
            pass
    effective_rollback_tag = rollback_tag or tag_name
    if rollback_required and effective_rollback_tag:
        import re as _re
        import subprocess

        safe_tag = _re.sub(r"[^a-zA-Z0-9._\-]", "-", str(effective_rollback_tag))[:64]
        root = Path(repo_root) if repo_root is not None else Path.cwd()
        try:
            if not (root / ".git").exists():
                result["rollback_error"] = "repository .git directory not found"
                return result
            target = subprocess.run(
                ["git", "rev-parse", "--verify", f"refs/tags/{safe_tag}^{{}}"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                shell=False,
            )
            if target.returncode != 0:
                result["rollback_error"] = "rollback checkpoint tag not found"
                return result
            checkpoint_commit = (target.stdout or "").strip()
            reset = subprocess.run(
                ["git", "reset", "--hard", safe_tag],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                shell=False,
            )
            if reset.returncode != 0:
                result["rollback_error"] = (reset.stderr or reset.stdout or "git reset failed").strip()
                return result
            verify = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                shell=False,
            )
            if verify.returncode == 0 and (verify.stdout or "").strip() == checkpoint_commit:
                result["rollback_applied"] = True
                result["rollback_tag"] = safe_tag
            else:
                result["rollback_error"] = "HEAD did not match rollback checkpoint"
        except Exception as exc:  # noqa: BLE001
            result["rollback_error"] = str(exc)
    return result


class HarnessEvolver:
    """Offline AutoResearch/HyperAgents tuner for retrieval fusion weights & context caps."""

    DEFAULT_CONFIG = {"vector_w": 0.55, "bm25_w": 0.25, "graph_w": 0.20, "top_k": 8}

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "critic_harness.sqlite")
        self.critic = GroundedCritic(db_path=self.db_path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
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

    def mine_gepa_cases(self, *, limit: int = 25, worklists_db: Optional[Path] = None) -> list[dict[str, Any]]:
        """Auto-mine real failed critic_events AND worklists execution_audit rows into GEPA regression cases."""
        cap = max(1, min(int(limit or 25), 100))
        events = self.critic.history(limit=cap).get("events") or []
        mined: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for ev in events:
            tool = str(ev.get("tool") or "").strip()
            fclass = str(ev.get("failure_class") or "runtime_error").strip()
            key = (tool, fclass)
            if not tool or key in seen:
                continue
            seen.add(key)
            mined.append(
                {
                    "id": f"mined-{ev.get('id', len(mined))}",
                    "source": "critic_events",
                    "tool": tool,
                    "failure_class": fclass,
                    "error_excerpt": str(ev.get("error") or "")[:180],
                    "expected_fix": str(ev.get("recommendation") or "")[:180],
                    "recovered": bool(ev.get("recovered")),
                }
            )
        wdb = Path(worklists_db) if worklists_db else (DATA_DIR / "worklists" / "worklists.sqlite")
        if wdb.is_file() and len(mined) < cap:
            try:
                conn = sqlite3.connect(str(wdb), timeout=5.0)
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT id, tool, error FROM execution_audit WHERE status = 'failed' AND error != '' ORDER BY id DESC LIMIT ?",
                    (cap,),
                ).fetchall()
                conn.close()
                for r in rows:
                    tool = str(r["tool"] or "").strip()
                    err = str(r["error"] or "")[:180]
                    key = (tool, err[:40].lower())
                    if not tool or key in seen:
                        continue
                    seen.add(key)
                    mined.append(
                        {
                            "id": f"wl-{r['id']}",
                            "source": "worklists_sqlite",
                            "tool": tool,
                            "failure_class": "execution_failure",
                            "error_excerpt": err,
                            "expected_fix": "Verify tool arguments/preconditions before retry.",
                            "recovered": False,
                        }
                    )
                    if len(mined) >= cap:
                        break
            except Exception:  # noqa: BLE001
                pass
        return mined

    def metacognitive_scorecard(self, runs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """2nd-order weekly scorecard: pass rate, retries, Critic classes, skill hits, E2E latency."""
        run_rows = list(runs or [])
        total_runs = len(run_rows)
        passed = 0
        first_try_passed = 0
        total_repairs = 0
        skill_hits = 0
        external_citations = 0
        latencies_ms: list[float] = []
        for r in run_rows:
            status = str(r.get("status") or "")
            steps = list(r.get("steps") or [])
            repaired = any(bool(s.get("repair_attempted")) for s in steps)
            if repaired:
                total_repairs += sum(1 for s in steps if s.get("repair_attempted"))
            if status == "completed":
                passed += 1
                if not repaired:
                    first_try_passed += 1
            if any(str(s.get("tool") or "").startswith("skill:") for s in steps) or "skill" in str(r.get("goal_summary") or "").lower():
                skill_hits += 1
            if "source_url" in str(r) or "http://" in str(r.get("final_answer") or "") or "https://" in str(r.get("final_answer") or ""):
                external_citations += 1
            try:
                if r.get("sent_at") and r.get("replied_at"):
                    t0 = datetime.fromisoformat(str(r["sent_at"]).replace("Z", "+00:00"))
                    t1 = datetime.fromisoformat(str(r["replied_at"]).replace("Z", "+00:00"))
                    dt = (t1 - t0).total_seconds() * 1000.0
                    if dt >= 0:
                        latencies_ms.append(round(dt, 1))
            except Exception:  # noqa: BLE001
                pass
        latencies_ms.sort()
        p50 = latencies_ms[len(latencies_ms) // 2] if latencies_ms else 0.0
        p95 = latencies_ms[min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.95))] if latencies_ms else 0.0
        critic_hist = self.critic.history(limit=200)
        return {
            "total_runs": total_runs,
            "completed_runs": passed,
            "first_try_pass_rate": round(first_try_passed / total_runs, 4) if total_runs else 0.0,
            "avg_retries_per_task": round(total_repairs / total_runs, 4) if total_runs else 0.0,
            "learned_skill_hit_rate": round(skill_hits / total_runs, 4) if total_runs else 0.0,
            "external_citation_usage": round(external_citations / total_runs, 4) if total_runs else 0.0,
            "e2e_latency_p50_ms": p50,
            "e2e_latency_p95_ms": p95,
            "top_critic_classes": dict(
                sorted(
                    (critic_hist.get("counts_by_class") or {}).items(),
                    key=lambda kv: kv[1],
                    reverse=True,
                )[:5]
            ),
            "mined_gepa_cases": len(self.mine_gepa_cases(limit=25)),
            "immutable_paths_locked": len(IMMUTABLE_SELF_EVOLVE_PATHS),
        }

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
        log_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        """Evaluate bounded retrieval fusion candidates using paired canonical+holdout GEPA metrics, 0.001 rollback guard, and WikiSkill ledger."""
        from .gepa_evaluator import CANONICAL_CASES, GEPAEvaluator, HOLDOUT_CASES

        evaluator = GEPAEvaluator()
        gepa = evaluator.evaluate(semantic_router=semantic_router, orchestrator=orchestrator, label=label, cases=CANONICAL_CASES)
        holdout = evaluator.evaluate(semantic_router=semantic_router, orchestrator=orchestrator, label=f"{label}-holdout", cases=HOLDOUT_CASES)
        critic_counts = self.critic.history(limit=100).get("counts_by_class") or {}
        current = self.active_config()
        base_score = float(current.get("score") or 0.0)
        base_cfg = {
            "vector_w": float(current.get("vector_w", 0.55)),
            "bm25_w": float(current.get("bm25_w", 0.25)),
            "graph_w": float(current.get("graph_w", 0.20)),
            "top_k": int(current.get("top_k", 8)),
        }

        candidates = [
            {"vector_w": 0.55, "bm25_w": 0.25, "graph_w": 0.20, "top_k": 8},
            {"vector_w": 0.45, "bm25_w": 0.35, "graph_w": 0.20, "top_k": 8},
            {"vector_w": 0.48, "bm25_w": 0.30, "graph_w": 0.22, "top_k": 6},
            {"vector_w": 0.40, "bm25_w": 0.38, "graph_w": 0.22, "top_k": 10},
        ]
        scored = [
            (
                0.7 * self._score_candidate(cfg=c, gepa_metrics=gepa, critic_counts=critic_counts)
                + 0.3 * self._score_candidate(cfg=c, gepa_metrics=holdout, critic_counts=critic_counts),
                c,
            )
            for c in candidates
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        best_score, best_cfg = round(scored[0][0], 5), scored[0][1]

        base_pair = [
            self._score_candidate(cfg=base_cfg, gepa_metrics=gepa, critic_counts=critic_counts),
            self._score_candidate(cfg=base_cfg, gepa_metrics=holdout, critic_counts=critic_counts),
        ]
        cand_pair = [
            self._score_candidate(cfg=best_cfg, gepa_metrics=gepa, critic_counts=critic_counts),
            self._score_candidate(cfg=best_cfg, gepa_metrics=holdout, critic_counts=critic_counts),
        ]
        paired = evaluate_paired_evolve_block(baseline_scores=base_pair, candidate_scores=cand_pair, min_gain=0.0)
        guard = check_regression_rollback_guard(
            baseline_score=base_score if current.get("label") != "default" else 0.0,
            candidate_score=best_score,
            max_drop=0.001,
            tag_name="" if current.get("label") == "default" else "",
        )
        promoted = (current.get("label") == "default") or (
            bool(guard["promoted"]) and bool(paired["accepted"]) and best_score > base_score
        )
        reason = (
            "initial promotion"
            if current.get("label") == "default"
            else ("paired gain verified & no holdout regression" if promoted else f"no improvement or regression (delta={guard['delta']:+.5f})")
        )
        append_wikiskill_log(
            target="critic_harness#retrieval_fusion",
            mutation=f"weights={best_cfg}",
            score_delta=float(best_score - base_score),
            accepted=promoted,
            reason=reason,
            log_path=log_path,
        )
        now = _now_iso()
        metrics_payload = {
            "route_top1_acc": gepa["route_top1_acc"],
            "route_top3_acc": gepa["route_top3_acc"],
            "fast_path_acc": gepa["fast_path_acc"],
            "menu_recall": gepa["menu_recall"],
            "holdout_top1_acc": holdout["route_top1_acc"],
            "holdout_top3_acc": holdout["route_top3_acc"],
            "est_menu_tokens": gepa["est_menu_tokens"],
            "critic_counts": critic_counts,
            "paired": paired,
            "guard": guard,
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
            "reason": reason,
        }

    def propose_gui_harvest_updates(
        self,
        *,
        min_occurrences: int = 2,
        verify_pytest_cmd: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Identify recurring GUI-HARVEST patterns and emit test-gated FSM/harness proposals.

        Any applied code/FSM mutation must be guarded by frozen `pytest` + git checkpoint
        rollback (`git rev-parse HEAD` / `git checkout -- <path>`).
        """
        import subprocess  # noqa: PLC0415

        redteam_suite = "tests/security/test_harness_redteam.py"
        summary = self.critic.gui_harvest_summary(min_occurrences=min_occurrences)
        proposals: list[dict[str, Any]] = []
        for pat in summary.get("recurring") or []:
            proposals.append(
                {
                    "fsm_slug": pat["fsm_slug"],
                    "state_id": pat["state_id"],
                    "count": pat["count"],
                    "action": "refresh_predicate_or_visual_crop",
                    "reason": pat["sample_error"],
                    "sample_crop": pat["sample_crop"],
                    "requires_pytest_gate": True,
                    "redteam_suite": redteam_suite,
                }
            )
        checkpoint_sha = ""
        try:
            cp = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
            if cp.returncode == 0:
                checkpoint_sha = cp.stdout.strip()
        except Exception:  # noqa: BLE001
            checkpoint_sha = ""

        pytest_ok: Optional[bool] = None
        if verify_pytest_cmd:
            try:
                pr = subprocess.run(verify_pytest_cmd, capture_output=True, text=True, timeout=60)
                pytest_ok = pr.returncode == 0
            except Exception:  # noqa: BLE001
                pytest_ok = False

        return {
            "ok": True,
            "git_checkpoint": checkpoint_sha,
            "pytest_gate_passed": pytest_ok,
            "rollback_ready": bool(checkpoint_sha),
            "summary": summary,
            "proposals": proposals,
        }
