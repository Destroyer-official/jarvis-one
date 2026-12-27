"""Unit tests for Pack A: async delegation, GoalQueue push-back, and WhatsApp completion notify."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from jarvis_one.platform.async_delegation import (
    build_whatsapp_completion_message,
    notify_whatsapp_completion,
    should_delegate_async,
)
from jarvis_one.platform.goal_queue import DurableGoalQueue, GoalQueueWorker


# ── should_delegate_async ──────────────────────────────────────────────────

def test_should_delegate_async_explicit_and_timeout() -> None:
    assert should_delegate_async("hi", explicit=True) is True
    assert should_delegate_async("do a full repo migration", explicit=False) is False
    assert should_delegate_async("check disk space", timeout_s=180) is True
    assert should_delegate_async("check disk space", timeout_s=300.0) is True
    assert should_delegate_async("check disk space", timeout_s=179.9) is False
    assert should_delegate_async("check disk space", timeout_s=None) is False


@pytest.mark.parametrize(
    "prompt",
    [
        "what time is it",
        "open notepad",
        "check disk space",
        "turn down volume",
        "read notes.txt",
        "list files in Downloads",
    ],
)
def test_should_delegate_async_quick_prompts_stay_sync(prompt: str) -> None:
    assert should_delegate_async(prompt) is False


@pytest.mark.parametrize(
    "prompt",
    [
        "Run deep research on local vector databases and compare benchmarks",
        "Refactor all modules across the entire repository to use strict typing",
        "Migrate the legacy database schema and backfill records in the background",
        "Run the full test suite and notify me when done",
        "1. Audit dependencies\n2. Upgrade outdated packages\n3. Run tests and report",
        "Analyze every file in src/ and generate a detailed report, and then verify tests, and finally summarize findings",
    ],
)
def test_should_delegate_async_long_workloads_delegate(prompt: str) -> None:
    assert should_delegate_async(prompt) is True


# ── build_whatsapp_completion_message ──────────────────────────────────────

def test_build_whatsapp_completion_message_concise_and_capped() -> None:
    msg = build_whatsapp_completion_message(
        "abc123",
        "Deep research on SQLite WAL",
        "completed",
        "Found 4 key tuning pragmas and verified benchmarks.",
    )
    assert "[JARVIS COMPLETED]" in msg
    assert "abc123" in msg
    assert "Deep research on SQLite WAL" in msg
    assert "Found 4 key tuning pragmas" in msg

    huge_summary = "x" * 2000
    capped = build_whatsapp_completion_message(
        "gid999",
        "Very long title " * 20,
        "escalated",
        huge_summary,
        max_chars=300,
    )
    assert len(capped) <= 300
    assert capped.endswith("...")
    assert "gid999" in capped


# ── notify_whatsapp_completion ─────────────────────────────────────────────

def test_notify_whatsapp_completion_honest_failures() -> None:
    goal = {"goal_id": "g1", "goal": "Build docs", "status": "completed", "result": {"final_answer": "Done"}}

    # Unconfigured recipient
    res_no_to = notify_whatsapp_completion(goal, recipient="")
    assert res_no_to["ok"] is False
    assert "recipient" in res_no_to["reason"].lower()

    # Invalid bridge URL
    res_bad_url = notify_whatsapp_completion(goal, bridge_url="ftp://invalid", recipient="919000000001")
    assert res_bad_url["ok"] is False
    assert "bridge_url" in res_bad_url["reason"].lower()

    # Unreachable bridge (simulated connect error)
    def _fail_connect(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=req)

    res_conn = notify_whatsapp_completion(
        goal,
        recipient="919000000001",
        transport=httpx.MockTransport(_fail_connect),
    )
    assert res_conn["ok"] is False
    assert "unreachable" in res_conn["reason"].lower()

    # HTTP 500 from bridge
    def _http_err(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "bridge disconnected"})

    res_500 = notify_whatsapp_completion(
        goal,
        recipient="919000000001",
        transport=httpx.MockTransport(_http_err),
    )
    assert res_500["ok"] is False
    assert "500" in res_500["reason"]

    # HTTP 200 with ok=false
    def _ok_false(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": False, "error": "not linked"})

    res_false = notify_whatsapp_completion(
        goal,
        recipient="919000000001",
        transport=httpx.MockTransport(_ok_false),
    )
    assert res_false["ok"] is False
    assert "not linked" in res_false["reason"]


def test_notify_whatsapp_completion_mock_http_success() -> None:
    captured: list[dict[str, Any]] = []

    def _ok(req: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(req.url),
                "method": req.method,
                "auth": req.headers.get("Authorization"),
                "body": json.loads(req.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"ok": True, "id": "wa-msg-42"})

    goal = {
        "goal_id": "goal42",
        "goal": "Refactor plugin registry",
        "status": "completed",
        "result": {"final_answer": "All 12 tests passed."},
    }
    res = notify_whatsapp_completion(
        goal,
        bridge_url="http://127.0.0.1:18082/",
        recipient="+91 90000 00001",
        bridge_token="secret-tok",
        transport=httpx.MockTransport(_ok),
    )
    assert res["ok"] is True
    assert res["message_id"] == "wa-msg-42"
    assert res["to"] == "919000000001@s.whatsapp.net"
    assert len(captured) == 1
    assert captured[0]["url"] == "http://127.0.0.1:18082/send"
    assert captured[0]["auth"] == "Bearer secret-tok"
    assert captured[0]["body"]["to"] == "919000000001@s.whatsapp.net"
    assert "goal42" in captured[0]["body"]["text"]
    assert "All 12 tests passed." in captured[0]["body"]["text"]


# ── DurableGoalQueue schema upgrade & GoalQueueWorker callbacks ────────────

def test_goal_queue_migrates_legacy_db_schema(tmp_path: Path) -> None:
    db = tmp_path / "legacy.sqlite"
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            """
            CREATE TABLE goal_queue (
                goal_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT 'hud:owner',
                priority INTEGER NOT NULL DEFAULT 5,
                status TEXT NOT NULL DEFAULT 'queued',
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                progress_note TEXT NOT NULL DEFAULT '',
                result_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                run_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO goal_queue (goal_id, goal, created_at, updated_at) VALUES ('old1', 'Legacy goal', '2026-01-01', '2026-01-01')"
        )

    q = DurableGoalQueue(db_path=db)
    old = q.get("old1")
    assert old is not None
    assert old["notify_channel"] == ""
    assert old["notify_target"] == ""

    new_item = q.enqueue("New goal", notify_channel="whatsapp", notify_target="919000000001@s.whatsapp.net")
    assert new_item["notify_channel"] == "whatsapp"
    assert new_item["notify_target"] == "919000000001@s.whatsapp.net"


def test_goal_queue_worker_completion_callback_and_whatsapp_pushback(tmp_path: Path) -> None:
    q = DurableGoalQueue(db_path=tmp_path / "gq.sqlite", max_attempts=1)
    q.enqueue(
        "Run full audit",
        notify_channel="whatsapp",
        notify_target="919000000001@s.whatsapp.net",
    )

    class _FakeRun:
        def to_dict(self) -> dict[str, Any]:
            return {"run_id": "run-ok", "status": "completed", "final_answer": "Audit clean."}

    class _FakeOrch:
        async def run(self, goal: str, **kwargs: Any) -> _FakeRun:
            return _FakeRun()

    notified: list[dict[str, Any]] = []
    wa_calls: list[tuple[dict[str, Any], str, str]] = []

    def _wa(goal_dict: dict[str, Any], *, bridge_url: str, recipient: str) -> dict[str, Any]:
        wa_calls.append((goal_dict, bridge_url, recipient))
        return {"ok": True}

    worker = GoalQueueWorker(
        q,
        orchestrator=_FakeOrch(),
        notify_fn=lambda g: notified.append(g),
        whatsapp_bridge_url="http://127.0.0.1:18082",
        whatsapp_notifier=_wa,
    )
    done = asyncio.run(worker.process_one())
    assert done is not None and done["status"] == "completed"
    assert len(notified) == 1 and notified[0]["goal_id"] == done["goal_id"]
    assert len(wa_calls) == 1
    assert wa_calls[0][1] == "http://127.0.0.1:18082"
    assert wa_calls[0][2] == "919000000001@s.whatsapp.net"


def test_goal_queue_worker_resilient_to_callback_and_whatsapp_errors(tmp_path: Path) -> None:
    q = DurableGoalQueue(db_path=tmp_path / "gq_err.sqlite", max_attempts=1)
    q.enqueue(
        "Failing goal",
        notify_channel="whatsapp",
        notify_target="919000000001@s.whatsapp.net",
    )

    class _BoomOrch:
        async def run(self, goal: str, **kwargs: Any) -> Any:
            raise RuntimeError("boom")

    async def _bad_notify(_goal: dict[str, Any]) -> None:
        raise ValueError("hud disconnected")

    def _bad_wa(_goal: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        raise ConnectionError("bridge down")

    worker = GoalQueueWorker(
        q,
        orchestrator=_BoomOrch(),
        notify_fn=_bad_notify,
        whatsapp_notifier=_bad_wa,
    )
    done = asyncio.run(worker.process_one())
    assert done is not None
    assert done["status"] == "escalated"
    assert "RuntimeError: boom" in done["error"]


def test_goal_queue_worker_does_not_push_whatsapp_on_intermediate_retry(tmp_path: Path) -> None:
    q = DurableGoalQueue(db_path=tmp_path / "gq_retry.sqlite", max_attempts=2)
    q.enqueue(
        "Retry goal",
        notify_channel="whatsapp",
        notify_target="919000000001@s.whatsapp.net",
    )

    class _FailOrch:
        async def run(self, goal: str, **kwargs: Any) -> Any:
            raise RuntimeError("transient")

    wa_calls: list[dict[str, Any]] = []
    worker = GoalQueueWorker(
        q,
        orchestrator=_FailOrch(),
        whatsapp_notifier=lambda g, **_kw: wa_calls.append(g),
    )

    first = asyncio.run(worker.process_one())
    assert first is not None and first["status"] == "queued"
    assert wa_calls == []

    second = asyncio.run(worker.process_one())
    assert second is not None and second["status"] == "escalated"
    assert len(wa_calls) == 1
