"""Unit tests for JARVIS v3.2 BrowserOS Engine."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jarvis_one.platform import browser_daemon, browser_visual_fallback, playwright_mcp, web_macro_compiler


def test_daemon_lockfile_never_kills_reused_pid(tmp_path: Path, monkeypatch) -> None:
    lock_path = tmp_path / "browser_daemon.lock"
    # Record a fake create_time that differs from current process's create_time
    import os

    my_pid = os.getpid()
    # Use a different PID (or mock psutil.Process) so we verify create_time mismatch skips termination
    terminated: list[int] = []

    class FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def create_time(self) -> float:
            return 999999.0  # Does NOT match recorded 1000.0

        def children(self, recursive: bool = True):
            return []

        def terminate(self) -> None:
            terminated.append(self.pid)

    import psutil

    monkeypatch.setattr(psutil, "Process", FakeProc)
    browser_daemon.write_daemon_lock(
        123456 if my_pid != 123456 else 123457,
        create_time=1000.0,
        profile="research",
        driver="playwright",
        lock_path=lock_path,
    )
    res = browser_daemon.cleanup_stale_daemon_lock(lock_path=lock_path)
    assert res["ok"] is True
    assert res["action"] == "skipped_reused_pid"
    assert terminated == []
    assert not lock_path.exists()


def test_profile_split_research_vs_personal(monkeypatch) -> None:
    monkeypatch.delenv("JARVIS_PLAYWRIGHT_CDP_ENDPOINT", raising=False)
    monkeypatch.delenv("JARVIS_PLAYWRIGHT_USER_DATA_DIR", raising=False)

    res_cfg = browser_daemon.resolve_profile_config("research")
    assert res_cfg["profile"] == "research"
    assert res_cfg["mode"] == "isolated"
    assert res_cfg["ephemeral"] is True
    assert res_cfg["block_heavy_resources"] is True

    pers_cfg = browser_daemon.resolve_profile_config("personal")
    assert pers_cfg["profile"] == "personal"
    assert pers_cfg["mode"] == "persistent"
    assert pers_cfg["ephemeral"] is False
    assert "personal" in pers_cfg["user_data_dir"]

    cdp_cfg = browser_daemon.resolve_profile_config("personal", cdp_url="http://127.0.0.1:9222")
    assert cdp_cfg["mode"] == "cdp_attach"
    assert cdp_cfg["cdp_url"] == "http://127.0.0.1:9222"


def test_patchright_detection_and_transparent_fallback(monkeypatch) -> None:
    info = browser_daemon.detect_patchright()
    assert isinstance(info["available"], bool)

    fn, driver = browser_daemon.get_async_playwright(stealth=False)
    assert callable(fn)
    assert driver == "playwright"


def test_handoff_manager_emits_sse_and_resumes() -> None:
    published: list[tuple[str, dict[str, Any]]] = []

    class FakeBus:
        def publish(self, event_type: str, payload: dict[str, Any]) -> None:
            published.append((event_type, payload))

    mgr = browser_daemon.HandoffManager()
    sess = mgr.request_handoff(
        url="https://example.com/login",
        reason="Login required",
        kind="login_wall",
        events=FakeBus(),
    )
    assert sess.status == "awaiting_human_browser"
    assert published[0][0] == "browser_handoff_required"
    assert published[0][1]["session_id"] == sess.session_id

    async def _run():
        async def _resume_soon():
            await asyncio.sleep(0.02)
            out = mgr.resume_handoff(sess.session_id, note="done", events=FakeBus())
            assert out["ok"] is True

        t = asyncio.create_task(_resume_soon())
        waited = await mgr.wait_for_resume(sess.session_id, timeout=2.0)
        await t
        return waited

    waited = asyncio.run(_run())
    assert waited["ok"] is True
    assert waited["status"] == "resumed"
    assert published[-1][0] == "browser_handoff_resumed"


def test_macro_compiler_antimisevolution_and_a11y_self_healing(tmp_path: Path) -> None:
    # 1. Anti-misevolution blocks unsafe / injected traces
    blocked = web_macro_compiler.compile_web_macro(
        "unsafe_macro",
        [{"action": "click", "selector": "#go"}],
        safety_blocked=True,
        macros_dir=tmp_path,
    )
    assert blocked["ok"] is False
    assert blocked["blocked"] is True

    # 2. Valid trace compiles with SHA-256 and parameterized values
    trace = [
        {
            "action": "type",
            "url": "https://example.com/form",
            "css_selector": "#email-input",
            "value": "alice@example.com",
            "a11y_fingerprint": {
                "role": "textbox",
                "name": "Email Address",
                "aria_label": "Email Address",
                "placeholder": "Enter email",
                "tag": "input",
                "parent_role": "form",
            },
        },
        {
            "action": "click",
            "url": "https://example.com/form",
            "css_selector": "#submit-btn",
            "a11y_fingerprint": {
                "role": "button",
                "name": "Submit Order",
                "tag": "button",
                "parent_role": "form",
            },
        },
    ]
    compiled = web_macro_compiler.compile_web_macro(
        "test_form_macro",
        trace,
        params={"email": "alice@example.com"},
        macros_dir=tmp_path,
    )
    assert compiled["ok"] is True
    assert compiled["llm_calls"] == 0
    assert compiled["sha256"]
    macro_data = json.loads((tmp_path / "test_form_macro.json").read_text(encoding="utf-8"))
    assert macro_data["steps"][0]["value"] == "{email}"
    assert web_macro_compiler.verify_macro_sha256(macro_data) is True

    # 3. <1s Deterministic A11y self-healing when CSS selector mutates
    mutated_live_elements = [
        {
            "role": "textbox",
            "name": "Email Address",
            "aria_label": "Email Address",
            "placeholder": "Enter email",
            "tag": "input",
            "parent_role": "form",
            "selector": "#redesigned_email_v2",
        },
        {
            "role": "button",
            "name": "Cancel",
            "tag": "button",
            "parent_role": "form",
            "selector": "#cancel_v2",
        },
    ]
    heal = web_macro_compiler.heal_selector_from_elements(
        macro_data["steps"][0]["a11y_fingerprint"],
        mutated_live_elements,
    )
    assert heal["healed"] is True
    assert heal["llm_calls"] == 0
    assert heal["confidence"] >= 0.82
    assert heal["elapsed_ms"] < 1000.0
    assert heal["selector"] == "#redesigned_email_v2"

    # 4. Escalate when confidence < 0.82
    unrelated_elements = [
        {"role": "link", "name": "Privacy Policy", "tag": "a", "parent_role": "footer", "selector": "#priv"}
    ]
    no_heal = web_macro_compiler.heal_selector_from_elements(
        macro_data["steps"][0]["a11y_fingerprint"],
        unrelated_elements,
    )
    assert no_heal["healed"] is False
    assert no_heal["confidence"] < 0.82


def test_visual_fallback_config_and_escalation_rules() -> None:
    cfg = browser_visual_fallback.load_visual_fallback_config()
    assert cfg["tier2_detector"] in {"omniparser_onnx", "vision_rfdetr", "disabled"}
    assert cfg["tier3_vlm_model"] == "vision_vlm"

    # Normal DOM (>= 3 nodes, 0 failures) -> NEVER escalate
    no_esc = browser_visual_fallback.should_escalate_visual(10, 0, config=cfg)
    assert no_esc["escalate"] is False

    # Sparse DOM (< 3 nodes) -> escalate
    sparse = browser_visual_fallback.should_escalate_visual(1, 0, config=cfg)
    assert sparse["escalate"] is True

    # Repeated DOM failures (>= 2) -> escalate
    fails = browser_visual_fallback.should_escalate_visual(10, 2, config=cfg)
    assert fails["escalate"] is True

    # Coordinate normalization (0-1000 -> 1280x720)
    x, y = browser_visual_fallback.normalize_vlm_coords(500, 500, width=1280, height=720, coord_space="normalized_1000")
    assert (x, y) == (640.0, 360.0)

    # Python 3.15 safe provider selection never crashes
    providers = browser_visual_fallback.select_onnx_providers()
    assert isinstance(providers, list)
