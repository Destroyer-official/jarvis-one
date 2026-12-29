"""Unit tests for DeliberateEngine (2-Tier Local Model Council + RAM safety valve)."""

from __future__ import annotations

import asyncio

from jarvis_one.platform.deliberate_engine import DeliberateEngine, select_specialist_model


def test_model_council_and_ram_safety_valve() -> None:
    seen_models: list[str] = []

    async def _fake_llm(model: str, messages: list[dict], max_tokens: int) -> str:
        seen_models.append(model)
        return f"[{model}] reasoned response"

    # 1. RAM <= 92% -> exclusive sequential swap wakes Tier-2 specialist (gguf-coder for code bug)
    assert select_specialist_model("fix Python traceback bug") == "gguf-coder"
    eng_ok = DeliberateEngine(llm_call=_fake_llm, ram_pct_fn=lambda: 81.5)
    res_ok = asyncio.run(eng_ok.deliberate(mode="model_council", question="fix Python traceback bug"))
    assert res_ok["ok"] is True
    assert res_ok["mode"] == "model_council"
    assert res_ok["models_used"] == ["gguf-local", "gguf-coder"]
    assert len(res_ok["perspectives"]) == 2

    # 2. RAM > 92% -> emergency single-model guard degrades to self_council on resident gguf-local
    seen_models.clear()
    eng_high = DeliberateEngine(llm_call=_fake_llm, ram_pct_fn=lambda: 95.0)
    res_fb = asyncio.run(eng_high.deliberate(mode="model_council", question="design distributed cache"))
    assert res_fb["ok"] is True
    assert res_fb["mode"] == "self_council"
    assert res_fb["models_used"] == ["gguf-local"]
    assert "emergency guard" in res_fb["fallback_reason"].lower()
    assert all(m == "gguf-local" for m in seen_models)
