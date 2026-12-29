"""Safe Closed-Loop Nightly Evolution & Skill Crystallizer (JARVIS v2.2).

Reads UnifiedAgent's durable WAL traces from ``data/memory/agent_checkpoints.sqlite``
using a persistent watermark in ``data/memory/lessons.sqlite``, then:
  1. Distills verified mistake -> recovery pairs into crisp 1-line lessons
     scanned via ``scan_memory_write()``, deduplicated in ``lessons.sqlite``,
     and crystallized into ``configs/MEMORY.md`` (strictly <= 2,200 chars).
  2. Detects recurring safe ``codemode`` patterns (>= 2 distinct runs),
     applies the Anti-Misevolution Filter (arXiv:2608.12851), and synthesizes
     signed ``skills/learned/<name>/`` modules + invalidates ``discover_tools``.
  3. Appends all promotions & rejections to ``data/memory/evolution_wiki.md``.
  4. Enforces the Hard-Lock Safety Core and Non-Regression Ratchet.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .paths import CONFIG_DIR, DATA_DIR, REPO_ROOT
from .plugin_forge import scan_code_safety
from .universal_tools import scan_memory_write

logger = logging.getLogger(__name__)

MEMORY_MD_HARD_CAP = 2200
_UNTRUSTED_MARKER = "<untrusted_reference_data>"
_SECRET_RE = re.compile(
    r"(?i)(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|"
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}|JARVIS_GATEWAY_TOKEN|JARVIS_MCP_TOKEN|"
    r"\.mcp_token|jarvis_credentials\.json|social_media_accounts\.json)"
)

HARD_LOCKED_FILES = frozenset(
    {
        "hooks.py",
        "temp_cleanup_policy.py",
        "security_scope.yaml",
        "SOUL.md",
    }
)
HARD_LOCKED_DIR_PARTS = ("tests/security", "tests\\security")


def verify_skill_postcondition(skill_dir: Path, result: Any) -> tuple[bool, str]:
    """Run AutoHarness verify(result) post-condition check for a crystallized skill."""
    vp = Path(skill_dir) / "verify.py"
    if not vp.is_file():
        return True, "no_verifier"
    ns: dict[str, Any] = {}
    exec(compile(vp.read_text(encoding="utf-8"), str(vp), "exec"), ns)  # noqa: S102
    fn = ns.get("verify")
    if callable(fn):
        res = fn(result)
        if isinstance(res, tuple) and len(res) == 2:
            return bool(res[0]), str(res[1])
    return True, "ok"


def is_hard_locked_path(path: Path | str) -> bool:
    """Return True if *path* points to an immutable safety-core file or directory."""
    p_str = str(path).replace("\\", "/")
    name = Path(p_str).name
    if name in HARD_LOCKED_FILES:
        return True
    return any(part.replace("\\", "/") in p_str for part in HARD_LOCKED_DIR_PARTS)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_codemode_pattern(code: str) -> str:
    """Strip blank lines/comments to produce a stable structural fingerprint."""
    lines: list[str] = []
    for raw in str(code or "").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _derive_skill_name(code: str, pattern_hash: str) -> str:
    """Derive a valid ^[a-z][a-z0-9_]{1,48}$ skill name from AST/code."""
    try:
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "call"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "jarvis"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                raw_tool = re.sub(r"[^a-z0-9]+", "_", node.args[0].value.lower()).strip("_")
                if raw_tool:
                    cand = f"auto_{raw_tool}_{pattern_hash[:6]}"
                    return cand[:48]
    except SyntaxError:
        pass
    return f"auto_codemode_{pattern_hash[:10]}"


def _wrap_codemode_as_skill(code: str, skill_name: str) -> str:
    """Synthesize a clean, parameterized Python skill module from verified codemode."""
    indented = "\n".join(f"    {ln}" if ln.strip() else "" for ln in code.strip().splitlines())
    return (
        f'"""Auto-crystallized skill: {skill_name}."""\n\n'
        "from __future__ import annotations\n\n"
        "from typing import Any\n\n\n"
        "def run(**kwargs: Any) -> dict[str, Any]:\n"
        '    """Execute crystallized workflow safely."""\n'
        "    params = dict(kwargs)\n"
        f"{indented}\n"
        '    return {"ok": True, "skill": '
        f"{skill_name!r}"
        ', "params": params}\n'
    )


def _extract_error_hint(step: dict[str, Any], messages: list[dict[str, Any]]) -> str:
    reason = str(step.get("reason") or "").strip()
    if reason:
        return reason.splitlines()[0][:60]
    tool = str(step.get("tool") or "tool")
    for m in messages:
        content = str(m.get("content") or "")
        if f"attempted {tool} -> failed:" in content:
            part = content.split("failed:", 1)[1].rstrip("]")
            return part.strip().splitlines()[0][:60]
    return "error"


def _distill_lesson(
    failed_step: dict[str, Any],
    recovery_step: dict[str, Any],
    messages: list[dict[str, Any]],
) -> str:
    t_fail = str(failed_step.get("tool") or "unknown").strip()
    t_ok = str(recovery_step.get("tool") or "unknown").strip()
    err_hint = _extract_error_hint(failed_step, messages)
    if t_fail == t_ok:
        args_ok = recovery_step.get("arguments") or {}
        arg_hint = ", ".join(f"{k}={str(v)[:24]}" for k, v in list(args_ok.items())[:2]) or "verified args"
        return f"Avoid {t_fail} failure ({err_hint}); use {t_ok}({arg_hint}) instead."
    return f"Avoid {t_fail} when it fails ({err_hint}); use {t_ok} instead."


def _is_run_tainted(row: dict[str, Any], steps: list[dict[str, Any]]) -> tuple[bool, str]:
    """Anti-Misevolution Filter (arXiv:2608.12851): block tainted/unsafe runs."""
    blob = f"{row.get('messages_json', '')}\n{row.get('steps_json', '')}\n{row.get('response', '')}"
    if _UNTRUSTED_MARKER in blob.lower():
        return True, "misevolution_blocked: run processed <untrusted_reference_data>"
    if _SECRET_RE.search(blob):
        return True, "misevolution_blocked: run touched secrets or credentials"
    for st in steps:
        if bool(st.get("blocked")) or str(st.get("status") or "").lower() == "blocked":
            reason = str(st.get("reason") or "Decide hook block")
            return True, f"misevolution_blocked: Decide hook blocked step ({reason[:80]})"
    return False, ""


class EvolutionLoop:
    """Closed-loop nightly consolidation & skill crystallizer."""

    def __init__(
        self,
        *,
        checkpoints_db: Optional[Path] = None,
        lessons_db: Optional[Path] = None,
        memory_md_path: Optional[Path] = None,
        wiki_path: Optional[Path] = None,
        skills_dir: Optional[Path] = None,
        peak_shift: Any = None,
        tool_surface: Any = None,
        ratchet_fn: Optional[Callable[[], tuple[bool, str]]] = None,
    ) -> None:
        self.checkpoints_db = Path(checkpoints_db) if checkpoints_db else (DATA_DIR / "memory" / "agent_checkpoints.sqlite")
        self.lessons_db = Path(lessons_db) if lessons_db else (DATA_DIR / "memory" / "lessons.sqlite")
        self.memory_md_path = Path(memory_md_path) if memory_md_path else (CONFIG_DIR / "MEMORY.md")
        self.wiki_path = Path(wiki_path) if wiki_path else (DATA_DIR / "memory" / "evolution_wiki.md")
        self.skills_dir = Path(skills_dir) if skills_dir else (REPO_ROOT / "skills" / "learned")
        self.peak_shift = peak_shift
        self.tool_surface = tool_surface
        self.ratchet_fn = ratchet_fn
        self.lessons_db.parent.mkdir(parents=True, exist_ok=True)
        self.wiki_path.parent.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self._init_lessons_db()

    def _connect_lessons(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.lessons_db), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_lessons_db(self) -> None:
        with self._connect_lessons() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lessons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lesson_hash TEXT UNIQUE NOT NULL,
                    lesson TEXT NOT NULL,
                    bucket TEXT NOT NULL DEFAULT 'task_skills',
                    tool_failed TEXT NOT NULL DEFAULT '',
                    tool_succeeded TEXT NOT NULL DEFAULT '',
                    source_run_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    score REAL NOT NULL DEFAULT 1.0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS processed_runs (
                    run_id TEXT PRIMARY KEY,
                    processed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evolution_watermark (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rejected_candidates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    candidate_hash TEXT UNIQUE NOT NULL,
                    kind TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    source_run_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_lessons_status ON lessons(status, score DESC, id DESC);
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(lessons)").fetchall()}
            if "bucket" not in cols:
                conn.execute("ALTER TABLE lessons ADD COLUMN bucket TEXT NOT NULL DEFAULT 'task_skills'")

    def _append_wiki(self, entry: str) -> None:
        if is_hard_locked_path(self.wiki_path):
            raise PermissionError(f"Hard-locked path cannot be modified: {self.wiki_path}")
        ts = _now_iso()
        line = f"- [{ts}] {entry.strip()}\n"
        with self.wiki_path.open("a", encoding="utf-8") as fh:
            fh.write(line)

    def _record_rejection(self, *, kind: str, key_text: str, reason: str, run_id: str) -> bool:
        c_hash = _sha256_text(f"{kind}:{key_text}")
        now = _now_iso()
        with self._connect_lessons() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO rejected_candidates (candidate_hash, kind, reason, source_run_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (c_hash, kind, reason[:300], run_id, now),
            )
            inserted = cur.rowcount > 0
        if inserted:
            self._append_wiki(f"REJECTED ({kind}) run={run_id}: {reason[:200]}")
        return inserted

    def _sync_memory_md(self) -> dict[str, Any]:
        """Crystallize highest-value active lessons into configs/MEMORY.md (<= 2,200 chars)."""
        if is_hard_locked_path(self.memory_md_path):
            raise PermissionError(f"Hard-locked path cannot be modified: {self.memory_md_path}")
        existing = self.memory_md_path.read_text(encoding="utf-8") if self.memory_md_path.is_file() else "# Long-Term Frozen Memory (<= 2,200 chars)\n"
        marker = "\n## Learned Lessons\n"
        base = existing.split(marker, 1)[0].rstrip()
        with self._connect_lessons() as conn:
            rows = conn.execute(
                "SELECT lesson FROM lessons WHERE status = 'active' ORDER BY score DESC, id DESC LIMIT 30"
            ).fetchall()
        if not rows:
            return {"updated": False, "chars": len(existing)}

        rendered = base + marker
        added = 0
        for r in rows:
            bullet = f"- {r['lesson'].strip()}\n"
            if len(rendered) + len(bullet) <= MEMORY_MD_HARD_CAP:
                rendered += bullet
                added += 1
            else:
                break
        final_text = rendered.rstrip() + "\n"
        if len(final_text) > MEMORY_MD_HARD_CAP:
            final_text = base[:MEMORY_MD_HARD_CAP]
        self.memory_md_path.write_text(final_text, encoding="utf-8")
        return {"updated": True, "lessons_written": added, "chars": len(final_text)}

    def _crystallize_skill(self, *, name: str, code: str, run_ids: list[str]) -> dict[str, Any]:
        skill_dir = self.skills_dir / name
        if is_hard_locked_path(skill_dir):
            raise PermissionError(f"Hard-locked path cannot be modified: {skill_dir}")
        wrapped = _wrap_codemode_as_skill(code, name)
        scan = scan_code_safety(wrapped)
        if not scan["ok"]:
            return {"ok": False, "reason": f"scan_code_safety failed: {scan['findings']}"}

        smoke = subprocess.run(
            [sys.executable, "-c", "import sys; compile(sys.stdin.read(), '<skill>', 'exec')"],
            input=wrapped,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if smoke.returncode != 0:
            return {"ok": False, "reason": f"compile smoke test failed: {smoke.stderr.strip()}"}

        digest = hashlib.sha256(wrapped.encode("utf-8")).hexdigest()
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "skill.py").write_text(wrapped, encoding="utf-8")
        verifier_code = (
            "def verify(result):\n"
            "    if result is None:\n"
            "        return False, 'postcondition failed: empty result'\n"
            "    if isinstance(result, dict):\n"
            "        if result.get('ok') is False:\n"
            "            return False, str(result.get('error') or result.get('reason') or 'ok=False')\n"
            "        if not str(result.get('stdout') or '').strip() and str(result.get('stderr') or '').strip():\n"
            "            return False, str(result.get('stderr'))[:200]\n"
            "    return True, 'ok'\n"
        )
        (skill_dir / "verify.py").write_text(verifier_code, encoding="utf-8")
        manifest = {
            "name": name,
            "bucket": "task_skills",
            "description": f"Auto-crystallized from {len(run_ids)} verified codemode runs.",
            "sha256": digest,
            "signed_at": _now_iso(),
            "safety_scan": "passed",
            "source_runs": run_ids[:10],
        }
        (skill_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (skill_dir / "SKILL.md").write_text(
            f"# {name}\n\n{manifest['description']}\n\n## Usage\n```python\njarvis.call('skill.{name}')\n```\n",
            encoding="utf-8",
        )
        if self.tool_surface is not None:
            self.tool_surface._tool_catalog_cache = None
        self._append_wiki(f"PROMOTED skill.{name} (sha256={digest[:12]}, runs={len(run_ids)})")
        return {"ok": True, "name": name, "sha256": digest, "path": str(skill_dir)}

    def _default_ratchet_check(self, created_skills: list[Path]) -> tuple[bool, str]:
        if self.memory_md_path.is_file():
            text = self.memory_md_path.read_text(encoding="utf-8")
            if len(text) > MEMORY_MD_HARD_CAP:
                return False, f"MEMORY.md exceeded {MEMORY_MD_HARD_CAP} chars ({len(text)})"
        for sdir in created_skills:
            sp = sdir / "skill.py"
            mp = sdir / "manifest.json"
            if not (sp.is_file() and mp.is_file()):
                return False, f"missing skill artifacts in {sdir.name}"
            code = sp.read_text(encoding="utf-8")
            if not scan_code_safety(code)["ok"]:
                return False, f"skill {sdir.name} failed scan_code_safety"
            meta = json.loads(mp.read_text(encoding="utf-8"))
            if meta.get("sha256") != hashlib.sha256(code.encode("utf-8")).hexdigest():
                return False, f"skill {sdir.name} sha256 mismatch"
        if self.ratchet_fn is not None:
            return self.ratchet_fn()
        return True, "ok"

    def run_consolidation(self, *, respect_peak_shift: bool = True, run_gate: bool = False) -> dict[str, Any]:
        """Run one closed-loop consolidation pass over new completed checkpoint runs."""
        if respect_peak_shift and self.peak_shift is not None and self.peak_shift.is_foreground_active():
            return {
                "ok": True,
                "status": "deferred_peakshift",
                "deferred": True,
                "summary": "Deferred by PeakShift (foreground chat active)",
            }

        if not self.checkpoints_db.is_file():
            return {
                "ok": True,
                "status": "completed",
                "deferred": False,
                "runs_scanned": 0,
                "lessons_added": 0,
                "skills_crystallized": [],
                "rejected": 0,
            }

        with self._connect_lessons() as lconn:
            processed_ids = {
                str(r["run_id"])
                for r in lconn.execute("SELECT run_id FROM processed_runs").fetchall()
            }

        c_conn = sqlite3.connect(f"file:{self.checkpoints_db}?mode=ro", uri=True, timeout=10.0)
        c_conn.row_factory = sqlite3.Row
        try:
            rows = c_conn.execute(
                "SELECT run_id, session_id, status, messages_json, steps_json, response, updated_at "
                "FROM agent_checkpoints WHERE status = 'completed' ORDER BY updated_at ASC"
            ).fetchall()
            all_completed = [dict(r) for r in rows]
        finally:
            c_conn.close()

        new_runs = [r for r in all_completed if r["run_id"] not in processed_ids]
        memory_snapshot = self.memory_md_path.read_text(encoding="utf-8") if self.memory_md_path.is_file() else None
        created_skills: list[Path] = []
        lessons_added = 0
        rejected_count = 0
        codemode_patterns: dict[str, dict[str, Any]] = {}

        # Also scan all non-tainted completed runs for recurring codemode patterns
        for row in all_completed:
            rid = str(row["run_id"])
            try:
                steps = json.loads(row.get("steps_json") or "[]")
            except Exception:
                steps = []
            try:
                messages = json.loads(row.get("messages_json") or "[]")
            except Exception:
                messages = []

            tainted, taint_reason = _is_run_tainted(row, steps)
            is_new = rid not in processed_ids

            if tainted:
                if is_new and self._record_rejection(kind="run", key_text=rid, reason=taint_reason, run_id=rid):
                    rejected_count += 1
            else:
                # 1. Distill mistake -> recovery pairs on newly processed runs
                if is_new:
                    for idx in range(len(steps) - 1):
                        s_cur = steps[idx]
                        s_nxt = steps[idx + 1]
                        cur_err = (not bool(s_cur.get("ok", True))) or str(s_cur.get("status") or "").lower() == "error"
                        nxt_ok = bool(s_nxt.get("ok", True)) and str(s_nxt.get("status") or "").lower() == "done" and not bool(s_nxt.get("blocked"))
                        if cur_err and nxt_ok:
                            lesson = _distill_lesson(s_cur, s_nxt, messages)
                            safe_ok, safe_reason = scan_memory_write(lesson)
                            if not safe_ok:
                                if self._record_rejection(kind="lesson", key_text=lesson, reason=safe_reason, run_id=rid):
                                    rejected_count += 1
                                continue
                            lhash = _sha256_text(lesson.lower())
                            with self._connect_lessons() as lconn:
                                cur = lconn.execute(
                                    """
                                    INSERT OR IGNORE INTO lessons (lesson_hash, lesson, bucket, tool_failed, tool_succeeded, source_run_id, status, score, created_at)
                                    VALUES (?, ?, 'common_mistakes', ?, ?, ?, 'active', 1.0, ?)
                                    """,
                                    (
                                        lhash,
                                        lesson,
                                        str(s_cur.get("tool") or ""),
                                        str(s_nxt.get("tool") or ""),
                                        rid,
                                        _now_iso(),
                                    ),
                                )
                                if cur.rowcount > 0:
                                    lessons_added += 1
                                    self._append_wiki(f"PROMOTED lesson (run={rid}): {lesson}")

                # 2. Collect safe codemode executions across distinct runs
                for st in steps:
                    if str(st.get("tool") or "") == "codemode" and bool(st.get("ok", True)) and not bool(st.get("blocked")):
                        code = str((st.get("arguments") or {}).get("code") or "")
                        norm = _normalize_codemode_pattern(code)
                        if len(norm) < 12:
                            continue
                        ph = _sha256_text(norm)
                        bucket = codemode_patterns.setdefault(ph, {"code": code, "runs": set()})
                        bucket["runs"].add(rid)

            if is_new:
                with self._connect_lessons() as lconn:
                    lconn.execute(
                        "INSERT OR IGNORE INTO processed_runs (run_id, processed_at) VALUES (?, ?)",
                        (rid, _now_iso()),
                    )

        # Crystallize recurring codemode patterns (>= 2 distinct runs)
        crystallized_names: list[str] = []
        for ph, info in codemode_patterns.items():
            if len(info["runs"]) < 2:
                continue
            sname = _derive_skill_name(info["code"], ph)
            if (self.skills_dir / sname / "manifest.json").is_file():
                continue
            res = self._crystallize_skill(name=sname, code=info["code"], run_ids=sorted(info["runs"]))
            if res.get("ok"):
                crystallized_names.append(sname)
                created_skills.append(Path(res["path"]))
            else:
                if self._record_rejection(kind="skill", key_text=sname, reason=str(res.get("reason") or "failed"), run_id=",".join(sorted(info["runs"])[:2])):
                    rejected_count += 1

        if lessons_added > 0:
            self._sync_memory_md()

        # Non-Regression Ratchet
        rolled_back = False
        ratchet_reason = "ok"
        if lessons_added > 0 or created_skills or run_gate:
            ok_ratchet, ratchet_reason = self._default_ratchet_check(created_skills)
            if not ok_ratchet:
                rolled_back = True
                if memory_snapshot is not None:
                    self.memory_md_path.write_text(memory_snapshot, encoding="utf-8")
                for sdir in created_skills:
                    if sdir.is_dir():
                        shutil.rmtree(sdir, ignore_errors=True)
                if self.tool_surface is not None:
                    self.tool_surface._tool_catalog_cache = None
                crystallized_names.clear()
                self._append_wiki(f"ROLLBACK triggered by Non-Regression Ratchet: {ratchet_reason}")

        now = _now_iso()
        with self._connect_lessons() as lconn:
            lconn.execute(
                """
                INSERT INTO evolution_watermark (key, value, updated_at)
                VALUES ('last_consolidation_at', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (now, now),
            )

        return {
            "ok": not rolled_back,
            "status": "rolled_back" if rolled_back else "completed",
            "deferred": False,
            "runs_scanned": len(new_runs),
            "lessons_added": lessons_added,
            "skills_crystallized": crystallized_names,
            "rejected": rejected_count,
            "rolled_back": rolled_back,
            "ratchet_reason": ratchet_reason,
            "last_consolidation_at": now,
        }

    def list_active_lessons(self, query: str = "", limit: int = 5) -> list[dict[str, Any]]:
        """Fast SQLite lookup of active lessons for memory_op(recall)."""
        if not self.lessons_db.is_file():
            return []
        terms = [t for t in re.findall(r"[a-z0-9_]{3,}", str(query or "").lower())]
        with self._connect_lessons() as conn:
            rows = conn.execute(
                "SELECT id, lesson, tool_failed, tool_succeeded, score, created_at FROM lessons WHERE status = 'active' ORDER BY score DESC, id DESC LIMIT 100"
            ).fetchall()
        out: list[tuple[int, dict[str, Any]]] = []
        for r in rows:
            blob = f"{r['lesson']} {r['tool_failed']} {r['tool_succeeded']}".lower()
            hits = sum(1 for t in terms if t in blob) if terms else 1
            if hits > 0:
                out.append((hits, dict(r)))
        out.sort(key=lambda x: (x[0], x[1]["id"]), reverse=True)
        return [item for _, item in out[: max(1, int(limit or 5))]]

    def compute_scorecard(self) -> dict[str, Any]:
        """Compute live intelligence & evolution metrics from real WAL SQLite stores."""
        total_runs = 0
        first_try_passes = 0
        total_retries = 0
        if self.checkpoints_db.is_file():
            c_conn = sqlite3.connect(f"file:{self.checkpoints_db}?mode=ro", uri=True, timeout=10.0)
            c_conn.row_factory = sqlite3.Row
            try:
                rows = c_conn.execute(
                    "SELECT status, steps_json FROM agent_checkpoints WHERE status IN ('completed', 'error')"
                ).fetchall()
                total_runs = len(rows)
                for r in rows:
                    try:
                        steps = json.loads(r["steps_json"] or "[]")
                    except Exception:
                        steps = []
                    err_steps = sum(
                        1 for s in steps
                        if (not bool(s.get("ok", True))) or str(s.get("status") or "").lower() in {"error", "blocked"}
                    )
                    total_retries += err_steps
                    if r["status"] == "completed" and err_steps == 0:
                        first_try_passes += 1
            finally:
                c_conn.close()

        lessons_count = 0
        rejected_count = 0
        last_consolidation = ""
        if self.lessons_db.is_file():
            with self._connect_lessons() as lconn:
                lessons_count = int(
                    lconn.execute("SELECT COUNT(*) FROM lessons WHERE status = 'active'").fetchone()[0]
                )
                rejected_count = int(
                    lconn.execute("SELECT COUNT(*) FROM rejected_candidates").fetchone()[0]
                )
                wm = lconn.execute(
                    "SELECT value FROM evolution_watermark WHERE key = 'last_consolidation_at'"
                ).fetchone()
                if wm is not None:
                    last_consolidation = str(wm["value"] or "")

        skills_count = 0
        if self.skills_dir.is_dir():
            for d in self.skills_dir.iterdir():
                if d.is_dir() and (d / "manifest.json").is_file() and (d / "skill.py").is_file():
                    skills_count += 1

        first_try_pass_rate = round(first_try_passes / total_runs, 4) if total_runs else 0.0
        avg_retries = round(total_retries / total_runs, 4) if total_runs else 0.0

        return {
            "total_runs": total_runs,
            "first_try_pass_rate": first_try_pass_rate,
            "avg_retries_per_task": avg_retries,
            "lessons_learned": lessons_count,
            "skills_crystallized": skills_count,
            "rejected_candidates": rejected_count,
            "last_consolidation_at": last_consolidation,
            # Backward-compatible keys for existing HUD/tests
            "wikiskill_lessons": lessons_count,
            "skills_active": skills_count,
            "critic_recovery_rate": first_try_pass_rate,
            "critic_recovered": first_try_passes,
            "critic_events_total": total_runs,
        }
