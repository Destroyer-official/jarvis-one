"""Self-directed metacognitive deliberation & 2-Tier Local Model Council (JARVIS v3.0).

Implements DynaFlow (arXiv:2610.34467) + TTEL (arXiv:2607.21453) + ADIAS (arXiv:2608.06410):
  - "deep_think":   extended step-by-step reasoning on resident gguf-local (0 MB extra RAM).
  - "self_council": 2-role adversarial debate (Pragmatist vs. Skeptic -> Synthesizer) on gguf-local.
  - "model_council": cross-architecture local council consulting a Tier-2 specialist
                     (gguf-thinker / gguf-coder / vision_vlm) with a RAM < 76% safety valve.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable, Optional

import httpx
import psutil

logger = logging.getLogger(__name__)

DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1"
RESIDENT_MODEL = "gguf-local"
RAM_SAFETY_THRESHOLD_PCT = 76.0

CouncilLLMCallable = Callable[[str, list[dict[str, Any]], int], Awaitable[str]]


def select_specialist_model(question: str, *, image_path: str = "") -> str:
    """Pick the best Tier-2 specialist from llama-swap.yaml without hardcoded recovery chains."""
    if image_path:
        return "vision_vlm"
    q = str(question or "").lower()
    if any(k in q for k in ("screenshot", "screen", "ui ", "window", "image")):
        return "vision_vlm"
    if any(k in q for k in ("code", "bug", "traceback", "syntax", "function", "refactor", "python", "sql")):
        return "gguf-coder"
    return "gguf-thinker"


class DeliberateEngine:
    """2-Tier Local Model Council & metacognitive deliberation engine."""

    def __init__(
        self,
        *,
        llama_swap_url: str = DEFAULT_LLAMA_SWAP_URL,
        resident_model: str = RESIDENT_MODEL,
        ram_threshold_pct: float = RAM_SAFETY_THRESHOLD_PCT,
        llm_call: Optional[CouncilLLMCallable] = None,
        ram_pct_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.llama_swap_url = llama_swap_url.rstrip("/")
        self.resident_model = resident_model
        self.ram_threshold_pct = float(ram_threshold_pct)
        self._llm_call = llm_call
        self._ram_pct_fn = ram_pct_fn or (lambda: float(psutil.virtual_memory().percent))

    async def _ask_model(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int = 512,
    ) -> str:
        if self._llm_call is not None:
            return await self._llm_call(model, messages, max_tokens)

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": int(max_tokens),
            "stream": False,
            "cache_prompt": True,
        }
        if model == self.resident_model:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=10.0)) as client:
            resp = await client.post(f"{self.llama_swap_url}/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or []
            return str(((choices[0].get("message") or {}).get("content") or "") if choices else "").strip()

    async def deliberate(
        self,
        *,
        mode: str = "deep_think",
        question: str,
        context: str = "",
        image_path: str = "",
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        clean_mode = str(mode or "deep_think").strip().lower()
        q = str(question or "").strip()
        if not q:
            return {"ok": False, "error": "deliberate question must not be empty"}
        ctx_block = f"\n\nContext:\n{context[:900]}" if context else ""

        if clean_mode == "deep_think":
            ans = await self._ask_model(
                self.resident_model,
                [
                    {"role": "system", "content": "Think step by step, check edge cases, and give a concise actionable conclusion."},
                    {"role": "user", "content": f"Question: {q}{ctx_block}"},
                ],
                max_tokens=640,
            )
            return {
                "ok": True,
                "mode": "deep_think",
                "models_used": [self.resident_model],
                "perspectives": [{"model": self.resident_model, "role": "deep_think", "point": ans}],
                "verdict": ans,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        if clean_mode == "model_council":
            ram_pct = self._ram_pct_fn()
            if ram_pct < self.ram_threshold_pct:
                specialist = select_specialist_model(q, image_path=image_path)
                try:
                    p1 = await self._ask_model(
                        self.resident_model,
                        [
                            {"role": "system", "content": "You are the Pragmatist Solver. Propose a concrete solution concisely."},
                            {"role": "user", "content": f"Problem: {q}{ctx_block}"},
                        ],
                        max_tokens=384,
                    )
                    p2 = await self._ask_model(
                        specialist,
                        [
                            {"role": "system", "content": "You are an independent Specialist Auditor. Critique assumptions, find flaws or edge cases, and offer an alternative if better."},
                            {"role": "user", "content": f"Problem: {q}{ctx_block}\n\nProposal from {self.resident_model}:\n{p1}"},
                        ],
                        max_tokens=384,
                    )
                    verdict = await self._ask_model(
                        self.resident_model,
                        [
                            {"role": "system", "content": "Synthesize both perspectives into one clear, verified decision."},
                            {"role": "user", "content": f"Problem: {q}\n\n{self.resident_model}: {p1}\n\n{specialist}: {p2}"},
                        ],
                        max_tokens=448,
                    )
                    return {
                        "ok": True,
                        "mode": "model_council",
                        "ram_pct": ram_pct,
                        "models_used": [self.resident_model, specialist],
                        "perspectives": [
                            {"model": self.resident_model, "role": "Pragmatist Solver", "point": p1},
                            {"model": specialist, "role": "Specialist Auditor", "point": p2},
                        ],
                        "verdict": verdict,
                        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }
                except Exception as exc:  # noqa: BLE001
                    fallback_reason = f"specialist {specialist} failed ({exc}); degraded to self_council"
            else:
                fallback_reason = f"host RAM {ram_pct:.1f}% >= {self.ram_threshold_pct:.0f}% safety valve; degraded to self_council"
        else:
            fallback_reason = ""

        # self_council (either requested directly or graceful RAM-gated fallback)
        pragmatist = await self._ask_model(
            self.resident_model,
            [
                {"role": "system", "content": "Role: Pragmatist Solver. Propose the strongest direct solution in <= 5 bullets."},
                {"role": "user", "content": f"Problem: {q}{ctx_block}"},
            ],
            max_tokens=320,
        )
        skeptic = await self._ask_model(
            self.resident_model,
            [
                {"role": "system", "content": "Role: Skeptic Auditor. Expose hidden assumptions, failure modes, and counterexamples in <= 5 bullets."},
                {"role": "user", "content": f"Problem: {q}{ctx_block}\n\nPragmatist Proposal:\n{pragmatist}"},
            ],
            max_tokens=320,
        )
        verdict = await self._ask_model(
            self.resident_model,
            [
                {"role": "system", "content": "Role: Synthesizer. Combine Pragmatist and Skeptic into one final actionable verdict."},
                {"role": "user", "content": f"Problem: {q}\n\nPragmatist:\n{pragmatist}\n\nSkeptic:\n{skeptic}"},
            ],
            max_tokens=384,
        )
        out: dict[str, Any] = {
            "ok": True,
            "mode": "self_council",
            "requested_mode": clean_mode,
            "models_used": [self.resident_model],
            "perspectives": [
                {"model": self.resident_model, "role": "Pragmatist Solver", "point": pragmatist},
                {"model": self.resident_model, "role": "Skeptic Auditor", "point": skeptic},
            ],
            "verdict": verdict,
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if fallback_reason:
            out["fallback_reason"] = fallback_reason
            out["ram_pct"] = self._ram_pct_fn()
        return out
