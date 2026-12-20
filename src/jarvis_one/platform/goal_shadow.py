"""Read-only shadow comparison of legacy completion vs evidence-based verdicts.

The orchestrator still decides ``run.status`` and ``run.final_answer`` exactly
as before. This module only asks: *if the evidence-based verifier had been
authoritative, would it have agreed?* Disagreements are logged and counted so
the new router can be evaluated before it is allowed to change any output.

It performs no network I/O and only a single ``Path.exists`` probe for file
writes, mirroring the legacy post-check.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .contracts import Evidence, GoalSpec, RunState, Target, now_iso
from .verification import DEFAULT_REGISTRY, VerifierRegistry, VerifyContext

__all__ = [
    "ShadowComparison",
    "compare_run",
    "goals_and_evidence_from_run",
]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _observable_time(value: Any, reference: str) -> str:
    """Use the observer's timestamp when parseable, else the reference time."""
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return reference
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat()
    return reference


def _file_exists(path: str, *, fallback: bool) -> bool:
    """Only probe disk for absolute paths; legacy makes the same distinction."""
    candidate = Path(path)
    if not candidate.is_absolute():
        return fallback
    try:
        return candidate.exists()
    except OSError:
        return fallback


# --------------------------------------------------------------------------- #
# per-tool adapters: legacy result -> goal + evidence
# --------------------------------------------------------------------------- #

_Builder = Callable[
    [Any, str, Mapping[str, Any], Any, str, str],
    tuple[GoalSpec, list[Evidence]],
]


def _build_download_speed(
    step: Any, tool: str, args: Mapping[str, Any], result: Any, status: str, reference: str
) -> tuple[GoalSpec, list[Evidence]]:
    goal = GoalSpec(
        goal_id=f"g-{step.id}",
        intent="measure",
        action=tool,
        required_evidence=(
            "completed_measurement",
            "positive_value",
            "unit",
            "source",
            "observed_at",
        ),
        constraints={"quantity": "download_throughput"},
        timeout_seconds=90.0,
    )
    evidence: list[Evidence] = []
    if status == "done" and isinstance(result, Mapping) and result.get("ok") is True:
        source = str(result.get("source") or "").strip()
        measured_at = str(result.get("measured_at") or "").strip()
        value = result.get("download_mbps")
        if (
            source and measured_at
            and isinstance(value, (int, float)) and not isinstance(value, bool)
        ):
            evidence.append(
                Evidence(
                    capability=tool,
                    kind="completed_measurement",
                    value=value,
                    units="Mbps",
                    provenance=source,
                    observer=tool,
                    observed_at=_observable_time(measured_at, reference),
                )
            )
    return goal, evidence


def _build_close_app(
    step: Any, tool: str, args: Mapping[str, Any], result: Any, status: str, reference: str
) -> tuple[GoalSpec, list[Evidence]]:
    app = ""
    if isinstance(result, Mapping):
        app = str(result.get("app") or "").strip().lower()
    app = app or str(args.get("app") or "").strip().lower()
    target = Target(
        kind="application",
        stable_id=app or f"step-{step.id}",
        resolved_source="shadow_adapter",
    )
    goal = GoalSpec(
        goal_id=f"g-{step.id}",
        intent="mutate",
        action=tool,
        target=target,
        required_evidence=("target_identity", "target_gone"),
        timeout_seconds=60.0,
    )
    evidence: list[Evidence] = []
    if status == "done":
        evidence.append(
            Evidence(
                capability=tool,
                kind="target_identity",
                value=True,
                observer=tool,
                target=target,
                observed_at=reference,
            )
        )
        closed = (
            isinstance(result, Mapping)
            and result.get("closed") is True
            and bool(result.get("app"))
        )
        if closed:
            evidence.append(
                Evidence(
                    capability=tool,
                    kind="target_gone",
                    value=True,
                    observer=tool,
                    target=target,
                    observed_at=reference,
                )
            )
    return goal, evidence


def _build_file_write(
    step: Any, tool: str, args: Mapping[str, Any], result: Any, status: str, reference: str
) -> tuple[GoalSpec, list[Evidence]]:
    path = ""
    if isinstance(result, Mapping):
        path = str(result.get("path") or "").strip()
    path = path or str(args.get("path") or "").strip()

    digest = ""
    if isinstance(result, Mapping):
        digest = str(result.get("sha256") or result.get("content_digest") or "").strip()

    target = Target(
        kind="file",
        stable_id=path or f"step-{step.id}",
        resolved_source="shadow_adapter",
    )
    goal = GoalSpec(
        goal_id=f"g-{step.id}",
        intent="mutate",
        action=tool,
        target=target,
        required_evidence=("file_exists",),
        constraints={"sha256": digest} if digest else {},
        timeout_seconds=60.0,
    )
    evidence: list[Evidence] = []
    wrote = (
        status == "done" and isinstance(result, Mapping)
        and result.get("ok") is not False and bool(path)
    )
    if wrote:
        exists = _file_exists(path, fallback=True)
        evidence.append(
            Evidence(
                capability=tool,
                kind="file_exists",
                value=exists,
                observer=tool,
                target=target,
                observed_at=reference,
            )
        )
        if digest:
            evidence.append(
                Evidence(
                    capability=tool,
                    kind="content_digest",
                    value=digest,
                    observer=tool,
                    target=target,
                    observed_at=reference,
                )
            )
    return goal, evidence


def _build_file_read(
    step: Any, tool: str, args: Mapping[str, Any], result: Any, status: str, reference: str
) -> tuple[GoalSpec, list[Evidence]]:
    path = ""
    if isinstance(result, Mapping):
        path = str(result.get("path") or "").strip()
    path = path or str(args.get("path") or "").strip()

    target = Target(
        kind="file",
        stable_id=path or f"step-{step.id}",
        resolved_source="shadow_adapter",
    )
    goal = GoalSpec(
        goal_id=f"g-{step.id}",
        intent="observe",
        action=tool,
        target=target,
        required_evidence=("target_identity",),
        timeout_seconds=30.0,
    )
    evidence: list[Evidence] = []
    if status == "done" and isinstance(result, Mapping) and result.get("ok") is True:
        evidence.append(
            Evidence(
                capability=tool,
                kind="target_identity",
                value=True,
                observer=tool,
                target=target,
                observed_at=reference,
            )
        )
    return goal, evidence


def _build_open_app(
    step: Any, tool: str, args: Mapping[str, Any], result: Any, status: str, reference: str
) -> tuple[GoalSpec, list[Evidence]]:
    name = ""
    if isinstance(result, Mapping):
        name = str(result.get("app") or "").strip().lower()
    name = name or str(args.get("app") or "").strip().lower()
    target = Target(
        kind="application",
        stable_id=name or f"step-{step.id}",
        resolved_source="shadow_adapter",
    )
    goal = GoalSpec(
        goal_id=f"g-{step.id}",
        intent="observe",
        action=tool,
        target=target,
        required_evidence=("target_identity",),
        timeout_seconds=45.0,
    )
    evidence: list[Evidence] = []
    if status == "done" and isinstance(result, Mapping) and result.get("ok") is True:
        evidence.append(
            Evidence(
                capability=tool,
                kind="target_identity",
                value=True,
                observer=tool,
                target=target,
                observed_at=reference,
            )
        )
    return goal, evidence


def _build_package_uninstall(
    step: Any, tool: str, args: Mapping[str, Any], result: Any, status: str, reference: str
) -> tuple[GoalSpec, list[Evidence]]:
    query = str(args.get("query") or "").strip()
    pkg = result.get("package") if isinstance(result, Mapping) and isinstance(result.get("package"), Mapping) else {}
    target_id = str(pkg.get("id") or pkg.get("name") or query or f"step-{step.id}")
    target = Target(
        kind="software_package",
        stable_id=target_id,
        resolved_source="shadow_adapter",
    )
    goal = GoalSpec(
        goal_id=f"g-{step.id}",
        intent="mutate",
        action=tool,
        target=target,
        required_evidence=("target_gone",),
        timeout_seconds=180.0,
    )
    evidence: list[Evidence] = []
    if status == "done" and isinstance(result, Mapping):
        ver = result.get("verification") if isinstance(result.get("verification"), Mapping) else {}
        removed = result.get("removed") is True and str(ver.get("status") or result.get("status") or "") == "removed"
        if "verification" in result or result.get("status") in {"removed", "still_installed", "inconsistent_inventory"}:
            evidence.append(
                Evidence(
                    capability=tool,
                    kind="target_gone",
                    value=removed,
                    observer=",".join(ver.get("absent_in") or []) or tool,
                    target=target,
                    observed_at=reference,
                )
            )
    return goal, evidence


_BUILDERS: dict[str, _Builder] = {
    "system.download_speed": _build_download_speed,
    "system.close_app": _build_close_app,
    "system.file_write": _build_file_write,
    "system.file_read": _build_file_read,
    "system.open": _build_open_app,
    "system.package_uninstall": _build_package_uninstall,
}


# --------------------------------------------------------------------------- #
# projections
# --------------------------------------------------------------------------- #


def goals_and_evidence_from_run(
    run: Any, *, now: str | None = None
) -> tuple[list[GoalSpec], list[Evidence], list[str]]:
    """Project a legacy ``WorklistRun`` into the typed goal/evidence model.

    Steps that have not reached a terminal state are ignored. Tools without an
    adapter are reported in the third return value rather than being treated as
    passed or failed.
    """
    reference = now or now_iso()
    goals: list[GoalSpec] = []
    evidence: list[Evidence] = []
    unmodeled: list[str] = []

    for step in getattr(run, "steps", ()) or ():
        tool = str(getattr(step, "tool", "") or "")
        status = str(getattr(step, "status", "") or "")
        if status in ("pending", "running", "awaiting_approval", "skipped"):
            continue
        builder = _BUILDERS.get(tool)
        if builder is None:
            if tool:
                unmodeled.append(tool)
            continue
        args = dict(getattr(step, "arguments", {}) or {})
        result = getattr(step, "result", None)
        goal, step_evidence = builder(step, tool, args, result, status, reference)
        goals.append(goal)
        evidence.extend(step_evidence)

    return goals, evidence, unmodeled


# --------------------------------------------------------------------------- #
# comparison
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ShadowComparison:
    """What the evidence-based verifier would have said about a finished run."""

    run_id: str
    legacy_status: str
    legacy_success: bool
    shadow_status: str | None = None
    shadow_success: bool | None = None
    kind: str = "no_coverage"
    unmodeled_tools: tuple[str, ...] = ()
    goal_results: tuple[dict[str, Any], ...] = ()
    explanation: str = ""

    @property
    def is_disagreement(self) -> bool:
        return self.kind.startswith("disagreement_")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "legacy_status": self.legacy_status,
            "legacy_success": self.legacy_success,
            "shadow_status": self.shadow_status,
            "shadow_success": self.shadow_success,
            "kind": self.kind,
            "is_disagreement": self.is_disagreement,
            "unmodeled_tools": list(self.unmodeled_tools),
            "goal_results": list(self.goal_results),
            "explanation": self.explanation,
        }


def compare_run(
    run: Any,
    *,
    registry: VerifierRegistry | None = None,
    now: str | None = None,
) -> ShadowComparison:
    """Compare legacy completion with the evidence-based aggregate."""
    active = registry or DEFAULT_REGISTRY
    legacy_status = str(getattr(run, "status", "") or "")
    legacy_success = legacy_status == "completed"
    run_id = str(getattr(run, "run_id", "") or "")

    goals, evidence, unmodeled = goals_and_evidence_from_run(run, now=now)
    unmodeled_tools = tuple(sorted(set(unmodeled)))

    if not goals:
        return ShadowComparison(
            run_id=run_id,
            legacy_status=legacy_status,
            legacy_success=legacy_success,
            kind="no_coverage",
            unmodeled_tools=unmodeled_tools,
            explanation=(
                "no modelled goals"
                + (
                    f"; unmodelled tools: {', '.join(unmodeled_tools)}"
                    if unmodeled_tools
                    else ""
                )
            ),
        )

    context = VerifyContext(now=now or now_iso())
    results = active.verify_all(goals, evidence, context)

    # If any goal has no verifier registered, treat the whole comparison as
    # "no_coverage" rather than a disagreement - the registry simply doesn't
    # have an entry for that tool yet, and we must not manufacture a false
    # verdict of success or failure.
    missing_verifiers = [
        result.reason for result in results
        if not result.ok and result.reason.startswith("no_verifier:")
    ]
    if missing_verifiers:
        return ShadowComparison(
            run_id=run_id,
            legacy_status=legacy_status,
            legacy_success=legacy_success,
            shadow_status=None,
            shadow_success=None,
            kind="no_coverage",
            unmodeled_tools=unmodeled_tools,
            goal_results=tuple(result.to_dict() for result in results),
            explanation="missing verifiers: " + ", ".join(missing_verifiers),
        )

    aggregate = active.aggregate(run_id, goals, results)
    shadow_success = aggregate.status is RunState.COMPLETED

    if shadow_success == legacy_success:
        kind = "agree_success" if legacy_success else "agree_failure"
    elif legacy_success:
        kind = "disagreement_false_success"
    else:
        kind = "disagreement_false_failure"

    return ShadowComparison(
        run_id=run_id,
        legacy_status=legacy_status,
        legacy_success=legacy_success,
        shadow_status=aggregate.status.value,
        shadow_success=shadow_success,
        kind=kind,
        unmodeled_tools=unmodeled_tools,
        goal_results=tuple(result.to_dict() for result in results),
        explanation=aggregate.explanation,
    )
