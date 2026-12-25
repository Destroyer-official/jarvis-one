"""Tests for Wave 1/2/3 Autonomous JARVIS capabilities: Heartbeat, GoalQueue, AREX, Self-Evolution."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from jarvis_one.gateway.app import app
from jarvis_one.platform.goal_queue import DurableGoalQueue, GoalQueueWorker
from jarvis_one.platform.heartbeat import HeartbeatDaemon
from jarvis_one.platform.research_swarm import FetchResult, arex_verify_and_distill
from jarvis_one.platform.self_evolution import (
    WikiSkillLedger,
    metacognitive_scorecard,
    mine_critic_evals,
    synthesize_postcondition_check,
)


def test_heartbeat_daemon_alerts_and_wal(tmp_path: Path) -> None:
    db = tmp_path / "hb.sqlite"
    hb = HeartbeatDaemon(db_path=db, ram_alert_pct=0.0, disk_alert_pct=0.0, repo_root=tmp_path)
    out = asyncio.run(hb.tick_once())
    assert out["snapshot"]["ram_percent"] > 0
    assert len(out["alerts_triggered"]) >= 1
    alerts = hb.list_alerts(limit=20)
    assert len(alerts) >= 1 and any(a["kind"] == "ram_high" for a in alerts)


def test_durable_goal_queue_lifecycle_and_worker(tmp_path: Path) -> None:
    db = tmp_path / "gq.sqlite"
    q = DurableGoalQueue(db_path=db, max_attempts=2)
    item = q.enqueue("Summarize daily logs", session_id="hud:owner", priority=9)
    gid = item["goal_id"]
    assert item["status"] == "queued"

    class _FakeRun:
        def to_dict(self):
            return {"run_id": "r123", "status": "completed", "final_answer": "All logs OK."}

    class _FakeOrch:
        async def run(self, goal, **kwargs):
            return _FakeRun()

    worker = GoalQueueWorker(q, orchestrator=_FakeOrch())
    done = asyncio.run(worker.process_one())
    assert done is not None
    assert done["status"] == "completed"
    assert done["run_id"] == "r123"
    assert done["result"]["final_answer"] == "All logs OK."


def test_durable_goal_queue_retry_and_escalation(tmp_path: Path) -> None:
    q = DurableGoalQueue(db_path=tmp_path / "gq2.sqlite", max_attempts=2)
    item = q.enqueue("Flaky job")
    gid = item["goal_id"]
    c1 = q.claim_next()
    assert c1 and c1["attempts"] == 1
    assert q.fail(gid, "err1", retry=True) == "queued"
    c2 = q.claim_next()
    assert c2 and c2["attempts"] == 2
    assert q.fail(gid, "err2", retry=True) == "escalated"


def test_arex_verify_and_distill_cross_source() -> None:
    f1 = FetchResult(
        url="https://example.org/a",
        title="HNSW Guide",
        text="HNSW uses multi-layer navigable small-world graphs for fast approximate nearest neighbor vector search.",
        status=200,
        fetched_at="2026-12-25T00:00:00Z",
        sha256="abc",
        quarantined=False,
    )
    f2 = FetchResult(
        url="https://example.org/b",
        title="Vector Index Benchmark",
        text="In vector search benchmarks, HNSW multi-layer graphs achieve high recall with low query latency.",
        status=200,
        fetched_at="2026-12-25T00:00:00Z",
        sha256="def",
        quarantined=False,
    )
    res = arex_verify_and_distill("HNSW vector search recall", [f1, f2])
    assert res["verified"] is True
    assert res["source_count"] == 2
    assert res["confidence"] > 0.5
    assert len(res["claims"]) >= 1


def test_self_evolution_wikiskill_critic_miner_and_autoharness(tmp_path: Path) -> None:
    ws = WikiSkillLedger(db_path=tmp_path / "ws.sqlite")
    ws.record_lesson("browser_screenshot viewport", "viewport reset to 1280x800", "pass width/height on screenshot")
    hits = ws.lookup_lessons("viewport reset screenshot")
    assert len(hits) == 1 and "1280x800" in hits[0]["root_cause"]

    cdb = tmp_path / "critic.sqlite"
    with sqlite3.connect(str(cdb)) as conn:
        conn.execute(
            "CREATE TABLE critic_events (id INTEGER PRIMARY KEY, run_id TEXT, tool TEXT, error_type TEXT, error_text TEXT, diagnosis TEXT, recovered INTEGER, created_at TEXT)"
        )
        for i in range(5):
            conn.execute(
                "INSERT INTO critic_events VALUES (?, ?, 'system.shell', 'RuntimeError', 'boom', 'fix', 0, '2026-12-25')",
                (i + 1, f"run_{i}"),
            )
    mined = mine_critic_evals(critic_db=cdb, limit=10, holdout_ratio=0.2)
    assert mined["total_mined"] == 5
    assert len(mined["train"]) == 4 and len(mined["holdout"]) == 1

    target_file = tmp_path / "out.txt"
    target_file.write_text("ok", encoding="utf-8")
    harness = synthesize_postcondition_check("write out.txt", [target_file])
    assert harness["ok"] is True
    ns: dict = {}
    exec(harness["check_code"], ns)
    assert ns["verify_postconditions"]()["ok"] is True

    sc = metacognitive_scorecard(wikiskill=ws, critic_db=cdb)
    assert sc["wikiskill_lessons"] == 1
    assert sc["critic_events_total"] == 5


def test_gateway_wave123_routes_contract() -> None:
    with TestClient(app) as client:
        st = client.get("/api/heartbeat/status")
        assert st.status_code == 200 and "interval_seconds" in st.json()

        tick = client.post("/api/heartbeat/tick")
        assert tick.status_code == 200 and "snapshot" in tick.json()

        enq = client.post("/api/goals/enqueue", json={"goal": "Verify contract goal", "priority": 7})
        assert enq.status_code == 200
        gid = enq.json()["goal_id"]

        lst = client.get("/api/goals")
        assert lst.status_code == 200 and any(g["goal_id"] == gid for g in lst.json()["goals"])

        can = client.post(f"/api/goals/{gid}/cancel")
        assert can.status_code == 200 and can.json()["status"] == "cancelled"

        sc = client.get("/api/evolution/scorecard")
        assert sc.status_code == 200 and "wikiskill_lessons" in sc.json()
