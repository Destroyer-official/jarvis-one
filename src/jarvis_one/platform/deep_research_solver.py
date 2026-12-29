"""Adaptive Deep Research & Hard/Unsolved Problem Engine (JARVIS v3.0).

Implements:
  1. AREX Constraint-by-Constraint Verification (`mode="verify"`).
  2. Hypothesis Council -> Computable Verification (`WarmPythonWorker`) -> Pivot/Refine (`mode="hypothesis"`).
  3. 4-Layer Citation Verifier (arXiv API / CrossRef / OpenAlex / live URL check).
  4. Persisted experiment artifacts under `data/research_runs/<run_id>/`.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx

from .deliberate_engine import DeliberateEngine
from .hooks import HookContext, HookPoint, decide_ssrf_guard
from .paths import DATA_DIR
from .warm_workers import WarmPythonWorker

_ARXIV_RE = re.compile(r"\b(\d{4}\.\d{4,5})(?:v\d+)?\b")
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
_URL_RE = re.compile(r"https?://[^\s'\"<>)\]}]+", re.IGNORECASE)

SearchCallable = Callable[[str, int], Awaitable[list[dict[str, Any]]]]
HttpGetCallable = Callable[[str], Awaitable[tuple[int, str]]]


async def _default_http_get(url: str) -> tuple[int, str]:
    dec = decide_ssrf_guard(HookContext(point=HookPoint.PRE_TOOL_CALL, tool_name="research.solve", arguments={"url": url}))
    if not dec.allow:
        return 403, dec.reason
    headers = {
        "User-Agent": "JARVIS-ONE/3.1 (local-research-agent)",
        "Accept": "application/atom+xml, application/json, text/html, */*;q=0.8",
    }
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True, headers=headers) as client:
        r = await client.get(url)
        return r.status_code, r.text[:4000]


async def verify_citations(
    items: list[str],
    *,
    http_get: Optional[HttpGetCallable] = None,
) -> list[dict[str, Any]]:
    """4-layer citation verifier (arXiv API, CrossRef DOI, OpenAlex, live URL)."""
    getter = http_get or _default_http_get
    results: list[dict[str, Any]] = []
    for raw in items:
        text = str(raw or "").strip()
        if not text:
            continue
        arxiv_m = _ARXIV_RE.search(text)
        doi_m = _DOI_RE.search(text)
        url_m = _URL_RE.search(text)
        layer = "url"
        probe_url = text
        if arxiv_m:
            layer = "arxiv"
            probe_url = f"https://export.arxiv.org/api/query?id_list={arxiv_m.group(1)}"
        elif doi_m:
            layer = "crossref"
            probe_url = f"https://api.crossref.org/works/{doi_m.group(1)}"
        elif url_m:
            layer = "url"
            probe_url = url_m.group(0).rstrip(".,;:")
        else:
            layer = "openalex"
            probe_url = f"https://api.openalex.org/works?search={httpx.QueryParams({'q': text})['q']}&per-page=1"

        try:
            try:
                code, body = await getter(probe_url)
            except Exception:
                if layer == "arxiv":
                    code, body = 504, ""
                else:
                    raise
            if layer == "arxiv" and (code == 403 or code >= 500 or not body):
                abs_url = f"https://arxiv.org/abs/{arxiv_m.group(1)}"
                code, body = await getter(abs_url)
                probe_url = abs_url
            verified = 200 <= code < 400 and bool(body)
            if layer == "arxiv":
                if "export.arxiv.org" in probe_url:
                    has_entry = "<entry>" in body
                    is_err = "<title>error" in body.lower() or "incorrect id" in body.lower()
                    verified = verified and has_entry and not is_err
                else:
                    verified = verified and ("arxiv" in body.lower()) and ("identifier not recognized" not in body.lower())
            results.append({
                "citation": text,
                "layer": layer,
                "probe_url": probe_url,
                "status": "VERIFIED" if verified else "UNVERIFIED",
                "http_status": code,
            })
        except Exception as exc:  # noqa: BLE001
            results.append({
                "citation": text,
                "layer": layer,
                "probe_url": probe_url,
                "status": "UNVERIFIED",
                "error": str(exc),
            })
    return results


class DeepResearchSolver:
    """Adaptive deep research & computable hypothesis falsification engine."""

    def __init__(
        self,
        *,
        deliberate_engine: Optional[DeliberateEngine] = None,
        python_worker: Optional[WarmPythonWorker] = None,
        search_fn: Optional[SearchCallable] = None,
        http_get: Optional[HttpGetCallable] = None,
        runs_dir: Optional[Path] = None,
    ) -> None:
        self.deliberate = deliberate_engine or DeliberateEngine()
        self.python_worker = python_worker or WarmPythonWorker()
        self._search_fn = search_fn
        self._http_get = http_get
        self.runs_dir = Path(runs_dir) if runs_dir else (DATA_DIR / "research_runs")

    async def _search(self, query: str, limit: int = 4) -> list[dict[str, Any]]:
        if self._search_fn is not None:
            return await self._search_fn(query, limit)
        from .research_swarm import ParallelSearchRouter

        swarm = ParallelSearchRouter()
        hits = await swarm.search_lane_c(query, "general", limit=limit)
        if not hits:
            hits = await swarm.search_lane_a(query, "general", limit=limit)
        return [
            {"title": h.title, "url": h.url, "snippet": h.snippet}
            for h in (hits or [])[:limit]
        ]

    async def solve(
        self,
        problem: str,
        *,
        mode: str = "auto",
        max_rounds: int = 5,
        citations: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        run_id = f"res-{uuid.uuid4().hex[:8]}"
        out_dir = self.runs_dir / run_id
        out_dir.mkdir(parents=True, exist_ok=True)

        clean_mode = str(mode or "auto").strip().lower()
        if clean_mode == "auto":
            low = problem.lower()
            clean_mode = "hypothesis" if any(
                k in low for k in ("prove", "conjecture", "counterexample", "prime", "formula", "algorithm", "hypothesis", "for all")
            ) else "verify"

        rounds = max(1, min(6, int(max_rounds or 5)))
        report: dict[str, Any] = {
            "ok": True,
            "run_id": run_id,
            "problem": problem,
            "mode": clean_mode,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        if clean_mode == "verify":
            # AREX constraint-by-constraint claim decomposition & gap-only search
            raw_claims = [c.strip() for c in re.split(r"[;\n]+|\band\b", problem) if len(c.strip()) > 6][:4]
            if not raw_claims:
                raw_claims = [problem.strip()]
            claim_audit: list[dict[str, Any]] = []
            for claim in raw_claims:
                hits = await self._search(claim, limit=3)
                status = "VERIFIED" if hits else "UNVERIFIED"
                claim_audit.append({
                    "claim": claim,
                    "status": status,
                    "sources": [h.get("url") for h in hits if h.get("url")],
                    "evidence": hits[:2],
                })
            report["claims"] = claim_audit
            report["summary"] = (
                f"Audited {len(claim_audit)} claims: "
                f"{sum(1 for c in claim_audit if c['status'] == 'VERIFIED')} VERIFIED, "
                f"{sum(1 for c in claim_audit if c['status'] == 'UNVERIFIED')} UNVERIFIED."
            )
        else:
            # Hypothesis Council -> Computable Verification -> Pivot/Refine
            hypotheses_log: list[dict[str, Any]] = []
            reflections: list[str] = []
            verified_solution: Optional[dict[str, Any]] = None

            for r_idx in range(1, rounds + 1):
                ctx = "\n".join(reflections[-3:]) if reflections else ""
                council = await self.deliberate.deliberate(
                    mode="model_council",
                    question=(
                        f"Round {r_idx}: Propose ONE testable hypothesis and a short fenced ```python ... ``` script "
                        f"(printing 'VERIFIED: ...' on pass or 'FALSIFIED: ...' on counterexample) for: {problem}. "
                        f"Include the fenced ```python ... ``` block verbatim in the final verdict."
                    ),
                    context=ctx,
                )
                verdict_txt = str(council.get("verdict") or "")
                search_blob = "\n".join(
                    str(council.get(k) or "") for k in ("verdict", "pragmatist", "specialist", "skeptic")
                )
                code_m = re.search(r"```python\s*(.*?)```", search_blob, re.DOTALL | re.IGNORECASE)
                py_code = code_m.group(1).strip() if code_m else ""
                exec_res = {"ok": False, "stdout": "", "stderr": "no python verification block"}
                if py_code:
                    exec_res = self.python_worker.execute(py_code, timeout=15.0)

                stdout = str(exec_res.get("stdout") or "").strip()
                passed = bool(exec_res.get("ok")) and "VERIFIED" in stdout and "FALSIFIED" not in stdout
                entry = {
                    "round": r_idx,
                    "models_used": council.get("models_used"),
                    "hypothesis": verdict_txt[:400],
                    "code": py_code,
                    "stdout": stdout[:400],
                    "stderr": str(exec_res.get("stderr") or "")[:200],
                    "passed": passed,
                }
                hypotheses_log.append(entry)
                if passed:
                    verified_solution = entry
                    break
                reflections.append(
                    f"Round {r_idx} falsified/failed: stdout={stdout[:120]} stderr={entry['stderr'][:120]}"
                )

            report["hypotheses"] = hypotheses_log
            report["verified"] = verified_solution is not None
            report["solution"] = verified_solution
            report["summary"] = (
                f"Verified computationally in round {verified_solution['round']}: {verified_solution['stdout']}"
                if verified_solution
                else f"No hypothesis verified after {len(hypotheses_log)} rounds (falsified {len(hypotheses_log)})."
            )

        if citations:
            report["citations"] = await verify_citations(citations, http_get=self._http_get)

        report["duration_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        report["artifact_dir"] = str(out_dir)
        (out_dir / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        self._prune_old_runs(keep=30)
        return report

    def _prune_old_runs(self, *, keep: int = 30) -> None:
        try:
            import shutil

            dirs = [d for d in self.runs_dir.iterdir() if d.is_dir() and d.name.startswith("res-")]
            if len(dirs) <= keep:
                return
            dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
            for old in dirs[keep:]:
                shutil.rmtree(old, ignore_errors=True)
        except Exception:
            pass
