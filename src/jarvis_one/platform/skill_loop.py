"""Hermes-style progressive-disclosure skill loop + curator + GEPA-style gated optimizer.

Design:
  * Each learned skill lives in `skills/learned/<slug>/SKILL.md` (with YAML-ish
    frontmatter) plus an optional parameterized Python helper `helper.py`.
  * Only 1-line summaries register in the Layer 0 `SemanticRouter`; full
    `SKILL.md` instructions load strictly on demand (progressive disclosure).
  * SQLite `skills_curator.sqlite` tracks usage, success/failure counts, and
    automatically archives stale or consistently failing skills.
  * `gepa_evolve_hints()` performs offline reflective optimization over
    Reflexion critiques, gated strictly by a verification callable (`pytest`
    suite) with automatic rollback if verification fails.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .paths import DATA_DIR, REPO_ROOT
from .semantic_router import RouteEntry, SemanticRouter

_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_WIN_PATH_RE = re.compile(r"[a-zA-Z]:[\\/][^\s\"']+")
_STOPWORDS = frozenset({"a", "an", "the", "at", "in", "on", "to", "for", "of", "and", "or", "my", "is", "it", "then"})


def _slugify(text: str) -> str:
    cleaned = _WIN_PATH_RE.sub("", str(text or ""))
    raw_tokens = [tok for tok in _SLUG_RE.sub(" ", cleaned.lower()).split() if tok and tok not in _STOPWORDS]
    if not raw_tokens:
        raw_tokens = _SLUG_RE.sub(" ", str(text or "").lower()).split()
    out: list[str] = []
    total = 0
    for tok in raw_tokens:
        extra = len(tok) + (1 if out else 0)
        if out and total + extra > 42:
            break
        out.append(tok)
        total += extra
    slug = "_".join(out).strip("_")[:48]
    return slug or "learned_skill"


class SkillLoop:
    """Progressive-disclosure `SKILL.md` store, usage curator, and reflective optimizer."""

    def __init__(
        self,
        *,
        skills_dir: Optional[Path] = None,
        db_path: Optional[Path] = None,
    ) -> None:
        self.skills_dir = Path(skills_dir) if skills_dir else (REPO_ROOT / "skills" / "learned")
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "memory" / "skills_curator.sqlite")
        self.skills_dir.mkdir(parents=True, exist_ok=True)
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
                CREATE TABLE IF NOT EXISTS skills (
                    slug TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    tool_chain TEXT DEFAULT '[]',
                    path TEXT NOT NULL,
                    uses INTEGER DEFAULT 0,
                    successes INTEGER DEFAULT 0,
                    failures INTEGER DEFAULT 0,
                    archived INTEGER DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS optimizer_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    candidate_summary TEXT NOT NULL,
                    gate_passed INTEGER NOT NULL,
                    rolled_back INTEGER NOT NULL,
                    detail TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )

    def crystallize(
        self,
        name: str,
        summary: str,
        *,
        instructions: str = "",
        tool_chain: Sequence[str] = (),
        helper_code: Optional[str] = None,
    ) -> dict[str, Any]:
        """Save a verified multi-step workflow as a progressive-disclosure `SKILL.md`."""
        slug = _slugify(name)
        sdir = self.skills_dir / slug
        sdir.mkdir(parents=True, exist_ok=True)
        chain = [str(t) for t in tool_chain if str(t).strip()]
        now = datetime.now(timezone.utc).isoformat()
        md = (
            f"---\n"
            f"name: {name}\n"
            f"slug: {slug}\n"
            f"summary: {summary.strip()}\n"
            f"tools: {json.dumps(chain)}\n"
            f"updated_at: {now}\n"
            f"---\n\n"
            f"# {name}\n\n"
            f"{summary.strip()}\n\n"
            f"## Verified Tool Chain\n"
            + ("\n".join(f"- `{t}`" for t in chain) if chain else "- (none)")
            + ("\n\n## Instructions\n\n" + instructions.strip() if instructions.strip() else "")
            + "\n"
        )
        skill_file = sdir / "SKILL.md"
        skill_file.write_text(md, encoding="utf-8")
        helper_path: Optional[str] = None
        if helper_code and helper_code.strip():
            hf = sdir / "helper.py"
            hf.write_text(helper_code.strip() + "\n", encoding="utf-8")
            helper_path = str(hf)

        # Auto-synthesize deterministic post-condition verifier script for crystallized skills.
        verifier_file = sdir / "verifier.py"
        expected_chain = json.dumps(chain)
        verifier_file.write_text(
            f'"""Auto-synthesized deterministic post-condition verifier for skill `{slug}`."""\n'
            f"EXPECTED_TOOLS = {expected_chain}\n\n"
            "def verify(run_dict):\n"
            '    status = str((run_dict or {}).get("status") or "")\n'
            '    steps = list((run_dict or {}).get("steps") or [])\n'
            '    tools = [str(s.get("tool") or "") for s in steps]\n'
            '    if status != "completed":\n'
            '        return False, f"expected completed, got {status}"\n'
            "    if EXPECTED_TOOLS and not any(t in tools for t in EXPECTED_TOOLS):\n"
            '        return False, f"missing expected tool from {EXPECTED_TOOLS}"\n'
            '    return True, "ok"\n',
            encoding="utf-8",
        )

        # AutoHarness: also synthesize deterministic file/output post-condition check
        try:
            from .self_evolution import synthesize_postcondition_check  # noqa: PLC0415

            harness = synthesize_postcondition_check(summary, expected_paths=[skill_file, verifier_file])
            (sdir / "postconditions.py").write_text(harness["check_code"], encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO skills (slug, name, summary, tool_chain, path, archived, updated_at)
                VALUES (?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    name=excluded.name,
                    summary=excluded.summary,
                    tool_chain=excluded.tool_chain,
                    path=excluded.path,
                    archived=0,
                    updated_at=excluded.updated_at
                """,
                (slug, name, summary.strip(), json.dumps(chain), str(skill_file), now),
            )
        return {
            "ok": True,
            "slug": slug,
            "skill_md": str(skill_file),
            "helper_py": helper_path,
            "verifier_py": str(verifier_file),
            "tool_chain": chain,
        }

    def list_skills(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        where = "" if include_archived else "WHERE archived = 0"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT slug, name, summary, tool_chain, path, uses, successes, failures, archived, updated_at "
                f"FROM skills {where} ORDER BY uses DESC, updated_at DESC"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["tool_chain"] = json.loads(d.get("tool_chain") or "[]")
            except json.JSONDecodeError:
                d["tool_chain"] = []
            d["archived"] = bool(d.get("archived"))
            out.append(d)
        return out

    def load_skill(self, slug: str) -> dict[str, Any]:
        """Progressive disclosure: load full `SKILL.md` contents strictly on demand."""
        key = _slugify(slug)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM skills WHERE slug = ?", (key,)).fetchone()
        if row is None:
            return {"ok": False, "reason": f"unknown skill: {slug}"}
        p = Path(row["path"])
        if not p.is_file():
            return {"ok": False, "reason": f"SKILL.md missing on disk: {p}"}
        return {
            "ok": True,
            "slug": key,
            "name": row["name"],
            "summary": row["summary"],
            "content": p.read_text(encoding="utf-8", errors="replace"),
        }

    def record_outcome(self, slug: str, *, success: bool) -> dict[str, Any]:
        key = _slugify(slug)
        with self._connect() as conn:
            if success:
                conn.execute("UPDATE skills SET uses = uses + 1, successes = successes + 1 WHERE slug = ?", (key,))
            else:
                conn.execute("UPDATE skills SET uses = uses + 1, failures = failures + 1 WHERE slug = ?", (key,))
        return self.curate()

    def curate(self, *, min_uses: int = 3, max_failure_rate: float = 0.65) -> dict[str, Any]:
        """Archive consistently failing learned skills automatically."""
        archived: list[str] = []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT slug, uses, failures FROM skills WHERE archived = 0"
            ).fetchall()
            for r in rows:
                uses = int(r["uses"] or 0)
                fails = int(r["failures"] or 0)
                if uses >= min_uses and (fails / max(1, uses)) >= max_failure_rate:
                    conn.execute("UPDATE skills SET archived = 1 WHERE slug = ?", (r["slug"],))
                    archived.append(str(r["slug"]))
        return {"ok": True, "archived": archived}

    def sync_into_router(self, router: SemanticRouter, *, min_uses: int = 0) -> int:
        """Register ONLY 1-line summaries of active skills into Layer 0 router."""
        active = self.list_skills(include_archived=False)
        synced = 0
        for sk in active:
            uses = int(sk.get("uses") or 0)
            fails = int(sk.get("failures") or 0)
            if uses < min_uses or (uses > 0 and fails >= uses):
                continue
            router.register(
                RouteEntry(
                    name=sk["slug"],
                    description=sk["summary"],
                    kind="skill",
                    category="learned_skill",
                    examples=tuple(sk.get("tool_chain") or []),
                    metadata={"path": sk["path"], "uses": uses},
                )
            )
            synced += 1
        return synced

    def gepa_evolve_hints(
        self,
        reflexions: Sequence[dict[str, Any]],
        *,
        hints_file: Optional[Path] = None,
        gate_fn: Optional[Callable[[], tuple[bool, str]]] = None,
    ) -> dict[str, Any]:
        """Offline reflective hint evolution gated strictly by `gate_fn` with immutable lock, WikiSkill log & auto-rollback."""
        from .critic_harness import append_wikiskill_log, is_immutable_path

        target = Path(hints_file) if hints_file else (DATA_DIR / "memory" / "gepa_hints.json")
        if is_immutable_path(str(target)):
            return {
                "ok": False,
                "updated": False,
                "blocked": True,
                "rolled_back": False,
                "gate_detail": f"immutable path locked: {target}",
                "hints": [],
            }
        target.parent.mkdir(parents=True, exist_ok=True)
        prev_text: Optional[str] = target.read_text(encoding="utf-8") if target.is_file() else None

        lessons: list[str] = []
        seen: set[str] = set()
        for r in reflexions:
            lesson = str(r.get("lesson") or "").strip()
            tool = str(r.get("tool") or "").strip()
            if not lesson:
                continue
            item = f"[{tool}] {lesson[:180]}" if tool else lesson[:180]
            if item not in seen:
                seen.add(item)
                lessons.append(item)

        if not lessons:
            return {"ok": True, "updated": False, "reason": "no reflexion lessons to evolve", "hints": []}

        payload = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "hints": lessons[:20],
        }
        target.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

        gate_passed = True
        gate_detail = "no gate configured"
        rolled_back = False
        if gate_fn is not None:
            try:
                gate_passed, gate_detail = gate_fn()
            except Exception as exc:  # noqa: BLE001
                gate_passed = False
                gate_detail = f"gate raised: {exc}"
            if not gate_passed:
                rolled_back = True
                if prev_text is None:
                    target.unlink(missing_ok=True)
                else:
                    target.write_text(prev_text, encoding="utf-8")

        with self._connect() as conn:
            conn.execute(
                "INSERT INTO optimizer_runs (candidate_summary, gate_passed, rolled_back, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (f"{len(lessons[:20])} reflective hints", int(gate_passed), int(rolled_back), gate_detail[:300], payload["updated_at"]),
            )
        try:
            append_wikiskill_log(
                target=str(target.name),
                mutation=f"{len(lessons[:20])} reflective hints",
                score_delta=0.0 if not rolled_back else -0.001,
                accepted=gate_passed,
                reason=gate_detail,
            )
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": gate_passed,
            "updated": gate_passed,
            "rolled_back": rolled_back,
            "gate_detail": gate_detail,
            "hints": payload["hints"] if gate_passed else [],
        }
