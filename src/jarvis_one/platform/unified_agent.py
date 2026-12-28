"""Unified zero-hardcoding ReAct + CodeMode agent loop on resident Qwen3.5-4B.

Replaces split-brain hardcoded chat/worklist routing with a single native
tool-calling loop using:
  - Frozen session-start prefix (configs/SOUL.md + core user facts) at token 0
    for llama-server KV prefix caching (cache_n > 0).
  - Antigravity-style 3-tier lifecycle hooks (Inspect / Decide / Transform).
  - Minimal 6-tool universal surface (shell, codemode, file_op, discover_tools,
    forge_skill, memory_op).
  - Pi-style failed-turn compaction & context compaction (max 8 turns).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx

from .hooks import HookContext, HookEngine, HookPoint, build_default_hook_engine
from .paths import CONFIG_DIR
from .universal_tools import UNIVERSAL_TOOL_SCHEMAS, UniversalToolSurface

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gguf-local"
DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1"
DEFAULT_MAX_TURNS = 8
COMPACTION_CHAR_THRESHOLD = 16_000


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_soul_markdown(soul_path: Optional[Path] = None) -> str:
    path = soul_path or (CONFIG_DIR / "SOUL.md")
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return (
        "You are JARVIS ONE on Shantanu's Windows 11 PC (pwsh 7.7.1, Python). "
        "Use tools for live checks; reply directly to greetings."
    )


def _compact_failed_observation(obs: dict[str, Any]) -> str:
    """Pi-style failed-turn compaction: keep only essential error/block reason."""
    compact = {
        "ok": False,
        "blocked": bool(obs.get("blocked")),
        "error": str(obs.get("reason") or obs.get("error") or obs.get("stderr") or "failed")[:240],
    }
    return json.dumps(compact, ensure_ascii=False)


def _compact_history_in_place(messages: list[dict[str, Any]], *, keep_tail: int = 4) -> list[dict[str, Any]]:
    """Compact older tool outputs while keeping index 0 (frozen system prefix) intact."""
    if len(messages) <= keep_tail + 2:
        return messages
    cutoff = len(messages) - keep_tail
    for idx in range(1, cutoff):
        msg = messages[idx]
        if msg.get("role") == "tool":
            content = str(msg.get("content") or "")
            if len(content) > 220:
                msg["content"] = content[:180] + "...[compacted]"
    return messages


@dataclass
class UnifiedRunResult:
    run_id: str
    session_id: str
    response: str
    backend: str = DEFAULT_MODEL
    model: str = DEFAULT_MODEL
    available: bool = True
    degraded_reason: Optional[str] = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, Any] = field(default_factory=dict)
    sent_at: str = field(default_factory=_now_iso)
    replied_at: str = field(default_factory=_now_iso)


LLMCallable = Callable[[list[dict[str, Any]], Optional[list[dict[str, Any]]]], Awaitable[dict[str, Any]]]


class UnifiedAgent:
    """Single native tool-calling ReAct + CodeMode loop."""

    def __init__(
        self,
        *,
        tools: Optional[UniversalToolSurface] = None,
        hooks: Optional[HookEngine] = None,
        memory: Any = None,
        events: Any = None,
        llama_swap_url: str = DEFAULT_LLAMA_SWAP_URL,
        model: str = DEFAULT_MODEL,
        max_turns: int = DEFAULT_MAX_TURNS,
        soul_path: Optional[Path] = None,
        llm_call: Optional[LLMCallable] = None,
    ) -> None:
        self.hooks = hooks or build_default_hook_engine(events=events)
        self.tools = tools or UniversalToolSurface(hooks=self.hooks, memory=memory)
        self.memory = memory
        self.events = events
        self.llama_swap_url = llama_swap_url.rstrip("/")
        self.model = model
        self.max_turns = max(1, int(max_turns))
        self.soul_path = soul_path
        self._llm_call = llm_call
        self._session_prefixes: dict[str, str] = {}
        self._session_histories: dict[str, list[dict[str, Any]]] = {}
        self._http_client: Optional[httpx.AsyncClient] = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=10.0))
        return self._http_client

    def clear_session(self, session_id: str) -> None:
        self._session_prefixes.pop(session_id, None)
        self._session_histories.pop(session_id, None)

    def _get_or_create_session_prefix(self, session_id: str, run_id: str) -> str:
        """Build & freeze SOUL.md + core user facts once per session at token 0."""
        cached = self._session_prefixes.get(session_id)
        if cached is not None:
            return cached

        soul = _load_soul_markdown(self.soul_path)
        facts_block = ""
        if self.memory is not None:
            try:
                items = self.memory.recall(
                    session_id,
                    "Shantanu core user profile preferences",
                    cross_session=True,
                    top_k=3,
                )
                lines = []
                for it in items or []:
                    txt = str(getattr(it, "summary", None) or getattr(it, "content", "") or "").strip()
                    if txt:
                        lines.append(f"- {txt[:120]}")
                if lines:
                    facts_block = "\n\n## Core User Facts\n" + "\n".join(lines[:3])
            except Exception as exc:  # noqa: BLE001
                logger.debug("Frozen session facts recall skipped: %s", exc)

        prefix = f"{soul}{facts_block}"
        ctx = HookContext(
            point=HookPoint.SESSION_START,
            session_id=session_id,
            run_id=run_id,
            metadata={"prefix": prefix},
        )
        ctx = self.hooks.run_transform(ctx)
        self.hooks.run_inspect(ctx)
        prefix = str(ctx.metadata.get("prefix") or prefix)
        self._session_prefixes[session_id] = prefix
        return prefix

    async def _call_llm(
        self,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
    ) -> dict[str, Any]:
        if self._llm_call is not None:
            return await self._llm_call(messages, tools)

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.25,
            "max_tokens": 768,
            "stream": False,
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        client = self._get_http_client()
        url = f"{self.llama_swap_url}/chat/completions"
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        return resp.json()

    def _emit_hud(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.events is not None and hasattr(self.events, "publish"):
            try:
                self.events.publish(event_type, payload)
            except Exception:  # noqa: BLE001
                pass

    async def run(
        self,
        message: str,
        *,
        session_id: str = "default",
        stream_cb: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> UnifiedRunResult:
        """Execute one user turn through the unified native tool-calling loop."""
        sent_at = _now_iso()
        t_start = time.perf_counter()
        run_id = f"uni-{uuid.uuid4().hex[:10]}"

        prefix = self._get_or_create_session_prefix(session_id, run_id)
        history = self._session_histories.setdefault(session_id, [])
        # Keep bounded conversation history while preserving frozen token-0 prefix
        if len(history) > 12:
            history = history[-12:]
            self._session_histories[session_id] = history

        messages: list[dict[str, Any]] = [{"role": "system", "content": prefix}]
        messages.extend(history)
        messages.append({"role": "user", "content": str(message)})

        pre_ctx = HookContext(
            point=HookPoint.PRE_TURN,
            session_id=session_id,
            run_id=run_id,
            messages=messages,
        )
        pre_ctx = self.hooks.run_transform(pre_ctx)
        self.hooks.run_inspect(pre_ctx)
        messages = pre_ctx.messages

        steps: list[dict[str, Any]] = []
        trace: list[dict[str, Any]] = []
        llm_wall_ms = 0.0
        last_cache_n: Optional[int] = None
        last_prompt_n: Optional[int] = None
        last_prompt_ms: Optional[float] = None
        final_text = ""

        try:
            for turn_idx in range(self.max_turns):
                total_chars = sum(len(json.dumps(m, default=str)) for m in messages)
                if total_chars > COMPACTION_CHAR_THRESHOLD:
                    comp_ctx = HookContext(
                        point=HookPoint.CONTEXT_COMPACTION,
                        session_id=session_id,
                        run_id=run_id,
                        messages=messages,
                    )
                    comp_ctx = self.hooks.run_transform(comp_ctx)
                    messages = _compact_history_in_place(comp_ctx.messages)

                llm_t0 = time.perf_counter()
                data = await self._call_llm(messages, UNIVERSAL_TOOL_SCHEMAS)
                llm_wall_ms += (time.perf_counter() - llm_t0) * 1000.0

                timings = data.get("timings") if isinstance(data, dict) else None
                if isinstance(timings, dict):
                    last_cache_n = timings.get("cache_n")
                    last_prompt_n = timings.get("prompt_n")
                    last_prompt_ms = timings.get("prompt_ms")

                choices = data.get("choices") or []
                msg = (choices[0].get("message") or {}) if choices else {}
                tool_calls = msg.get("tool_calls") or []
                content = str(msg.get("content") or "").strip()

                if not tool_calls:
                    final_text = content
                    break

                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": tool_calls,
                }
                messages.append(assistant_msg)

                for tc in tool_calls:
                    tc_id = str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}")
                    fn = tc.get("function") or {}
                    tool_name = str(fn.get("name") or "").strip()
                    raw_args = fn.get("arguments")
                    if isinstance(raw_args, str):
                        try:
                            args = json.loads(raw_args) if raw_args.strip() else {}
                        except json.JSONDecodeError:
                            args = {"_raw": raw_args}
                    elif isinstance(raw_args, dict):
                        args = raw_args
                    else:
                        args = {}

                    step_id = len(steps) + 1
                    step_t0 = time.perf_counter()
                    self._emit_hud("agent.step", {
                        "run_id": run_id,
                        "session_id": session_id,
                        "step": step_id,
                        "tool": tool_name,
                        "status": "running",
                    })
                    if stream_cb is not None:
                        await stream_cb({"type": "tool_start", "step": step_id, "tool": tool_name, "arguments": args})

                    obs = await self.tools.execute(
                        tool_name,
                        args,
                        session_id=session_id,
                        run_id=run_id,
                    )
                    step_ms = round((time.perf_counter() - step_t0) * 1000.0, 2)
                    ok = bool(obs.get("ok", True)) and not bool(obs.get("blocked"))
                    blocked = bool(obs.get("blocked"))

                    if not ok:
                        err_ctx = HookContext(
                            point=HookPoint.TOOL_ERROR_RECOVERY,
                            session_id=session_id,
                            run_id=run_id,
                            tool_name=tool_name,
                            arguments=args,
                            result=obs,
                            error=str(obs.get("reason") or obs.get("error") or "failed"),
                        )
                        err_ctx = self.hooks.run_transform(err_ctx)
                        self.hooks.run_inspect(err_ctx)
                        obs_str = _compact_failed_observation(obs)
                    else:
                        obs_str = json.dumps(obs, ensure_ascii=False, default=str)

                    step_record = {
                        "id": step_id,
                        "turn": turn_idx + 1,
                        "tool": tool_name,
                        "arguments": args,
                        "status": "blocked" if blocked else ("done" if ok else "error"),
                        "ok": ok,
                        "blocked": blocked,
                        "duration_ms": step_ms,
                        "reason": obs.get("reason") if blocked else None,
                    }
                    steps.append(step_record)
                    trace.append({
                        **step_record,
                        "output_preview": obs_str[:300],
                    })
                    self._emit_hud("agent.step", {
                        "run_id": run_id,
                        "session_id": session_id,
                        "step": step_id,
                        "tool": tool_name,
                        "status": step_record["status"],
                        "duration_ms": step_ms,
                    })
                    if stream_cb is not None:
                        await stream_cb({"type": "tool_done", **step_record, "output_preview": obs_str[:300]})

                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": obs_str,
                    })
            else:
                # Max turns reached: one synthesis pass without tools
                llm_t0 = time.perf_counter()
                data = await self._call_llm(messages, None)
                llm_wall_ms += (time.perf_counter() - llm_t0) * 1000.0
                choices = data.get("choices") or []
                final_text = str(((choices[0].get("message") or {}).get("content") or "") if choices else "").strip()
                if not final_text:
                    final_text = "Completed tool steps, but reached the maximum turn limit before a final summary."

        except Exception as exc:  # noqa: BLE001
            logger.exception("UnifiedAgent run failed: %s", exc)
            total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
            return UnifiedRunResult(
                run_id=run_id,
                session_id=session_id,
                response=f"Unified agent error: {exc}",
                backend=self.model,
                model=self.model,
                available=False,
                degraded_reason=str(exc),
                steps=steps,
                trace=trace,
                timings={"llm_wall_ms": round(llm_wall_ms, 2), "total_ms": total_ms},
                sent_at=sent_at,
                replied_at=_now_iso(),
            )

        # Persist clean user + assistant turn in session history (keeps KV prefix stable)
        history.append({"role": "user", "content": str(message)})
        history.append({"role": "assistant", "content": final_text})
        self._session_histories[session_id] = history[-12:]

        post_ctx = HookContext(
            point=HookPoint.POST_TURN,
            session_id=session_id,
            run_id=run_id,
            result=final_text,
            metadata={"steps": steps},
        )
        self.hooks.run_inspect(post_ctx)

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        return UnifiedRunResult(
            run_id=run_id,
            session_id=session_id,
            response=final_text,
            backend=self.model,
            model=self.model,
            available=True,
            steps=steps,
            trace=trace,
            timings={
                "llm_wall_ms": round(llm_wall_ms, 2),
                "llm_cache_n": last_cache_n,
                "llm_prompt_n": last_prompt_n,
                "llm_prompt_ms": last_prompt_ms,
                "tool_calls": len(steps),
                "total_ms": total_ms,
            },
            sent_at=sent_at,
            replied_at=_now_iso(),
        )
