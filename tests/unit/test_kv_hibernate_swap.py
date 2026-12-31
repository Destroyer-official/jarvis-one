"""Unit tests for Strict 1-Model Matrix, NVMe KV-Cache Hibernation, and Exclusive Swap."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import yaml

from jarvis_one.platform import unified_agent as ua_mod
from jarvis_one.platform.deliberate_engine import (
    RAM_SAFETY_THRESHOLD_PCT,
    DeliberateEngine,
)
from jarvis_one.platform.unified_agent import UnifiedAgent


def test_llama_swap_yaml_strict_exclusive_matrix() -> None:
    cfg = yaml.safe_load(Path("configs/llama-swap.yaml").read_text(encoding="utf-8"))
    models = cfg["models"]
    brain_cmd = models["gguf-brain"]["cmd"]
    assert "--slot-save-path" in brain_cmd
    assert "-fa on" in brain_cmd
    assert "-ctk q8_0" in brain_cmd
    assert "-c 8192" in brain_cmd
    assert "-lm none" in brain_cmd
    assert models["gguf-brain"]["ttl"] == 600
    for sec in ("gguf-fast", "gguf-lfm", "gguf-coder", "vision_vlm", "reranker"):
        assert models[sec]["ttl"] == 60

    sets = cfg["matrix"]["sets"]
    assert "exclusive_slot" in sets
    assert "|" in sets["exclusive_slot"]
    assert "brain_coder" not in sets


def test_turn0_meta_invalidation_and_sleep_wake(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(ua_mod, "DATA_DIR", tmp_path)
    soul = tmp_path / "SOUL.md"
    soul.write_text("You are JARVIS v1.", encoding="utf-8")

    calls: list[tuple[str, str]] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
            self._payload = payload
            self.status_code = status_code
            self.content = json.dumps(payload).encode("utf-8")

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeClient:
        is_closed = False

        async def post(self, url: str, json: dict[str, Any] | None = None) -> _FakeResp:  # noqa: A002
            calls.append(("POST", url))
            if "slots/0?action=save" in url:
                kv_dir = tmp_path / "kv_cache"
                kv_dir.mkdir(parents=True, exist_ok=True)
                (kv_dir / str((json or {}).get("filename") or "turn0_prefix.bin")).write_bytes(b"KVDATA" * 200_000)
                return _FakeResp({"id_slot": 0, "n_saved": 1234})
            if "slots/0?action=restore" in url:
                return _FakeResp({"id_slot": 0, "n_restored": 1234})
            if url.endswith("/api/models/unload"):
                return _FakeResp({"msg": "ok"})
            if url.endswith("/chat/completions"):
                return _FakeResp({"choices": [{"message": {"content": "ok"}}], "timings": {"prompt_n": 1234}})
            return _FakeResp({})

        async def get(self, url: str) -> _FakeResp:
            calls.append(("GET", url))
            if url.endswith("/running"):
                return _FakeResp({"running": [{"model": "gguf-brain"}]})
            if "/health" in url:
                return _FakeResp({"status": "ok"})
            return _FakeResp({})

    agent = UnifiedAgent(soul_path=soul)
    agent._http_client = _FakeClient()  # type: ignore[assignment]

    # 1. Cold prewarm saves turn0_prefix.bin + sidecar meta
    pw1 = asyncio.run(agent.prewarm_kv_slot0())
    assert pw1["ok"] is True
    assert pw1["restored"] is False
    assert (tmp_path / "kv_cache" / "turn0_prefix.bin").is_file()
    assert (tmp_path / "kv_cache" / "turn0_prefix.meta.json").is_file()

    # 2. Second prewarm with unchanged SOUL.md restores directly without chat/completions prefill
    calls.clear()
    pw2 = asyncio.run(agent.prewarm_kv_slot0())
    assert pw2["ok"] is True
    assert pw2["restored"] is True
    assert any("slots/0?action=restore" in u for _, u in calls)
    assert not any(u.endswith("/chat/completions") for _, u in calls)

    # 3. Changing SOUL.md invalidates the sidecar hash
    soul.write_text("You are JARVIS v2 (updated).", encoding="utf-8")
    agent._canonical_prefix = None
    agent._session_prefixes.clear()
    new_pfx = agent._get_or_create_session_prefix("default", "check")
    assert agent._is_turn0_snapshot_valid(agent._compute_turn0_meta(new_pfx)) is False

    # 4. Sleep & Wake
    calls.clear()
    sl = asyncio.run(agent.sleep_models())
    assert sl["ok"] is True and sl["sleeping"] is True
    assert any(u.endswith("/api/models/unload") for _, u in calls)

    calls.clear()
    wk = asyncio.run(agent.wake_models())
    assert wk["ok"] is True and wk["sleeping"] is False
    assert any("/upstream/gguf-local/health" in u for _, u in calls)


def test_deliberate_exclusive_swap_emergency_threshold() -> None:
    assert RAM_SAFETY_THRESHOLD_PCT == 92.0
    seen: list[str] = []

    async def _fake_llm(model: str, messages: list[dict[str, Any]], max_tokens: int) -> str:
        seen.append(model)
        return f"[{model}] ok"

    # At 85% RAM, exclusive sequential swap STILL runs model_council
    eng = DeliberateEngine(llm_call=_fake_llm, ram_pct_fn=lambda: 85.0)
    res = asyncio.run(eng.deliberate(mode="model_council", question="fix python bug"))
    assert res["ok"] is True
    assert res["mode"] == "model_council"
    assert res["exclusive_swap"] is True
    assert seen == ["gguf-local", "gguf-coder", "gguf-local"]

    # At 95% RAM (> 92%), emergency guard degrades to self_council
    seen.clear()
    eng_em = DeliberateEngine(llm_call=_fake_llm, ram_pct_fn=lambda: 95.0)
    res_em = asyncio.run(eng_em.deliberate(mode="model_council", question="fix python bug"))
    assert res_em["ok"] is True
    assert res_em["mode"] == "self_council"
    assert "emergency guard" in res_em["fallback_reason"].lower()

