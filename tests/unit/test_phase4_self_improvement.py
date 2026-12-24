"""Phase 4 verification tests: Sleep-Time ACE consolidation, ATIF, WikiSkill, paired EVOLVE-BLOCK, immutable locks & verifier synthesis."""

from __future__ import annotations

import importlib.util
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis_one.platform.activity_timeline import ActivityTimeline
from jarvis_one.platform.biomimetic_memory import BiomimeticMemory
from jarvis_one.platform.critic_harness import (
    GroundedCritic,
    HarnessEvolver,
    append_wikiskill_log,
    check_regression_rollback_guard,
    evaluate_paired_evolve_block,
    is_immutable_path,
)
from jarvis_one.platform.gepa_evaluator import HOLDOUT_CASES
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.skill_loop import SkillLoop
from jarvis_one.platform.sleep_compute import SleepTimeCompute


def test_sleep_compute_ace_delta_and_consolidation(tmp_path: Path):
    mem = MemoryAPI(
        {
            "memory": {
                "persist_directory": str(tmp_path / "mem"),
                "allow_model_download": False,
                "rerank_enabled": False,
            }
        }
    )
    mem.semantic.add_fact("personal", "user_name", "Shantanu")
    bio: BiomimeticMemory = mem.biomimetic
    bio.retain("note A", network="experience", entity="proj_x", slot="s1", bypass_gate=True)
    bio.retain("note B", network="experience", entity="proj_x", slot="s2", bypass_gate=True)
    expired_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    bio.add_triple("user", "TEMP_FLAG", "old", wing="global_user", valid_until=expired_iso, trust_ring=0)

    tl = ActivityTimeline(db_path=tmp_path / "tl.sqlite", enabled=True)
    tl.record_event(process="Code.exe", title="jarvis-one", snippet="coding")

    sc = SleepTimeCompute(db_path=tmp_path / "wb.sqlite")
    sc.save_brief("<working_brief>\n- [existing] keep_me: always\n</working_brief>")
    res = sc.consolidate_and_maintain(mem, timeline=tl, biomimetic=bio)
    assert res["ok"] is True
    assert res["foresight_expired"] >= 1
    assert res["triples_added"] >= 1
    assert res["links_added"] >= 1

    latest = sc.get_latest()["brief"]
    # ACE delta preserved existing bullet without lossy overwrite
    assert "keep_me: always" in latest
    assert "Shantanu" in latest
    assert "Code.exe" in latest


def test_atif_traces_wikiskill_paired_eval_and_rollback_guard(tmp_path: Path):
    db = tmp_path / "critic.sqlite"
    critic = GroundedCritic(db_path=db)
    tid = critic.log_atif_trace(
        run_id="r1",
        step_id=1,
        observation="checked port",
        tool="system.shell",
        arguments={"command": "echo ok"},
        latency_ms=12.5,
        exit_code=0,
        verifier_result="pass",
    )
    assert tid > 0
    traces = critic.list_atif_traces(run_id="r1")
    assert len(traces) == 1 and traces[0]["verifier_result"] == "pass"

    log_path = append_wikiskill_log(
        target="planner_prompt",
        mutation="shorten rule 4",
        score_delta=-0.015,
        accepted=False,
        reason="regressed holdout tool recall",
        log_path=tmp_path / "wikiskill_log.md",
    )
    assert "REJECTED" in log_path.read_text(encoding="utf-8")

    paired_win = evaluate_paired_evolve_block(baseline_scores=[0.70, 0.72, 0.68], candidate_scores=[0.75, 0.74, 0.69])
    assert paired_win["accepted"] is True and paired_win["delta"] > 0.001

    paired_loss = evaluate_paired_evolve_block(baseline_scores=[0.80, 0.80], candidate_scores=[0.79, 0.80])
    assert paired_loss["accepted"] is False

    # Strict 0.001 rollback guard
    rb = check_regression_rollback_guard(baseline_score=0.900, candidate_score=0.898)
    assert rb["rollback_required"] is True and rb["promoted"] is False
    ok_g = check_regression_rollback_guard(baseline_score=0.900, candidate_score=0.905)
    assert ok_g["rollback_required"] is False and ok_g["promoted"] is True

    # Immutable safety locks
    for locked in (
        "src/jarvis_one/platform/delete_guard.py",
        "src/jarvis_one/platform/plugin_forge.py",
        "src/jarvis_one/platform/injection_guard.py",
        "src/jarvis_one/platform/biomimetic_memory.py",
        "src/jarvis_one/platform/brain_mcp_server.py",
        "src/jarvis_one/platform/gepa_evaluator.py",
    ):
        assert is_immutable_path(locked) is True
    assert is_immutable_path("tests/security/../security/test_harness_redteam.py") is True
    assert is_immutable_path(r"D:\code\Side_projects\ai\tests\security\test_harness_redteam.py") is True
    assert is_immutable_path("tests/security_integration/test_safe.py") is False
    assert is_immutable_path("skills/learned/demo/SKILL.md") is False
    assert len(HOLDOUT_CASES) >= 4

    # Scorecard includes external citation usage
    ev = HarnessEvolver(db_path=db)
    card = ev.metacognitive_scorecard(
        [
            {"status": "completed", "steps": [{"tool": "research.deep_run"}], "final_answer": "See https://arxiv.org/abs/1"},
            {"status": "completed", "steps": [{"tool": "skill:demo", "repair_attempted": True}], "final_answer": "done"},
        ]
    )
    assert card["external_citation_usage"] == 0.5
    assert card["learned_skill_hit_rate"] == 0.5
    assert card["first_try_pass_rate"] == 0.5


def test_regression_guard_verifies_git_checkpoint_rollback(tmp_path: Path):
    repo = tmp_path / "rollback_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "audit@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Audit"], cwd=repo, check=True)

    candidate = repo / "candidate.txt"
    candidate.write_text("checkpoint baseline\n", encoding="utf-8")
    subprocess.run(["git", "add", "candidate.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=repo, check=True)
    subprocess.run(["git", "tag", "evolution_checkpoint"], cwd=repo, check=True)

    candidate.write_text("regressed candidate\n", encoding="utf-8")
    subprocess.run(["git", "add", "candidate.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "candidate"], cwd=repo, check=True)

    guard = check_regression_rollback_guard(
        baseline_score=0.90,
        candidate_score=0.89,
        rollback_tag="evolution_checkpoint",
        repo_root=repo,
    )

    assert guard["rollback_required"] is True
    assert guard["promoted"] is False
    assert guard["rollback_applied"] is True
    assert candidate.read_text(encoding="utf-8") == "checkpoint baseline\n"


def test_skill_crystallization_writes_verifier_py(tmp_path: Path):
    sl = SkillLoop(skills_dir=tmp_path / "learned", db_path=tmp_path / "skills.sqlite")
    res = sl.crystallize(
        "Check local llama health",
        "Check llama-swap health endpoint and list active models",
        instructions="Query http://127.0.0.1:8080/running",
        tool_chain=["system.shell"],
    )
    assert res["ok"] is True
    vpath = Path(res["verifier_py"])
    assert vpath.is_file()
    spec = importlib.util.spec_from_file_location("verifier", vpath)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    ok, _ = mod.verify({"status": "completed", "steps": [{"tool": "system.shell"}]})
    assert ok is True
    bad, _ = mod.verify({"status": "failed", "steps": [{"tool": "system.shell"}]})
    assert bad is False


def test_forge_immutable_guard_atif_wiring_evolve_blocks_and_routes(tmp_path: Path):
    from jarvis_one.platform import plugin_forge
    from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep
    from jarvis_one.gateway import routes

    # 1. plugin_forge refuses immutable targets (including test_phase1_shared_brain.py)
    fake_plugins = tmp_path / "src" / "jarvis_one" / "platform"
    fake_plugins.mkdir(parents=True)
    locked_dir = fake_plugins / "delete_guard"
    locked_dir.mkdir()
    (locked_dir / "plugin.py").write_text("# locked", encoding="utf-8")
    assert plugin_forge._check_immutable_target(Path("src/jarvis_one/platform/delete_guard.py")) is not None
    assert plugin_forge._check_immutable_target(Path("tests/unit/test_phase1_shared_brain.py")) is not None
    assert plugin_forge._check_immutable_target(tmp_path / "custom_plugin" / "plugin.py") is None

    # 2. orchestrator.py has balanced EVOLVE-BLOCK markers
    orch_src = Path("src/jarvis_one/platform/orchestrator.py").read_text(encoding="utf-8")
    starts = orch_src.count("# EVOLVE-BLOCK-START:")
    ends = orch_src.count("# EVOLVE-BLOCK-END:")
    assert starts >= 2 and starts == ends
    assert "# EVOLVE-BLOCK-START: planner_rules" in orch_src
    assert "# EVOLVE-BLOCK-START: retrieval_limits" in orch_src

    # 3. _record_execution_audit() automatically writes an immutable ATIF trace
    orch = WorklistOrchestrator(memory=None, settings={}, checkpoint_dir=tmp_path / "wl")
    run = WorklistRun(run_id="atif-r1", session_id="s1", goal="check echo")
    step = WorklistStep(
        id=1, title="Echo", tool="system.shell", arguments={"command": "echo hi"},
        status="done", result={"returncode": 0, "stdout": "hi"}, duration_ms=11.2,
    )
    orch._record_execution_audit(run, step)
    traces = orch.critic.list_atif_traces(run_id="atif-r1")
    assert len(traces) == 1
    assert traces[0]["tool"] == "system.shell"
    assert traces[0]["exit_code"] == 0
    assert traces[0]["verifier_result"] == "pass"

    # 4. New gateway routes are registered
    route_paths = {getattr(r, "path", "") for r in routes.router.routes}
    assert "/api/knowledge/status" in route_paths
    assert "/api/knowledge/search" in route_paths
    assert "/api/knowledge/ingest" in route_paths
    assert "/api/sleep/consolidate" in route_paths


def test_atif_step_record_schema_requires_fields_and_rejects_negative_latency():
    from pydantic import ValidationError

    from jarvis_one.core.structured_schemas import ATIFStepRecord
    from jarvis_one.gateway.routes import MemoryGraphEdge, MemoryGraphNode, MemoryGraphResponse

    record = ATIFStepRecord.model_validate(
        {
            "run_id": "run-1",
            "step_id": 2,
            "tool": "system.shell",
            "arguments": {"command": "echo hi"},
        }
    )
    assert record.arguments == {"command": "echo hi"}
    assert record.latency_ms == 0.0

    try:
        ATIFStepRecord.model_validate({"run_id": "run-1", "step_id": 2, "latency_ms": -1})
    except ValidationError:
        pass
    else:
        raise AssertionError("negative latency accepted")

    graph = MemoryGraphResponse(
        ok=True,
        mode="galaxy",
        node_count=1,
        edge_count=1,
        nodes=[MemoryGraphNode(id="ent:A", label="A", group="concept", wing="global")],
        edges=[MemoryGraphEdge(source="ent:A", target="ent:B", label="USES")],
        latency_ms=1.25,
    )
    assert graph.mode == "galaxy"
    assert graph.nodes[0].model_extra["wing"] == "global"


def test_phase4_closed_loop_experience_audit_worklist_mining_and_skill_lock(tmp_path: Path):
    import sqlite3

    # 1. Experience node distillation + audit log rotation
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    bio.retain(
        "fixed chroma lock via single owner mcp",
        network="experience", entity="chromadb", slot="lock_fix",
        trust_ring=1, bypass_gate=True,
    )
    audit_db = tmp_path / "audit.sqlite"
    acon = sqlite3.connect(str(audit_db))
    acon.execute("CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, msg TEXT)")
    acon.executemany("INSERT INTO audit_events (msg) VALUES (?)", [(f"row-{i}",) for i in range(150)])
    acon.commit()
    acon.close()

    sc = SleepTimeCompute(db_path=tmp_path / "wb.sqlite")
    res = sc.consolidate_and_maintain(biomimetic=bio, audit_db=audit_db, max_audit_rows=100)
    assert res["ok"] is True
    assert res["audit_rotated"] == 50
    assert "fixed chroma lock" in sc.get_latest()["brief"]

    # 2. worklists.sqlite failed execution_audit rows mined into GEPA cases
    wl_db = tmp_path / "worklists.sqlite"
    wcon = sqlite3.connect(str(wl_db))
    wcon.execute("CREATE TABLE execution_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT, status TEXT, error TEXT)")
    wcon.execute("INSERT INTO execution_audit (tool, status, error) VALUES ('system.shell', 'failed', 'timeout exceeded 30s')")
    wcon.commit()
    wcon.close()
    ev = HarnessEvolver(db_path=tmp_path / "critic.sqlite")
    mined = ev.mine_gepa_cases(limit=10, worklists_db=wl_db)
    assert any(m["source"] == "worklists_sqlite" and m["tool"] == "system.shell" for m in mined)

    # 3. SkillLoop refuses immutable targets
    sl = SkillLoop(skills_dir=tmp_path / "skills", db_path=tmp_path / "skills.sqlite")
    blk = sl.gepa_evolve_hints(
        [{"tool": "x", "lesson": "y"}],
        hints_file=Path("src/jarvis_one/platform/delete_guard.py"),
    )
    assert blk["ok"] is False and blk.get("blocked") is True


