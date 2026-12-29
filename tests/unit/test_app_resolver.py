"""Unit tests for 4-source Windows 11 AppResolver and SafeEvolve AutoHarness verifier."""

from __future__ import annotations

import os
import time
from pathlib import Path

from jarvis_one.platform.app_resolver import AppResolver, normalize_app_query
from jarvis_one.platform.evolution_loop import EvolutionLoop, verify_skill_postcondition


def test_app_resolver_normalization_and_cached_lookup(tmp_path: Path) -> None:
    norm, words = normalize_app_query("please open notepad app")
    assert norm == "notepad" and words == ["notepad"]

    resolver = AppResolver(cache_path=tmp_path / "app_index.json")
    if os.name == "nt":
        resolver.refresh()
        t0 = time.perf_counter()
        hit = resolver.resolve("notepad")
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert hit is not None and "notepad" in hit.name.lower()
        assert dt_ms < 50.0


def test_autoharness_postcondition_verifier(tmp_path: Path) -> None:
    evo = EvolutionLoop(
        checkpoints_db=tmp_path / "ckpt.sqlite",
        lessons_db=tmp_path / "lessons.sqlite",
        memory_md_path=tmp_path / "MEMORY.md",
        wiki_path=tmp_path / "wiki.md",
        skills_dir=tmp_path / "skills",
    )
    res = evo._crystallize_skill(
        name="sample_check_skill",
        code="print('ok')\n",
        run_ids=["r1", "r2"],
    )
    assert res["ok"] is True
    skill_dir = tmp_path / "skills" / "sample_check_skill"
    assert (skill_dir / "verify.py").is_file()

    assert verify_skill_postcondition(skill_dir, {"ok": True, "stdout": "ok"})[0] is True
    ok_bad, reason = verify_skill_postcondition(skill_dir, {"ok": False, "error": "silent partial failure"})
    assert ok_bad is False and "silent partial failure" in reason
