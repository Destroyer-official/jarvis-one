"""Dynamic run context, public milestone tracing, goal derivation, and workspace updates."""

from __future__ import annotations

import logging
import time
from typing import Any, Mapping, Optional, Sequence

from ..dynamic.contracts import (
    EntityRef,
    GoalMode,
    GoalSpec,
    Outcome,
    OutcomeState,
    RunContext,
)
from ..dynamic.evidence import format_outcome_response
from ..dynamic.runtime import parse_goal_dicts
from ..dynamic.trace import MILESTONE_STAGES, TraceMismatchError
from .goal_classifiers import _software_request
from .models import WorklistRun, WorklistStep
from .prompts_and_schemas import _CLOSE_APP

logger = logging.getLogger("jarvis_one.platform.orchestrator")


def run_context(self, run: WorklistRun) -> Optional[RunContext]:
    data = run.run_context if isinstance(run.run_context, Mapping) else {}
    if not data:
        return None
    try:
        return RunContext.model_validate(dict(data))
    except Exception:  # noqa: BLE001
        return None

def refresh_run_deadline(self, run: WorklistRun) -> None:
    ctx = self._run_context(run)
    if ctx is None:
        return
    try:
        updated = ctx.model_copy(update={"created_at": time.time()})
        run.run_context = updated.model_dump(mode="json")
    except Exception:  # noqa: BLE001
        pass

def ensure_public_trace(self, run: WorklistRun):
    recorder = self._public_traces.get(run.run_id)
    if recorder is not None:
        return recorder
    from ..dynamic.trace import TraceRecorder

    ctx = self._run_context(run)
    message_id = ctx.source_message_id if ctx is not None else None
    recorder = TraceRecorder(
        run_id=run.run_id,
        session_id=run.session_id,
        message_id=message_id,
    )
    if run.public_events:
        recorder.restore(run.public_events)
    self._public_traces[run.run_id] = recorder
    return recorder

def publish_public_event(
    self,
    run: WorklistRun,
    stage: str,
    detail: str,
    *,
    evidence_refs: Sequence[str] = (),
    persist: Optional[bool] = None,
    **data: Any,
):
    try:
        recorder = self._ensure_public_trace(run)
        event = recorder.publish(
            stage,
            detail,
            evidence_refs=evidence_refs,
            **data,
        )
        run.public_events = recorder.to_dicts()[-200:]
        if persist is True or (persist is None and stage in MILESTONE_STAGES):
            self._save_run(run)
        return event
    except Exception as exc:  # noqa: BLE001
        logger.debug("public trace publish failed: %s", exc)
        return None

async def emit_public_event(
    self,
    run: WorklistRun,
    stage: str,
    detail: str,
    *,
    evidence_refs: Sequence[str] = (),
    persist: Optional[bool] = None,
    **data: Any,
) -> None:
    event = self._publish_public_event(
        run,
        stage,
        detail,
        evidence_refs=evidence_refs,
        persist=persist,
        **data,
    )
    if event is not None:
        await self._emit("agent.public_event", event.to_dict())

def public_trace(
    self,
    run_id: str,
    *,
    after_seq: int = 0,
    session_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Return replayable public trace events for one run after a cursor."""
    run = self.get_run(run_id)
    if run is None:
        return None
    if session_id and str(session_id) != str(run.session_id):
        raise TraceMismatchError("session_id does not match the run session")
    recorder = self._ensure_public_trace(run)
    snapshot = recorder.snapshot(after_seq=max(0, int(after_seq or 0)))
    events = snapshot.get("events") or []
    snapshot["next_cursor"] = events[-1]["sequence"] if events else max(0, int(after_seq or 0))
    snapshot["run_status"] = run.status
    snapshot["status"] = run.status
    return snapshot

def workspace_for_run(self, run: WorklistRun):
    dynamic = getattr(self, "dynamic", None)
    if dynamic is None or dynamic.settings.conversation_mode == "off":
        return None
    try:
        return dynamic.workspace("owner", run.session_id)
    except Exception:  # noqa: BLE001
        return None

def derive_goals_for_run(
    self,
    goal: str,
    steps: Sequence[WorklistStep],
) -> list[GoalSpec]:
    """Server-attested strict goals for the core read/window/measurement families."""
    text = str(goal or "")
    software = _software_request(text)
    if software:
        name = str(software["name"]).strip()
        remove = bool(software["remove"])
        return [
            GoalSpec(
                goal_id="g1",
                source_text=text[:2000],
                mode=GoalMode.ACT if remove else GoalMode.OBSERVE,
                subject_class="software_package",
                subject=EntityRef(
                    kind="software_package",
                    display_name=name,
                    canonical_id=name,
                    source="user",
                ),
                desired_relation="installation_state",
                desired_value="absent" if remove else "present",
                required_evidence=["installed_app_inventory"],
                freshness_seconds=300.0,
                origin="legacy",
            )
        ]
    close_step = next((s for s in steps if s.tool == "system.close_app"), None)
    app = ""
    if close_step is not None:
        app = str((close_step.arguments or {}).get("app") or "").strip()
    if not app:
        match = _CLOSE_APP.fullmatch(" ".join(text.split()).rstrip("?.!"))
        if match:
            app = str(match["app"] or "").strip()
    if app and app.casefold() not in {"it", "this", "that", "all", "the", "my", "browser", "window", "app"}:
        return [
            GoalSpec(
                goal_id="g1",
                source_text=text[:2000],
                mode=GoalMode.ACT,
                subject_class="application_window",
                subject=EntityRef(
                    kind="application_window",
                    display_name=app,
                    canonical_id=app,
                    source="user",
                ),
                desired_relation="window_state",
                desired_value="closed",
                required_evidence=["window_absent"],
                freshness_seconds=300.0,
                origin="legacy",
            )
        ]
    if any(s.tool == "system.download_speed" for s in steps):
        return [
            GoalSpec(
                goal_id="g1",
                source_text=text[:2000],
                mode=GoalMode.OBSERVE,
                subject_class="network_measurement",
                subject=EntityRef(
                    kind="network_measurement",
                    display_name="download speed",
                    canonical_id="download_speed",
                    source="user",
                ),
                desired_relation="download_speed",
                desired_value="measured",
                required_evidence=["download_measurement"],
                freshness_seconds=300.0,
                origin="legacy",
            )
        ]
    return []

def apply_planner_assist(
    self,
    goal: str,
    steps: list[WorklistStep],
    goals: Sequence[GoalSpec],
    *,
    forbidden_tools: Sequence[str] = (),
    forbidden_prefixes: Sequence[str] = (),
    forbid_dangerous: bool = False,
) -> list[WorklistStep]:
    """Append safe read-only observers for required evidence the plan lacks (D08)."""
    dynamic = getattr(self, "dynamic", None)
    if dynamic is None or dynamic.settings.planner_mode != "assist" or not goals:
        return steps
    try:
        eligible = [
            str(item.get("name"))
            for item in self.catalog()
            if item.get("name")
            and self._is_tool_permitted(
                item,
                forbidden_tools=forbidden_tools,
                forbidden_prefixes=forbidden_prefixes,
                forbid_dangerous=forbid_dangerous,
            )
        ]
        remaining = max(0, min(2, 8 - len(steps)))
        if remaining <= 0:
            return steps
        added, _gaps = dynamic.planner.append_missing_evidence_steps(
            goals,
            planned_tools=[s.tool for s in steps],
            eligible=eligible,
            forbidden=list(forbidden_tools),
            forbid_dangerous=forbid_dangerous,
            max_new=remaining,
            next_step_id=len(steps) + 1,
        )
        next_id = max((s.id for s in steps), default=0) + 1
        for plan_step in added:
            rec = dynamic.registry.get(plan_step.capability_id)
            if rec is None:
                continue
            if getattr(rec.spec.effect_class, "value", "") != "observe":
                continue
            if rec.safety != "safe":
                continue
            if any(s.tool == rec.capability_id for s in steps):
                continue
            args = dict(plan_step.argument_bindings or {})
            if rec.capability_id == "system.apps_installed" and not str(args.get("query") or "").strip():
                args["query"] = str(goal or "").strip()[:200]
            steps.append(
                WorklistStep(
                    id=next_id,
                    title=f"Verify required evidence with {rec.capability_id}",
                    tool=rec.capability_id,
                    arguments=args,
                    safety=rec.safety,
                )
            )
            next_id += 1
    except Exception as exc:  # noqa: BLE001
        logger.debug("dynamic planner assist failed: %s", exc)
    return steps

def record_workspace_outcomes(
    self,
    run: WorklistRun,
    goals: Sequence[GoalSpec],
    evaluation: Any,
) -> None:
    dynamic = getattr(self, "dynamic", None)
    if dynamic is None or dynamic.settings.conversation_mode == "off" or evaluation is None:
        return
    try:
        workspace = dynamic.workspace("owner", run.session_id)
        for goal in goals:
            outcome = evaluation.outcome_for(goal.goal_id) if hasattr(evaluation, "outcome_for") else None
            if outcome is None:
                continue
            workspace.record_outcome(
                goal,
                outcome,
                goal_text=run.goal,
                run_id=run.run_id,
            )
        dynamic.save_workspace(workspace)
        setattr(run, "_workspace_outcomes_recorded", True)
    except Exception as exc:  # noqa: BLE001
        logger.debug("workspace outcome persistence failed: %s", exc)

def finalize_dynamic_run(
    self,
    run: WorklistRun,
    *,
    preserve_answer: bool = False,
    waiting: bool = False,
    cancelled: bool = False,
) -> Any:
    dynamic = getattr(self, "dynamic", None)
    if dynamic is None or dynamic.settings.evidence_mode == "off":
        return None
    try:
        goals = parse_goal_dicts(run.goals)
        if not goals:
            return None
        ctx = self._run_context(run)
        evaluation = dynamic.evaluate(
            goals,
            run.observations,
            step_records=run.steps,
            ctx=ctx,
            eligible=None,
            forbidden=list(run.forbidden_tools) + list(run.forbidden_prefixes),
            forbid_dangerous=bool(run.forbid_dangerous),
            cancelled=bool(cancelled),
            waiting=bool(waiting),
            intent=run.intent,
        )
        run.outcomes = [o.model_dump(mode="json") for o in evaluation.outcomes]
        if dynamic.settings.evidence_mode == "enforce" and evaluation.strict_goal_count > 0:
            ok_states = {OutcomeState.VERIFIED, OutcomeState.ALREADY_SATISFIED}
            if evaluation.overall not in ok_states and run.status == "completed":
                run.status = "failed"
                if preserve_answer:
                    if run.final_answer and run.final_answer not in run.errors:
                        run.errors.append(run.final_answer)
                else:
                    text = str(evaluation.response_text or format_outcome_response(evaluation)).strip()
                    if text:
                        run.final_answer = text
                    if run.final_answer and run.final_answer not in run.errors:
                        run.errors.append(run.final_answer)
        self._record_workspace_outcomes(run, goals, evaluation)
        return evaluation
    except Exception as exc:  # noqa: BLE001
        logger.debug("dynamic evidence evaluation failed: %s", exc)
        return None

def update_workspace_from_run(self, run: WorklistRun, *, record_assistant: bool = True) -> None:
    dynamic = getattr(self, "dynamic", None)
    if dynamic is None or dynamic.settings.conversation_mode == "off":
        return
    try:
        workspace = dynamic.workspace("owner", run.session_id)
        if not getattr(run, "_workspace_outcomes_recorded", False) and run.outcomes:
            for goal in parse_goal_dicts(run.goals):
                outcome_row = next(
                    (o for o in run.outcomes if str(o.get("goal_id")) == goal.goal_id),
                    None,
                )
                if outcome_row is None:
                    continue
                try:
                    workspace.record_outcome(
                        goal,
                        Outcome.model_validate(dict(outcome_row)),
                        goal_text=run.goal,
                        run_id=run.run_id,
                    )
                except Exception:  # noqa: BLE001
                    continue
            setattr(run, "_workspace_outcomes_recorded", True)
        if record_assistant and run.final_answer and not getattr(run, "_workspace_assistant_recorded", False):
            workspace.record_assistant_turn(run.final_answer)
            setattr(run, "_workspace_assistant_recorded", True)
        dynamic.save_workspace(workspace)
    except Exception as exc:  # noqa: BLE001
        logger.debug("workspace update failed: %s", exc)
