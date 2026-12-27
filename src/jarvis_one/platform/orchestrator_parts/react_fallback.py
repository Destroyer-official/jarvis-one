"""Iterative ReAct tool-calling fallback loop when upfront worklist planning cannot complete."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Mapping, Optional

from ..model_router import ModelRouterError
from .models import WorklistRun, WorklistStep


async def react_fallback_run(
    self,
    run: WorklistRun,
    *,
    backend: Optional[str] = None,
    persist_memory: bool = True,
    max_turns: int = 5,
) -> WorklistRun:
    """Bounded single-next-step ReAct fallback when multi-step _plan() returns 0 steps."""
    turn_limit = max(1, min(int(max_turns or 5), 5))
    generate_fn = getattr(self.models, "generate", None) if self.models is not None else None
    if not callable(generate_fn):
        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    menu = self.select_tool_menu(
        run.goal,
        forbidden_tools=run.forbidden_tools,
        forbidden_prefixes=run.forbidden_prefixes,
        forbid_dangerous=run.forbid_dangerous,
    )
    by_name = {item["name"]: item for item in self.catalog() if item.get("name")}
    allowed_names = [
        str(item.get("name") or "")
        for item in menu
        if item.get("name") and str(item.get("name")) in by_name
    ]
    if not allowed_names:
        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    run.intent = "action"
    run.status = "running"
    run.available = True
    run.degraded_reason = None
    if isinstance(run.blackboard, dict):
        run.blackboard["react_fallback"] = True
        xray = run.blackboard.get("xray")
        if isinstance(xray, dict):
            xray["plan_source"] = "react-fallback"

    tool_lines = [
        f"- {t['name']}[{t.get('safety', 'safe')}]: {str(t.get('description') or '').split('.', 1)[0][:48]} "
        f"({', '.join((t.get('parameters') or {}).get('properties', {}).keys())})"
        for t in menu
        if t.get("name") in by_name
    ]
    react_system = (
        "You are JARVIS ONE in bounded single-step ReAct mode. Output ONLY JSON:\n"
        '1) To run ONE tool: {"action":"tool","title":"...","tool":"<exact tool>","arguments":{...}}\n'
        '2) Only AFTER observing tool output: {"action":"done","final_answer":"..."}\n'
        "Available tools:\n" + "\n".join(tool_lines)
    )
    react_schema = {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": {"type": "string", "enum": ["tool", "done"]},
            "title": {"type": "string"},
            "tool": {"type": "string", "enum": allowed_names},
            "arguments": {"type": "object"},
            "final_answer": {"type": "string"},
        },
    }

    observations: list[str] = []
    proposed_final: str = ""
    self._record_trace(run, "react_fallback_start", max_turns=turn_limit, candidates=allowed_names)

    for turn in range(1, turn_limit + 1):
        obs_block = "\n".join(observations[-5:]) if observations else "(none yet — execute 1 tool first)"
        react_prompt = (
            f"Goal: {run.goal}\n"
            f"Turn {turn}/{turn_limit}.\n"
            f"Observed tool outputs:\n{obs_block}"
        )
        try:
            res = await asyncio.wait_for(
                generate_fn(
                    react_prompt,
                    system=react_system,
                    temperature=0.0,
                    max_tokens=512,
                    backend=backend,
                    json_schema=react_schema,
                    smart=True if backend is None else None,
                    task_hint="tool_calling" if backend is None else None,
                ),
                timeout=60.0,
            )
        except (asyncio.TimeoutError, ModelRouterError) as exc:
            run.errors.append(f"ReAct turn {turn} error: {exc}")
            break

        parsed = res.get("parsed")
        if parsed is None:
            try:
                parsed = json.loads(str(res.get("content") or "{}"))
            except json.JSONDecodeError as exc:
                observations.append(f"Turn {turn}: invalid JSON ({exc.msg}); emit valid JSON.")
                continue
        if not isinstance(parsed, Mapping):
            observations.append(f"Turn {turn}: non-object JSON; emit a JSON object.")
            continue

        action = str(parsed.get("action") or "").strip().lower()
        if not action:
            action = "tool" if parsed.get("tool") else ("done" if parsed.get("final_answer") else "")

        if action == "done":
            has_done_step = any(s.status == "done" for s in run.steps)
            if not has_done_step:
                observations.append(
                    f"Turn {turn}: no tool has completed yet; execute a valid tool before returning done."
                )
                continue
            missing_out = self._missing_requested_output_files(run)
            unverified_obs = self._unverified_action_only_observation(run)
            missing_code = self._missing_coding_verification(run)
            missing_tests = self._requested_tests_incomplete(run)
            if (missing_out or unverified_obs or missing_code or missing_tests) and turn < turn_limit:
                reasons = []
                if missing_out:
                    reasons.append("missing outputs: " + ", ".join(missing_out))
                if unverified_obs:
                    reasons.append("only observation completed")
                if missing_code:
                    reasons.append("missing source edit or passing test rerun")
                if missing_tests:
                    reasons.append("requested pytest tests not yet verified passing")
                observations.append(
                    f"Turn {turn}: observed output re-check failed ({'; '.join(reasons)}). Run next step."
                )
                continue
            proposed_final = str(parsed.get("final_answer") or "").strip()
            break

        if action != "tool":
            observations.append(f"Turn {turn}: unknown action {action!r}; use 'tool' or 'done'.")
            continue

        tool_name = str(parsed.get("tool") or "").strip().split("(", 1)[0].strip()
        if tool_name not in by_name or tool_name not in allowed_names:
            observations.append(f"Turn {turn}: tool {tool_name!r} is not in allowed catalog.")
            continue

        meta = by_name[tool_name]
        raw_args = parsed.get("arguments")
        args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        if tool_name == "system.shell" and not args.get("command") and not args.get("argv"):
            observations.append(f"Turn {turn}: system.shell requires 'command' or 'argv'.")
            continue

        step = WorklistStep(
            id=len(run.steps) + 1,
            title=str(parsed.get("title") or tool_name),
            tool=tool_name,
            arguments=args,
            safety=str(meta.get("safety") or "safe"),
        )

        forbidden = self._is_forbidden(run, step)
        if forbidden:
            step.status = "failed"
            step.error = forbidden
            run.steps.append(step)
            run.errors.append(forbidden)
            observations.append(f"Turn {turn} ({tool_name}): blocked by policy ({forbidden}).")
            await self._emit(
                "agent.step_done",
                {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
            )
            continue

        if self._needs_approval(run, step):
            step.status = "awaiting_approval"
            run.steps.append(step)
            run.status = "awaiting_approval"
            run.pending_step_id = step.id
            run.replied_at = datetime.now(timezone.utc).isoformat()
            self._record_trace(run, "awaiting_approval", step_id=step.id, tool=step.tool, title=step.title)
            await self._emit(
                "agent.awaiting_approval",
                {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
            )
            self._save_run(run)
            return run

        run.steps.append(step)
        step.status = "running"
        self._record_trace(
            run,
            "step_start",
            step_id=step.id,
            tool=step.tool,
            title=step.title,
            arguments=step.arguments,
        )
        await self._emit(
            "agent.step_start",
            {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
        )
        t0 = time.perf_counter()
        explicitly_approved = (
            step.id in run._approved_step_ids
            or (run.delete_only_approval and not self._is_delete_step(step))
            or (step.safety == "caution" and run.auto_approve_caution)
            or (step.safety == "dangerous" and run.approved_dangerous)
        )
        try:
            self._prepare_step_args(run, step)
            pre_err = self._verify_step_preconditions(step, by_name)
            if pre_err:
                result = {"ok": False, "reason": pre_err}
                failure = pre_err
            else:
                result = await self._invoke_step_with_timeout(
                    step.tool, step.arguments, approved=explicitly_approved, run=run, backend=backend
                )
                failure = self._verify_step_outcome(step, result)
        except Exception as exc:  # noqa: BLE001
            result = None
            failure = (
                f"TimeoutError: step exceeded {self._timeout_for_step(step.tool)}s"
                if isinstance(exc, asyncio.TimeoutError)
                else f"{type(exc).__name__}: {exc}"
            )

        step.result = result
        step.error = failure or None
        step.status = "failed" if failure else "done"
        step.duration_ms = (time.perf_counter() - t0) * 1000.0
        if failure:
            run.errors.append(f"Step {step.id} ({step.tool}): {failure}")
        self._record_blackboard(run, step)
        self._record_execution_audit(run, step)
        self._record_trace(
            run,
            "step_done" if step.status == "done" else "step_failed",
            step_id=step.id,
            tool=step.tool,
            duration_ms=round(step.duration_ms, 1),
            error=step.error,
        )
        await self._emit(
            "agent.step_done",
            {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
        )
        obs_summary = (
            f"FAILED: {step.error}"
            if step.status == "failed"
            else json.dumps(result, default=str)[:400]
        )
        observations.append(f"Turn {turn} ({step.tool} -> {step.status}): {obs_summary}")

    # Re-check observed tool outputs before finalizing
    missing_outputs = self._missing_requested_output_files(run)
    missing_action_evidence = self._unverified_action_only_observation(run)
    missing_coding_verification = self._missing_coding_verification(run)
    missing_test_evidence = self._requested_tests_incomplete(run)
    has_done = any(s.status == "done" for s in run.steps)
    incomplete = (
        not has_done
        or bool(missing_outputs)
        or missing_action_evidence
        or missing_coding_verification
        or missing_test_evidence
    )
    if missing_outputs:
        run.final_answer = (
            "I could not verify the requested output file(s): " + ", ".join(missing_outputs) + "."
        )
        run.errors.append(run.final_answer)
    elif missing_action_evidence:
        run.final_answer = (
            "Only observation steps completed. I could not verify that the requested action was carried out."
        )
        run.errors.append(run.final_answer)
    elif missing_test_evidence:
        run.final_answer = "I could not verify that all requested pytest tests passed."
        run.errors.append(run.final_answer)
    elif missing_coding_verification:
        run.final_answer = (
            "I could not verify the coding repair: the source edit or passing test rerun is missing."
        )
        run.errors.append(run.final_answer)
    elif not has_done:
        run.final_answer = "ReAct fallback terminated without completing any tool step."
        run.errors.append(run.final_answer)
    elif proposed_final:
        run.final_answer = proposed_final
    else:
        run.final_answer = await self._synthesize(run, backend=backend)

    run.replied_at = datetime.now(timezone.utc).isoformat()
    run.status = "failed" if incomplete else "completed"
    self._record_trace(
        run,
        "done",
        status=run.status,
        backend=run.backend_used,
        model=run.model_used,
        steps_done=sum(1 for s in run.steps if s.status == "done"),
        steps_failed=sum(1 for s in run.steps if s.status == "failed"),
    )
    if persist_memory:
        self._remember_run(run)
    await self._emit("agent.done", run.to_dict())
    self._save_run(run)
    return run
