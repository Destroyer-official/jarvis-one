"""Unit tests for Track 2B: parallel pre-flight soft cap & deterministic single-tool fast return."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from jarvis_one.platform.orchestrator import WorklistOrchestrator, WorklistRun, WorklistStep
from jarvis_one.platform.orchestrator_parts.chat_and_context import (
    DEFAULT_PREFLIGHT_BUDGET_S,
)
from jarvis_one.platform.orchestrator_parts.synthesis_and_verify import (
    single_tool_fast_return,
)


class _FailIfCalledRouter:
    """Router stub that fails loudly if any LLM call is attempted."""

    default = "gguf-local"

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        raise AssertionError("LLM generate() should not have been called for deterministic fast return")

    async def chat(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        raise AssertionError("LLM chat() should not have been called for deterministic fast return")


class _RecordingRouter:
    """Router stub used to prove non-fast-return paths still invoke LLM synthesis."""

    default = "gguf-local"

    def __init__(self, reply: str = "LLM synthesis reply.") -> None:
        self.calls = 0
        self.reply = reply

    async def generate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        return {"content": self.reply, "backend": "gguf-local", "model": "test-model"}


def _make_orch(models: Any = None) -> WorklistOrchestrator:
    orch = WorklistOrchestrator.__new__(WorklistOrchestrator)
    orch.models = models
    orch.settings = {}
    orch.memory = None
    orch._runs = {}
    orch._last_preflight_timings = {}
    orch._recall_context = lambda session_id, goal: "Recalled user note: prefers pytest"
    orch._explicit_paths = lambda goal: []
    orch.code_graph = None
    orch.ambient = None
    return orch


def test_parallel_preflight_soft_cap_returns_partial_results_without_stalling(monkeypatch) -> None:
    monkeypatch.delenv("JARVIS_PREFLIGHT_BUDGET_S", raising=False)
    assert DEFAULT_PREFLIGHT_BUDGET_S == 0.30

    orch = _make_orch()

    class _SlowCodeGraph:
        def search_graph(self, query: str, limit: int = 8):
            time.sleep(2.0)
            return [{"qualname": "should_timeout"}]

    class _FastAmbient:
        def format_brief(self) -> str:
            return "Active window: Code - orchestrator.py"

    orch.code_graph = _SlowCodeGraph()
    orch.ambient = _FastAmbient()

    async def _run():
        t0 = time.perf_counter()
        result = await orch._gather_parallel_context("s1", "fix this bug on my screen")
        elapsed_s = time.perf_counter() - t0
        return result, elapsed_s

    res, elapsed_s = asyncio.run(_run())

    assert elapsed_s < 0.70, f"expected ~0.30s soft cap, took {elapsed_s:.3f}s"
    assert res["preflight_ms"] < 700.0
    assert res["preflight_sources"]["code_graph"] == "timeout"
    assert res["preflight_sources"]["brain_recall"] == "ok"
    assert res["preflight_sources"]["ambient_context"] == "ok"
    assert res["brain_recall"] == "Recalled user note: prefers pytest"
    assert "orchestrator.py" in res["ambient_context"]
    assert res["code_graph"] == ""
    assert orch._last_preflight_timings["preflight_ms"] == res["preflight_ms"]
    assert orch._last_preflight_timings["sources"]["code_graph"] == "timeout"


def test_parallel_preflight_env_budget_and_error_isolation(monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_PREFLIGHT_BUDGET_S", "0.12")
    orch = _make_orch()

    class _CrashingCodeGraph:
        def search_graph(self, query: str, limit: int = 8):
            raise RuntimeError("sqlite locked")

    def _slow_recall(session_id: str, goal: str) -> str:
        time.sleep(0.5)
        return "too late"

    orch._recall_context = _slow_recall
    orch.code_graph = _CrashingCodeGraph()

    async def _run():
        t0 = time.perf_counter()
        result = await orch._gather_parallel_context("s2", "status summary")
        elapsed_s = time.perf_counter() - t0
        return result, elapsed_s

    res, elapsed_s = asyncio.run(_run())

    assert elapsed_s < 0.40, f"expected ~0.12s env budget cap, took {elapsed_s:.3f}s"
    assert res["preflight_timings"]["budget_ms"] == 120.0
    assert res["preflight_sources"]["brain_recall"] == "timeout"
    assert res["preflight_sources"]["code_graph"] == "error"
    assert res["brain_recall"] == ""
    assert res["code_graph"] == ""


def test_single_tool_fast_return_covers_all_required_tools_with_zero_llm_calls() -> None:
    router = _FailIfCalledRouter()
    orch = _make_orch(models=router)

    cases: list[tuple[WorklistStep, list[str]]] = [
        (
            WorklistStep(
                id=1,
                title="System info",
                tool="system.info",
                status="done",
                result={
                    "ok": True,
                    "os": "Windows",
                    "os_release": "11",
                    "cpu": {"percent": 18.5, "logical": 16},
                    "memory": {
                        "used": 8 * 1024**3,
                        "total": 16 * 1024**3,
                        "available": 8 * 1024**3,
                        "percent": 50.0,
                    },
                    "disks": [
                        {
                            "mountpoint": "C:\\",
                            "free": 120 * 1024**3,
                            "total": 512 * 1024**3,
                            "percent": 76.6,
                        }
                    ],
                },
            ),
            ["Windows 11", "18.5%", "50.0%", "C:\\"],
        ),
        (
            WorklistStep(
                id=1,
                title="Disks",
                tool="system.disks",
                status="done",
                result={
                    "ok": True,
                    "disks": [
                        {
                            "mountpoint": "D:\\",
                            "free": 300 * 1024**3,
                            "total": 1000 * 1024**3,
                            "percent": 70.0,
                        }
                    ],
                },
            ),
            ["Disk usage:", "D:\\", "300.00 GB free", "70.0% used"],
        ),
        (
            WorklistStep(
                id=1,
                title="Apps installed",
                tool="system.apps_installed",
                arguments={"query": "Brave"},
                status="done",
                result={
                    "available": True,
                    "query": "Brave",
                    "count": 1,
                    "source": "windows-registry-uninstall",
                    "apps": [{"name": "Brave", "version": "1.75.0"}],
                },
            ),
            ["Brave", "v1.75.0", "query='Brave'"],
        ),
        (
            WorklistStep(
                id=1,
                title="Packages list",
                tool="package.list",
                status="done",
                result={
                    "ok": True,
                    "available": True,
                    "complete": False,
                    "sources_failed": ["appx"],
                    "total_count": 25,
                    "source": "winget",
                    "apps": [
                        {"name": "Git", "version": "2.47.0", "winget_id": "Git.Git"},
                    ],
                },
            ),
            ["Git", "Git.Git", "of 25", "incomplete", "failed sources: appx"],
        ),
        (
            WorklistStep(
                id=1,
                title="Package resolve",
                tool="system.package_resolve",
                arguments={"query": "7-Zip"},
                status="done",
                result={
                    "status": "ready",
                    "query": "7-Zip",
                    "exact_match": {"name": "7-Zip", "version": "24.09", "winget_id": "7zip.7zip"},
                    "removal_method": "winget",
                },
            ),
            ["ready", "7-Zip", "v24.09", "winget"],
        ),
        (
            WorklistStep(
                id=1,
                title="Package uninstall",
                tool="package.uninstall",
                arguments={"query": "OldTool"},
                status="done",
                result={
                    "ok": True,
                    "status": "removed",
                    "removed": True,
                    "package": {"name": "OldTool", "id": "Vendor.OldTool"},
                    "removal_method": "winget",
                },
            ),
            ["OldTool", "removed", "winget"],
        ),
        (
            WorklistStep(
                id=1,
                title="Search via es.exe",
                tool="es.exe",
                arguments={"query": "orchestrator.py"},
                status="done",
                result={
                    "ok": True,
                    "query": "orchestrator.py",
                    "file_engine": "everything_cli",
                    "files": [{"path": r"D:\code\src\orchestrator.py", "size": 4096}],
                },
            ),
            ["orchestrator.py", "everything_cli", "4096 B"],
        ),
        (
            WorklistStep(
                id=1,
                title="Search files",
                tool="search.files",
                arguments={"folder": "repo", "query": "test_speed"},
                status="done",
                result={"ok": True, "folder": "repo", "query": "test_speed", "files": []},
            ),
            ["No matching files found", "test_speed", "repo"],
        ),
        (
            WorklistStep(
                id=1,
                title="PC search",
                tool="pc_search",
                arguments={"query": "WorklistOrchestrator"},
                status="done",
                result={
                    "ok": True,
                    "query": "WorklistOrchestrator",
                    "file_engine": "everything_cli",
                    "files": [{"name": "orchestrator.py", "path": r"D:\code\orchestrator.py"}],
                    "symbols": [
                        {
                            "qualname": "WorklistOrchestrator",
                            "path": r"D:\code\orchestrator.py",
                            "start_line": 251,
                        }
                    ],
                },
            ),
            ["D:\\code\\orchestrator.py", "Symbol matches (1):", "WorklistOrchestrator", "L251"],
        ),
        (
            WorklistStep(
                id=1,
                title="Edit file",
                tool="system.file_edit",
                arguments={"path": r"D:\code\app.py"},
                status="done",
                result={
                    "available": True,
                    "ok": True,
                    "path": r"D:\code\app.py",
                    "replacements": 1,
                    "post_sha256": "abcdef1234567890deadbeef",
                },
            ),
            ["Edited `D:\\code\\app.py`", "1 replacement", "abcdef123456"],
        ),
        (
            WorklistStep(
                id=1,
                title="Heartbeat tick",
                tool="heartbeat.tick",
                status="done",
                result={
                    "ok": True,
                    "checked_at": "2026-12-28T04:00:00Z",
                    "ram_percent": 62.4,
                    "downloads_files": 14,
                    "git_dirty_files": 3,
                    "disks": [{"mountpoint": "C:\\", "percent": 78.2, "free_gb": 110.5}],
                    "alerts": [{"severity": "warning", "message": "Disk C:\\ is 78.2% full"}],
                },
            ),
            ["Heartbeat", "RAM: 62.4%", "Downloads: 14 files", "Git dirty: 3", "110.5 GB free", "Alerts (1):"],
        ),
    ]

    for step, expected_fragments in cases:
        run = WorklistRun(
            run_id=f"fast-{step.tool}",
            session_id="s-fast",
            goal=step.title,
            intent="action",
            steps=[step],
            status="completed",
        )
        ans = asyncio.run(orch._synthesize(run, backend=None))
        for frag in expected_fragments:
            assert frag in ans, f"{step.tool} output missing {frag!r}: {ans!r}"

    assert router.calls == 0


def test_non_fast_return_calls_synthesize_on_failure_or_multi_step() -> None:
    # 1. Failed / rolled-back system.file_edit must NOT fast-return as success
    #    (existing format_fast_answer reports the error honestly).
    router_edit = _RecordingRouter("Edit rolled back due to syntax error.")
    orch_edit = _make_orch(models=router_edit)
    run_edit = WorklistRun(
        run_id="r-edit-fail",
        session_id="s1",
        goal="edit file",
        intent="action",
        steps=[
            WorklistStep(
                id=1,
                title="Edit file",
                tool="system.file_edit",
                status="done",
                result={"available": True, "ok": False, "rolled_back": True, "reason": "SyntaxError"},
            )
        ],
        status="completed",
    )
    assert single_tool_fast_return(run_edit) is None
    edit_ans = asyncio.run(orch_edit._synthesize(run_edit, backend=None))
    assert "error" in edit_ans.lower() and "SyntaxError" in edit_ans

    # 2. Failed package lookup must NOT fast-return as empty success.
    router_pkg = _RecordingRouter("Package lookup failed.")
    orch_pkg = _make_orch(models=router_pkg)
    run_pkg = WorklistRun(
        run_id="r-pkg-fail",
        session_id="s1",
        goal="check brave",
        intent="action",
        steps=[
            WorklistStep(
                id=1,
                title="Apps",
                tool="system.apps_installed",
                status="failed",
                error="registry denied",
            )
        ],
        status="failed",
    )
    assert single_tool_fast_return(run_pkg) is None
    pkg_ans = asyncio.run(orch_pkg._synthesize(run_pkg, backend=None))
    assert "error" in pkg_ans.lower() and "registry denied" in pkg_ans

    # 3. pc_search with available=False must never fabricate empty matches.
    router_search = _RecordingRouter("Search backend unavailable.")
    orch_search = _make_orch(models=router_search)
    run_search = WorklistRun(
        run_id="r-search-fail",
        session_id="s1",
        goal="find foo",
        intent="action",
        steps=[
            WorklistStep(
                id=1,
                title="Search",
                tool="pc_search",
                status="done",
                result={"available": False, "reason": "es.exe missing"},
            )
        ],
        status="completed",
    )
    assert single_tool_fast_return(run_search) is None
    search_ans = asyncio.run(orch_search._synthesize(run_search, backend=None))
    assert "error" in search_ans.lower() and "es.exe missing" in search_ans

    # 4. Ambiguous system.file_edit without ok=True falls through to LLM synthesis.
    router_unverified = _RecordingRouter("Edit status could not be confirmed.")
    orch_unverified = _make_orch(models=router_unverified)
    run_unverified = WorklistRun(
        run_id="r-edit-unverified",
        session_id="s1",
        goal="edit file",
        intent="action",
        steps=[
            WorklistStep(
                id=1,
                title="Edit file",
                tool="system.file_edit",
                status="done",
                result={"path": r"D:\code\app.py"},
            )
        ],
        status="completed",
    )
    assert single_tool_fast_return(run_unverified) is None
    assert asyncio.run(orch_unverified._synthesize(run_unverified, backend=None)) == "Edit status could not be confirmed."
    assert router_unverified.calls == 1

    # 5. Multi-step run must bypass single_tool_fast_return and call LLM synthesis.
    router_multi = _RecordingRouter("Edited and ran tests.")
    orch_multi = _make_orch(models=router_multi)
    run_multi = WorklistRun(
        run_id="r-multi",
        session_id="s1",
        goal="edit app.py and explain the result",
        intent="action",
        steps=[
            WorklistStep(
                id=1,
                title="Edit file",
                tool="system.file_edit",
                status="done",
                result={"ok": True, "path": r"D:\code\app.py", "replacements": 1},
            ),
            WorklistStep(
                id=2,
                title="Check heartbeat",
                tool="heartbeat.tick",
                status="done",
                result={"ok": True, "ram_percent": 55.0},
            ),
        ],
        status="completed",
    )
    assert single_tool_fast_return(run_multi) is None
    assert asyncio.run(orch_multi._synthesize(run_multi, backend=None)) == "Edited and ran tests."
    assert router_multi.calls == 1

    # 6. Unrecognized empty heartbeat payload must not fabricate metrics; calls LLM synthesis.
    router_hb = _RecordingRouter("Heartbeat returned no metrics.")
    orch_hb = _make_orch(models=router_hb)
    run_hb = WorklistRun(
        run_id="r-hb-empty",
        session_id="s1",
        goal="check heartbeat",
        intent="action",
        steps=[
            WorklistStep(
                id=1,
                title="Heartbeat",
                tool="heartbeat.tick",
                status="done",
                result={"ok": True},
            )
        ],
        status="completed",
    )
    assert single_tool_fast_return(run_hb) is None
    assert asyncio.run(orch_hb._synthesize(run_hb, backend=None)) == "Heartbeat returned no metrics."
    assert router_hb.calls == 1
