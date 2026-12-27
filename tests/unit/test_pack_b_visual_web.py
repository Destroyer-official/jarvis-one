"""Unit tests for Pack B — Universal Visual & Web Control.

Covers:
  * BrowserProfileManager (create/list/sanitize/path-traversal rejection,
    lock detection, MCP args matching configs/mcp_servers.yaml, send2trash-only
    deletion, honest unavailable helper when Playwright is absent).
  * OmniParser ordered detector discovery (icon_detect_v3 -> icon_detect_v2 ->
    icon_detect/model.pt), honest missing_optional status, and fallback when
    a higher-priority optional detector fails to load.
  * GroundCascade Fara1.5-4B slot detection/fallback, OmniParser box-proposal
    fusion with UFO^2 dedup, and model_manifest.json integrity check.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from jarvis_one.desktop.browser_profiles import (
    DEFAULT_MCP_MODULE_ARGS,
    PROFILE_METADATA_FILE,
    BrowserProfileManager,
    sanitize_profile_name,
)
from jarvis_one.desktop.uia_delta import UIAControl
from jarvis_one.desktop.vision_grounder import (
    GroundCascade,
    _parse_grounding_point_text,
    probe_fara_availability,
    propose_regions_with_omniparser,
    query_fara_point_local,
    resolve_grounding_point_fn,
)
from jarvis_one.platform.events import EventBus
from jarvis_one.platform.plugin import PluginContext
from jarvis_one.plugins.vision_omniparser.plugin import (
    OmniParserPlugin,
    discover_detectors,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_context(**settings) -> PluginContext:
    return PluginContext(settings=settings, events=EventBus(), memory=None)


# ── BrowserProfileManager ────────────────────────────────────────────────────


def test_sanitize_profile_name_normalizes_benign_names() -> None:
    assert sanitize_profile_name("My Work Profile!") == "my_work_profile"
    assert sanitize_profile_name("Personal-2026.a") == "personal-2026.a"
    assert sanitize_profile_name("  QA  ") == "qa"


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        ".",
        "..",
        "../escape",
        "..\\escape",
        "foo/bar",
        "foo\\bar",
        "foo..bar",
        "C:\\Users\\demo",
        "profile:stream",
        "bad\x00name",
        "CON",
        "prn",
        "aux.txt",
        "NUL",
        "COM1",
        "lpt9.json",
    ],
)
def test_browser_profile_rejects_traversal_and_reserved_names(tmp_path, bad_name: str) -> None:
    mgr = BrowserProfileManager(base_dir=tmp_path)
    with pytest.raises(ValueError):
        mgr.get_profile_dir(bad_name)
    with pytest.raises(ValueError):
        mgr.create_profile(bad_name)
    with pytest.raises(ValueError):
        mgr.delete_profile(bad_name)


def test_browser_profile_create_list_lock_and_args(tmp_path) -> None:
    mgr = BrowserProfileManager(base_dir=tmp_path)

    created = mgr.create_profile("Work Chrome", metadata={"purpose": "email"})
    assert created["ok"] is True
    assert created["created"] is True
    assert created["name"] == "work_chrome"
    profile_dir = Path(created["path"])
    assert profile_dir.is_dir()
    assert (profile_dir / PROFILE_METADATA_FILE).is_file()

    # Reuse existing directory
    reused = mgr.create_profile("Work Chrome", metadata={"tier": "primary"})
    assert reused["created"] is False
    assert reused["metadata"]["metadata"] == {"purpose": "email", "tier": "primary"}

    profiles = mgr.list_profiles()
    assert len(profiles) == 1
    assert profiles[0]["name"] == "work_chrome"
    assert profiles[0]["lock_status"]["locked"] is False

    # Launch args
    launch = mgr.build_playwright_launch_args(
        "Work Chrome",
        headless=True,
        viewport=(1440, 900),
        extra_args=("--lang=en-US", "--no-first-run"),
    )
    assert launch["user_data_dir"] == str(profile_dir)
    assert launch["headless"] is True
    assert launch["viewport"] == {"width": 1440, "height": 900}
    assert launch["args"].count("--no-first-run") == 1
    assert "--lang=en-US" in launch["args"]

    with pytest.raises(ValueError):
        mgr.build_playwright_launch_args("Work Chrome", viewport=(100, 100))

    # MCP args must match configs/mcp_servers.yaml playwright entry
    mcp_cfg = yaml.safe_load((REPO_ROOT / "configs" / "mcp_servers.yaml").read_text(encoding="utf-8"))
    pw_entry = next(s for s in mcp_cfg["servers"] if s["name"] == "playwright")
    assert tuple(pw_entry["args"]) == DEFAULT_MCP_MODULE_ARGS
    assert mgr.build_mcp_args("Work Chrome") == [
        *pw_entry["args"],
        "--user-data-dir",
        str(profile_dir),
    ]
    assert mgr.build_mcp_args("Work Chrome", include_module=False) == [
        "--user-data-dir",
        str(profile_dir),
    ]

    # Lock detection
    (profile_dir / "SingletonLock").write_text("12345", encoding="utf-8")
    lock = mgr.lock_status("Work Chrome")
    assert lock["locked"] is True
    assert "SingletonLock" in lock["lock_files"]


def test_browser_profile_delete_uses_send2trash_only(tmp_path, monkeypatch) -> None:
    mgr = BrowserProfileManager(base_dir=tmp_path)
    assert mgr.delete_profile("does_not_exist")["reason"] == "profile_not_found"

    created = mgr.create_profile("disposable")
    profile_dir = Path(created["path"])
    (profile_dir / "lockfile").write_bytes(b"")

    # Locked profile is protected by default
    blocked = mgr.delete_profile("disposable")
    assert blocked["ok"] is False
    assert blocked["reason"] == "profile_locked"
    assert profile_dir.is_dir()

    # Track send2trash calls and ensure shutil.rmtree is never called
    trashed: list[str] = []

    def fake_send2trash(path: str) -> None:
        trashed.append(path)

    def forbid_rmtree(*_args, **_kwargs) -> None:
        raise AssertionError("shutil.rmtree must NEVER be called by delete_profile")

    monkeypatch.setitem(sys.modules, "send2trash", SimpleNamespace(send2trash=fake_send2trash))
    monkeypatch.setattr("shutil.rmtree", forbid_rmtree)

    deleted = mgr.delete_profile("disposable", allow_locked=True)
    assert deleted["ok"] is True
    assert deleted["deleted"] is True
    assert deleted["method"] == "send2trash"
    assert trashed == [str(profile_dir)]

    # If send2trash is unavailable, refuse loudly
    monkeypatch.setitem(sys.modules, "send2trash", None)
    refused = mgr.delete_profile("disposable", allow_locked=True)
    assert refused["ok"] is False
    assert refused["deleted"] is False
    assert refused["available"] is False


def test_browser_profile_open_persistent_context_when_playwright_missing(tmp_path, monkeypatch) -> None:
    mgr = BrowserProfileManager(base_dir=tmp_path)
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)

    res_sync = mgr.open_persistent_context("headless_test")
    assert res_sync["ok"] is False
    assert res_sync["available"] is False
    assert "playwright" in res_sync["reason"].lower()

    res_async = asyncio.run(mgr.aopen_persistent_context("headless_test"))
    assert res_async["ok"] is False
    assert res_async["available"] is False
    assert "playwright" in res_async["reason"].lower()


# ── OmniParser ordered detector discovery ────────────────────────────────────


def _touch_weight(base: Path, rel: str) -> Path:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"weights")
    return path


def test_omniparser_ordered_detector_discovery(tmp_path) -> None:
    # Empty directory
    empty = discover_detectors(tmp_path)
    assert empty["active_detector"] is None
    assert empty["available_detectors"] == []
    assert [m["id"] for m in empty["missing_optional"]] == ["icon_detect_v3", "icon_detect_v2"]

    # Only v2 default icon_detect/model.pt present
    _touch_weight(tmp_path, "icon_detect/model.pt")
    only_default = discover_detectors(tmp_path)
    assert only_default["active_detector"] == "icon_detect"
    assert [d["id"] for d in only_default["available_detectors"]] == ["icon_detect"]
    assert [m["id"] for m in only_default["missing_optional"]] == ["icon_detect_v3", "icon_detect_v2"]

    # Add icon_detect_v2 -> takes priority over icon_detect
    _touch_weight(tmp_path, "icon_detect_v2/model.pt")
    with_v2 = discover_detectors(tmp_path)
    assert with_v2["active_detector"] == "icon_detect_v2"
    assert [d["id"] for d in with_v2["available_detectors"]] == ["icon_detect_v2", "icon_detect"]
    assert [m["id"] for m in with_v2["missing_optional"]] == ["icon_detect_v3"]

    # Add icon_detect_v3 -> highest priority (MIT TorchScript)
    _touch_weight(tmp_path, "icon_detect_v3/model.pt")
    with_v3 = discover_detectors(tmp_path)
    assert with_v3["active_detector"] == "icon_detect_v3"
    assert with_v3["active"]["backend"] == "torchscript"
    assert with_v3["active"]["license"] == "MIT"
    assert [d["id"] for d in with_v3["available_detectors"]] == [
        "icon_detect_v3",
        "icon_detect_v2",
        "icon_detect",
    ]
    assert with_v3["missing_optional"] == []


def test_omniparser_setup_status_and_fallback_from_broken_v3(tmp_path, monkeypatch) -> None:
    v3_path = _touch_weight(tmp_path, "icon_detect_v3/model.pt")
    v1_path = _touch_weight(tmp_path, "icon_detect/model.pt")

    plugin = OmniParserPlugin()
    asyncio.run(plugin.setup(_make_context(vision_omniparser={"weights_dir": str(tmp_path)})))
    assert plugin.detector_path == v3_path

    status = plugin.model_status()
    assert status["active_detector"] == "icon_detect_v3"
    assert [d["id"] for d in status["available_detectors"]] == ["icon_detect_v3", "icon_detect"]
    assert [m["id"] for m in status["missing_optional"]] == ["icon_detect_v2"]

    # Simulate broken v3 load -> clean fallback to icon_detect/model.pt
    sentinel_model = object()
    attempts: list[str] = []

    def fake_load(candidate=None):
        attempts.append(candidate["id"])
        if candidate["id"] == "icon_detect_v3":
            raise RuntimeError("corrupt torchscript archive")
        return sentinel_model

    monkeypatch.setattr(plugin, "_load_detector_sync", fake_load)
    monkeypatch.setattr("importlib.util.find_spec", lambda _name: SimpleNamespace(name=_name))

    ok = asyncio.run(plugin._ensure_detector())
    assert ok is True
    assert attempts == ["icon_detect_v3", "icon_detect"]
    assert plugin.detector_path == v1_path
    assert plugin._model is sentinel_model

    after = plugin.model_status()
    assert after["active_detector"] == "icon_detect"
    assert "icon_detect_v3" in (after["fallback_reason"] or "")


# ── GroundCascade Fara1.5-4B & OmniParser proposal fusion ────────────────────


def test_probe_fara_availability_honest_states(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("JARVIS_FARA_MODEL", raising=False)
    monkeypatch.delenv("JARVIS_FARA_MODEL_PATH", raising=False)
    monkeypatch.delenv("JARVIS_FARA_ENDPOINT", raising=False)

    # Absent on disk & llama-swap offline
    missing = probe_fara_availability(model_dir=tmp_path / "missing", check_llama_swap=False)
    assert missing["available"] is False
    assert missing["local_files_present"] is False
    assert "not found" in missing["reason"].lower()

    # Present on disk (GGUF + mmproj), not served yet
    fara_dir = tmp_path / "fara1.5-4b"
    fara_dir.mkdir()
    (fara_dir / "Fara1.5-4B-Q4_K_M.gguf").write_bytes(b"gguf")
    (fara_dir / "mmproj-Fara1.5-4B-f16.gguf").write_bytes(b"mmproj")
    unloaded = probe_fara_availability(model_dir=fara_dir, check_llama_swap=False)
    assert unloaded["available"] is False
    assert unloaded["local_files_present"] is True
    assert unloaded["backend"] == "local_files_unloaded"

    # Served by llama-swap /v1/models
    class _Resp:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"data": [{"id": "vision_vlm"}, {"id": "fara1.5-4b"}]}

    class _Client:
        def __init__(self, *, timeout: float) -> None:
            self.timeout = timeout

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *_args) -> None:
            pass

        def get(self, url: str) -> _Resp:
            assert url == "http://127.0.0.1:8080/v1/models"
            return _Resp()

    monkeypatch.setattr("jarvis_one.desktop.vision_grounder.httpx.Client", _Client)
    live = probe_fara_availability(model_dir=fara_dir, check_llama_swap=True)
    assert live["available"] is True
    assert live["backend"] == "fara1.5-4b"
    assert live["model"] == "fara1.5-4b"
    assert live["llama_swap_loaded"] is True


def test_parse_and_query_fara_coordinate_formats(monkeypatch) -> None:
    assert _parse_grounding_point_text('{"x": 0.25, "y": 0.75}', label="Fara") == (0.25, 0.75)
    assert _parse_grounding_point_text('{"coordinate": [500, 250]}', label="Fara") == (0.5, 0.25)
    assert _parse_grounding_point_text('{"coordinate": [0.4, 0.6]}', label="Fara") == (0.4, 0.6)

    class _Resp:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"choices": [{"message": {"content": '{"coordinate": [200, 800]}'}}]}

    class _Client:
        def __init__(self, *, timeout: float) -> None:
            pass

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *_args) -> None:
            pass

        def post(self, *_args, **_kwargs) -> _Resp:
            return _Resp()

    monkeypatch.setattr("jarvis_one.desktop.vision_grounder.httpx.Client", _Client)
    assert query_fara_point_local(np.zeros((16, 16, 3), dtype=np.uint8), "submit") == (0.2, 0.8)


def test_resolve_grounding_point_fn_priority_and_fallback(tmp_path) -> None:
    def my_fara(_img, _q):
        return (0.1, 0.2)

    def my_vlm(_img, _q):
        return (0.8, 0.9)

    fn, meta = resolve_grounding_point_fn(fara_fn=my_fara, vlm_fn=my_vlm, check_llama_swap=False)
    assert fn is my_fara
    assert meta["selected"] == "fara_fn"
    assert meta["fallback_used"] is False

    fn2, meta2 = resolve_grounding_point_fn(
        vlm_fn=my_vlm,
        model_dir=tmp_path / "missing",
        check_llama_swap=False,
    )
    assert fn2 is my_vlm
    assert meta2["selected"] == "vision_vlm"
    assert meta2["fara_available"] is False
    assert meta2["fallback_used"] is True


def test_omniparser_proposal_fusion_and_cascade_integration() -> None:
    frame = np.zeros((1000, 1000, 3), dtype=np.uint8)
    uia = [UIAControl("Button:Save:", "Button", "Save", rect_px=(100, 100, 200, 160))]

    def fake_omni(image_b64: str, *, query=None, confidence=0.1, iou=0.7):
        assert len(image_b64) > 10
        return {
            "available": True,
            "active_detector": "icon_detect_v3",
            "image_width": 1000,
            "image_height": 1000,
            "elements": [
                # Overlaps Save UIA box >10% -> deduped
                {"id": 0, "bbox_xyxy": [105, 105, 195, 155], "confidence": 0.9, "class_name": "icon"},
                # Unique canvas icon at center (0.30, 0.30)
                {"id": 1, "bbox_xyxy": [280, 280, 320, 320], "confidence": 0.85, "class_name": "icon"},
            ],
        }

    prop = propose_regions_with_omniparser(
        frame,
        query="gear icon",
        omniparser_fn=fake_omni,
        uia_controls=uia,
        screen_bounds=(0, 0, 1000, 1000),
    )
    assert prop["available"] is True
    assert prop["active_detector"] == "icon_detect_v3"
    assert prop["fusion"] is not None
    assert prop["fusion"].vision_deduped == 1
    assert prop["fusion"].vision_kept == 1
    assert prop["candidates_norm"] == [pytest.approx((0.30, 0.30))]

    # Unavailable proposal degrades honestly
    unavail = propose_regions_with_omniparser(
        frame,
        omniparser_fn=lambda *_a, **_k: {"available": False, "error": "weights missing"},
    )
    assert unavail["available"] is False
    assert unavail["candidates_norm"] == []

    # GroundCascade with Fara1.5-4B fast path
    cascade = GroundCascade(tau_s=0.04, detail_half_norm=0.18)
    r_fara = cascade.ground(
        frame,
        "gear",
        fara_fn=lambda _img, _q: (0.50, 0.50),
    )
    assert r_fara.ok is True
    assert r_fara.fara_used is True
    assert r_fara.grounder_backend == "fara1.5-4b"
    assert r_fara.stage == "stage1_fast_path"

    # GroundCascade falls back to VLM when Fara raises, and uses OmniParser
    # proposals to break Stage-2 disagreement (preserving p_C near (0.30, 0.30))
    def boom_fara(_img, _q):
        raise RuntimeError("fara offline")

    r_fb = cascade.ground(
        frame,
        "gear",
        fara_fn=boom_fara,
        context_fn=lambda _img, _q: (0.30, 0.30),
        detail_fn=lambda _img, _q: (0.95, 0.95),
        omniparser_fn=fake_omni,
        use_omniparser_proposals=True,
    )
    assert r_fb.ok is True
    assert r_fb.fara_used is False
    assert r_fb.grounder_backend == "vlm_fallback"
    assert r_fb.omniparser_proposals == 2
    assert r_fb.stage == "stage2_context_preserved"
    assert r_fb.point_norm == (0.30, 0.30)


# ── model_manifest.json sanity ───────────────────────────────────────────────


def test_model_manifest_optional_pack_b_entries_are_honest() -> None:
    manifest = json.loads((REPO_ROOT / "configs" / "model_manifest.json").read_text(encoding="utf-8"))
    by_id = {m["id"]: m for m in manifest["models"]}

    assert "vision_omniparser_v3" in by_id
    assert by_id["vision_omniparser_v3"]["optional"] is True
    assert by_id["vision_omniparser_v3"]["repo_id"] == "microsoft/OmniParser-v2.0"
    assert not any("sha256" in f for f in by_id["vision_omniparser_v3"]["files"])

    assert "vision_fara15_4b" in by_id
    assert by_id["vision_fara15_4b"]["optional"] is True
    assert by_id["vision_fara15_4b"]["repo_id"] == "bartowski/Fara1.5-4B-GGUF"
    assert not any("sha256" in f for f in by_id["vision_fara15_4b"]["files"])

    # Optional models must not be forced into minimal/standard/full profiles
    for profile_name, model_ids in manifest["profiles"].items():
        assert "vision_omniparser_v3" not in model_ids, profile_name
        assert "vision_fara15_4b" not in model_ids, profile_name
