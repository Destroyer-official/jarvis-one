"""Unit tests for DeepResearchSolver (hypothesis falsification + pivot + 4-layer citations)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from jarvis_one.platform.deep_research_solver import DeepResearchSolver
from jarvis_one.platform.deliberate_engine import DeliberateEngine


def test_hypothesis_falsification_pivot_and_citations(tmp_path: Path) -> None:
    call_idx = {"n": 0}

    async def _fake_council_llm(model: str, messages: list[dict], max_tokens: int) -> str:
        call_idx["n"] += 1
        # Round 1 (3 calls: pragmatist, skeptic, synthesizer): falsified hypothesis (n=41 -> 41^2+41+41 not prime)
        if call_idx["n"] <= 3:
            return (
                "Hypothesis 1: n^2 + n + 41 is prime for all n >= 0.\n"
                "```python\n"
                "n = 40\n"
                "val = n*n + n + 41\n"
                "is_p = all(val % d != 0 for d in range(2, int(val**0.5)+1))\n"
                "print('VERIFIED: prime' if is_p else f'FALSIFIED: n={n} val={val} composite')\n"
                "```"
            )
        # Round 2: pivoted verified hypothesis
        return (
            "Hypothesis 2: Goldbach holds for all even integers 4..100.\n"
            "```python\n"
            "def is_p(x): return x > 1 and all(x % d != 0 for d in range(2, int(x**0.5)+1))\n"
            "ok = all(any(is_p(a) and is_p(n-a) for a in range(2, n)) for n in range(4, 102, 2))\n"
            "print('VERIFIED: Goldbach 4..100' if ok else 'FALSIFIED: counterexample')\n"
            "```"
        )

    async def _fake_http_get(url: str) -> tuple[int, str]:
        if "2608.06410" in url:
            return 200, "<feed><entry><title>ADIAS</title></entry></feed>"
        return 404, ""

    solver = DeepResearchSolver(
        deliberate_engine=DeliberateEngine(llm_call=_fake_council_llm, ram_pct_fn=lambda: 60.0),
        http_get=_fake_http_get,
        runs_dir=tmp_path / "runs",
    )
    try:
        res = asyncio.run(
            solver.solve(
                "Test Euler polynomial n^2+n+41 or Goldbach 4..100",
                mode="hypothesis",
                max_rounds=3,
                citations=["arXiv:2608.06410", "https://nonexistent.invalid/paper"],
            )
        )
        assert res["ok"] is True
        assert res["verified"] is True
        assert len(res["hypotheses"]) == 2
        assert res["hypotheses"][0]["passed"] is False
        assert "FALSIFIED" in res["hypotheses"][0]["stdout"]
        assert res["hypotheses"][1]["passed"] is True
        assert res["citations"][0]["status"] == "VERIFIED"
        assert res["citations"][1]["status"] == "UNVERIFIED"
        assert (Path(res["artifact_dir"]) / "report.json").is_file()
    finally:
        solver.python_worker.stop()
