"""Phase 2 verification tests: Digital Twin, Privacy Timeline, Core Context + ACTIVE OVERRIDES, Zero-Regex Routing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis_one.platform.activity_timeline import ActivityTimeline, is_sensitive_activity
from jarvis_one.platform.biomimetic_memory import BiomimeticMemory
from jarvis_one.platform.code_graph import CodeGraph, detect_pc_search_backends
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.model_router import ModelRouter
from jarvis_one.platform.orchestrator import WorklistOrchestrator
from jarvis_one.platform.system_manifest import SystemManifest


def test_model_router_defaults_to_gguf_local_without_thrash():
    router = ModelRouter({"model_backends": {"smart_routing": True}})
    assert router.default == "gguf-local"
    assert router._CATEGORY_BACKEND_PREFERENCE["chat"][0] == "gguf-local"
    assert router._CATEGORY_BACKEND_PREFERENCE["tool_calling"][0] == "gguf-local"
    assert router._CATEGORY_BACKEND_PREFERENCE["research"][0] == "gguf-brain"
    assert router._CATEGORY_BACKEND_PREFERENCE["coding"][0] == "gguf-coder"
    assert router._CATEGORY_BACKEND_PREFERENCE["simple"][0] == "gguf-fast"


def test_core_context_includes_triples_active_overrides_and_keeps_static_prefix(tmp_path: Path):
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
    bio.add_triple("Shantanu", "USES_IDE", "VS Code", wing="global_user", trust_ring=0)
    bio.add_triple("Shantanu", "USES_IDE", "Antigravity IDE", wing="global_user", trust_ring=0)
    soon = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    bio.add_triple("Shantanu", "DEBUG_PORT", "8080", wing="global_user", valid_until=soon, trust_ring=0)

    orch = WorklistOrchestrator(memory=mem, settings={})
    ctx = orch._core_context_block("hud:default")
    assert "User Name: Shantanu" in ctx
    assert "Antigravity IDE" in ctx
    assert "ACTIVE OVERRIDES" in ctx
    assert "VS Code" in ctx
    assert "8080" in ctx

    # Static Token-0 system prompt prefix MUST remain byte-identical across turns (-cram cache reuse)
    menu = [{"name": "system.open", "safety": "safe", "description": "Open app", "parameters": {}}]
    sys1, _ = orch._build_planner_prompt("first goal", menu, ctx, 5)
    sys2, _ = orch._build_planner_prompt("completely different second goal", menu, "different ctx", 5)
    assert sys1 == sys2
    assert "Direct-Answer Rule" in sys1
    assert "Confidence-Calibrated Reflection" in sys1


def test_system_manifest_digital_twin(tmp_path: Path):
    fake_repo = tmp_path / "demo_repo"
    (fake_repo / ".git").mkdir(parents=True)
    m = SystemManifest(db_path=tmp_path / "system_manifest.sqlite", git_roots=[tmp_path])
    res = m.refresh(include_apps=False, include_git=True)
    assert res["ok"] is True
    snap = m.snapshot()["sections"]
    assert "hardware" in snap
    assert "drives" in snap
    assert "ports" in snap
    assert any(r["name"] == "demo_repo" for r in snap["git_repos"]["data"])
    assert "Host:" in m.format_brief()


def test_system_manifest_hardware_includes_uptime(tmp_path: Path, monkeypatch):
    import jarvis_one.platform.system_manifest as manifest_module

    class FakePsutil:
        @staticmethod
        def cpu_count(logical=True):
            return 8 if logical else 4

        @staticmethod
        def cpu_percent(interval=None):
            return 12.5

        @staticmethod
        def virtual_memory():
            return type("VM", (), {"total": 16 * 1024**3, "available": 8 * 1024**3, "percent": 50.0})()

        @staticmethod
        def boot_time():
            return 0.0

    monkeypatch.setattr(manifest_module, "_psutil", lambda: FakePsutil)
    m = SystemManifest(
        db_path=tmp_path / "system_manifest.sqlite",
        git_roots=[tmp_path],
        git_max_repos=10,
        git_max_depth=2,
    )
    hardware = m._collect_hardware()
    assert hardware["uptime_seconds"] >= 0
    assert hardware["boot_time"]
    assert m.git_max_repos == 10
    assert m.git_max_depth == 2


def test_activity_timeline_privacy_denylist_fts_and_retention(tmp_path: Path):
    tl = ActivityTimeline(db_path=tmp_path / "activity.sqlite", enabled=True, retention_days=14)

    # Blocked sensitive entries
    for proc, title, url in (
        ("Bitwarden.exe", "Vault", ""),
        ("brave.exe", "New Tab - Incognito", ""),
        ("chrome.exe", "HDFC NetBanking", "https://netbanking.hdfcbank.com"),
        ("Code.exe", ".env - secrets", ""),
        ("LockApp.exe", "Windows Lock Screen", ""),
    ):
        sensitive, reason = is_sensitive_activity(title=title, process=proc, url=url)
        assert sensitive is True and reason
        r = tl.record_event(process=proc, title=title, url=url, snippet="should never save")
        assert r["recorded"] is False and r["blocked"] is True

    # Allowed normal coding window
    old_ts = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    r_old = tl.record_event(
        process="Code.exe",
        title="orchestrator.py - jarvis-one",
        snippet="old raw debugging text",
        ts=old_ts,
        dedupe=False,
    )
    assert r_old["recorded"] is True
    r_new = tl.record_event(
        process="WindowsTerminal.exe",
        title="pwsh - pytest",
        snippet="running phase 2 digital twin checks",
        dedupe=False,
    )
    assert r_new["recorded"] is True

    hits = tl.search("pytest")
    assert len(hits) == 1 and "WindowsTerminal.exe" in hits[0]["process"]

    # Retention prunes raw snippet older than 14 days
    pruned = tl.prune_old(days=14)
    assert pruned["pruned"] == 1
    assert tl.search("debugging") == []

    # Toggle off disables recording cleanly
    tl.set_enabled(False)
    assert tl.record_event(process="notepad.exe", title="notes.txt")["recorded"] is False


def test_code_graph_search_symbols_fallback(tmp_path: Path):
    py = tmp_path / "sample.py"
    py.write_text("def compute_twin_score(x):\n    return x * 2\n", encoding="utf-8")
    cg = CodeGraph(db_path=tmp_path / "cg.sqlite")
    cg.index_directory(tmp_path)
    hits = cg.search_symbols("compute_twin_score")
    assert hits and hits[0]["name"] == "compute_twin_score"
    assert detect_pc_search_backends()["code_graph_engine"] in {"codebase_memory_mcp", "sqlite_ast"}
