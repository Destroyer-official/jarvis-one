"""Self-directed metacognitive deliberation & 2-Tier Local Model Council (JARVIS v3.0).

Implements DynaFlow (arXiv:2610.34467) + TTEL (arXiv:2607.21453) + ADIAS (arXiv:2608.06410):
  - "deep_think":   extended step-by-step reasoning on resident gguf-local (0 MB extra RAM).
  - "self_council": 2-role adversarial debate (Pragmatist vs. Skeptic -> Synthesizer) on gguf-local.
  - "model_council": cross-architecture local council consulting a Tier-2 specialist
                     (gguf-thinker / gguf-coder / vision_vlm) via Exclusive Sequential Swap
                     with NVMe KV-cache save/restore and an emergency > 92% single-model RAM guard.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx
import psutil

from .paths import DATA_DIR

logger = logging.getLogger(__name__)

DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1"
RESIDENT_MODEL = "gguf-local"
RAM_SAFETY_THRESHOLD_PCT = 92.0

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

    def _llama_swap_root(self) -> str:
        base = self.llama_swap_url.rstrip("/")
        return base[:-3] if base.endswith("/v1") else base

    async def _save_resident_kv(self, filename: str) -> dict[str, Any]:
        if self._llm_call is not None:
            return {"ok": True, "filename": filename, "mocked": True}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0)) as client:
                r_run = await client.get(f"{self._llama_swap_root()}/running")
                running = [
                    str(item.get("model") or "")
                    for item in (r_run.json().get("running") or [])
                    if isinstance(item, dict)
                ] if r_run.status_code == 200 else []
                if not any(m in running for m in (self.resident_model, "gguf-brain", "gguf-local")):
                    return {"ok": False, "reason": "resident_not_running"}
                resp = await client.post(
                    f"{self._llama_swap_root()}/upstream/{self.resident_model}/slots/0?action=save",
                    json={"filename": filename},
                )
                resp.raise_for_status()
                return {"ok": True, "filename": filename}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": str(exc)}

    async def _wake_and_restore_resident_kv(self, session_filename: str) -> dict[str, Any]:
        if self._llm_call is not None:
            return {"ok": True, "filename": session_filename, "mocked": True}
        kv_dir = DATA_DIR / "kv_cache"
        candidates = [session_filename, "turn0_prefix.bin"]
        target = next((name for name in candidates if (kv_dir / name).is_file()), None)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=10.0)) as client:
                h = await client.get(f"{self._llama_swap_root()}/upstream/{self.resident_model}/health")
                h.raise_for_status()
                if target is None:
                    return {"ok": True, "restored": False, "reason": "no_kv_snapshot"}
                resp = await client.post(
                    f"{self._llama_swap_root()}/upstream/{self.resident_model}/slots/0?action=restore",
                    json={"filename": target},
                )
                resp.raise_for_status()
                return {"ok": True, "restored": True, "filename": target}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "restored": False, "reason": str(exc)}

    async def _ask_model(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int = 384,
        reasoning_budget_tokens: int = 0,
    ) -> str:
        if self._llm_call is not None:
            return await self._llm_call(model, messages, max_tokens)

        budget = max(0, int(reasoning_budget_tokens))
        is_resident = model in {self.resident_model, "gguf-local", "gguf-brain"}
        target_model = "gguf-brain" if (is_resident and budget > 0) else model
        # Cap each persona call strictly at <= 512 tokens (no budget+512 inflation)
        effective_max_tokens = max(64, min(512, int(max_tokens)))

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": effective_max_tokens,
            "stream": True,
            "cache_prompt": True,
        }
        if is_resident:
            payload["reasoning_budget_tokens"] = budget
            payload["thinking_budget_tokens"] = budget
            payload["chat_template_kwargs"] = {"enable_thinking": budget > 0}

        timeout = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
        content_parts: list[str] = []
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", f"{self.llama_swap_url}/chat/completions", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    raw_ev = line[6:].strip()
                    if raw_ev == "[DONE]":
                        break
                    try:
                        chunk = json.loads(raw_ev)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if delta.get("content"):
                        content_parts.append(str(delta["content"]))
        return "".join(content_parts).strip()

    async def deliberate(
        self,
        *,
        mode: str = "deep_think",
        question: str,
        context: str = "",
        image_path: str = "",
        session_id: str = "default",
        reasoning_budget_tokens: int = 256,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        clean_mode = str(mode or "deep_think").strip().lower()
        q = str(question or "").strip()
        if not q:
            return {"ok": False, "error": "deliberate question must not be empty"}
        ctx_block = f"\n\nContext:\n{context[:900]}" if context else ""
        capped_budget = max(0, min(256, int(reasoning_budget_tokens)))

        if clean_mode == "deep_think":
            ans = await self._ask_model(
                self.resident_model,
                [
                    {"role": "system", "content": "Think step by step, check edge cases, and give a concise actionable conclusion."},
                    {"role": "user", "content": f"Question: {q}{ctx_block}"},
                ],
                max_tokens=512,
                reasoning_budget_tokens=capped_budget,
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
            if ram_pct <= self.ram_threshold_pct:
                specialist = select_specialist_model(q, image_path=image_path)
                safe_sid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(session_id or "default"))[:48] or "default"
                session_kv_file = f"session_{safe_sid}.bin"
                try:
                    p1 = await self._ask_model(
                        self.resident_model,
                        [
                            {"role": "system", "content": "You are the Pragmatist Solver. Propose a concrete solution concisely."},
                            {"role": "user", "content": f"Problem: {q}{ctx_block}"},
                        ],
                        max_tokens=384,
                    )
                    # Exclusive Sequential Swap:
                    # (a) Save resident slot-0 KV cache to NVMe before llama-swap evicts gguf-local.
                    kv_save = await self._save_resident_kv(session_kv_file)
                    # (b) Request Tier-2 specialist: llama-swap unloads gguf-local first, then loads specialist.
                    p2 = await self._ask_model(
                        specialist,
                        [
                            {"role": "system", "content": "You are an independent Specialist Auditor. Critique assumptions, find flaws or edge cases, and offer an alternative if better."},
                            {"role": "user", "content": f"Problem: {q}{ctx_block}\n\nProposal from {self.resident_model}:\n{p1}"},
                        ],
                        max_tokens=384,
                    )
                    # (c) Swap back to gguf-local and restore NVMe KV cache before synthesis.
                    kv_restore = await self._wake_and_restore_resident_kv(session_kv_file)
                    verdict = await self._ask_model(
                        self.resident_model,
                        [
                            {"role": "system", "content": "Synthesize both perspectives into one clear, verified decision."},
                            {"role": "user", "content": f"Problem: {q}\n\n{self.resident_model}: {p1}\n\n{specialist}: {p2}"},
                        ],
                        max_tokens=512,
                    )
                    return {
                        "ok": True,
                        "mode": "model_council",
                        "exclusive_swap": True,
                        "kv_save": kv_save,
                        "kv_restore": kv_restore,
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
                fallback_reason = f"host RAM {ram_pct:.1f}% > {self.ram_threshold_pct:.0f}% emergency guard; degraded to self_council"
        else:
            fallback_reason = ""

        # self_council (<= 2 rounds total: 1 critique round + 1 synthesis, <= 512 tokens/call)
        pragmatist = await self._ask_model(
            self.resident_model,
            [
                {"role": "system", "content": "Role: Pragmatist Solver. Propose the strongest direct solution in <= 5 bullets."},
                {"role": "user", "content": f"Problem: {q}{ctx_block}"},
            ],
            max_tokens=384,
        )
        skeptic = await self._ask_model(
            self.resident_model,
            [
                {"role": "system", "content": "Role: Skeptic Auditor. Expose hidden assumptions, failure modes, and counterexamples in <= 5 bullets."},
                {"role": "user", "content": f"Problem: {q}{ctx_block}\n\nPragmatist Proposal:\n{pragmatist}"},
            ],
            max_tokens=384,
        )
        verdict = await self._ask_model(
            self.resident_model,
            [
                {"role": "system", "content": "Role: Synthesizer. Combine Pragmatist and Skeptic into one final actionable verdict."},
                {"role": "user", "content": f"Problem: {q}\n\nPragmatist:\n{pragmatist}\n\nSkeptic:\n{skeptic}"},
            ],
            max_tokens=512,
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
