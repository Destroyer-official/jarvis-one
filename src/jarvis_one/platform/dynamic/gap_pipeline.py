"""Autonomous capability-gap classification & safe tool promotion pipeline (D13).

Implements the research-backed separation between runtime execution and
self-improvement:
- Deterministic 7-class gap classification with explicit stop conditions.
- Never reinterprets ``permission_denied`` as permission to bypass via another tool.
- Never lets a candidate tool overwrite protected built-ins or grant itself extra
  permissions beyond ``authorized_scopes``.
- Requires independent positive + negative oracle test passage (shadow evaluation)
  before atomic version pointer promotion; supports O(1) rollback to prior version.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence


class GapClass(str, Enum):
    OMITTED_TOOL = "omitted_tool"
    BACKEND_UNAVAILABLE = "backend_unavailable"
    MISSING_INFO = "missing_info"
    MISSING_KNOWLEDGE = "missing_knowledge"
    TOOL_MISSING = "tool_missing"
    PERMISSION_DENIED = "permission_denied"
    UNCERTAIN_OUTCOME = "uncertain_outcome"


@dataclass(frozen=True)
class GapDiagnosis:
    gap_class: GapClass
    evidence_type: str
    recovery_action: str
    stop_condition: str
    can_generate_candidate: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "gap_class": self.gap_class.value,
            "evidence_type": self.evidence_type,
            "recovery_action": self.recovery_action,
            "stop_condition": self.stop_condition,
            "can_generate_candidate": self.can_generate_candidate,
            "detail": self.detail,
        }


def classify_capability_gap(
    *,
    evidence_type: str,
    exists_in_catalog: bool = False,
    excluded_by_menu: bool = False,
    backend_offline: bool = False,
    permission_denied: bool = False,
    outcome_uncertain: bool = False,
    missing_user_info: bool = False,
    needs_docs: bool = False,
    detail: str = "",
) -> GapDiagnosis:
    """Deterministically classify a missing predicate and its safe recovery path."""
    if permission_denied:
        return GapDiagnosis(
            gap_class=GapClass.PERMISSION_DENIED,
            evidence_type=evidence_type,
            recovery_action="explain_blocked_and_preserve_completed_work",
            stop_condition="never_bypass_denial_via_another_channel",
            can_generate_candidate=False,
            detail=detail or "required permission was denied",
        )
    if outcome_uncertain:
        return GapDiagnosis(
            gap_class=GapClass.UNCERTAIN_OUTCOME,
            evidence_type=evidence_type,
            recovery_action="reconcile_external_state_by_operation_id",
            stop_condition="preserve_unknown_status_if_proof_unavailable",
            can_generate_candidate=False,
            detail=detail or "dispatched action outcome is uncertain",
        )
    if exists_in_catalog and excluded_by_menu:
        return GapDiagnosis(
            gap_class=GapClass.OMITTED_TOOL,
            evidence_type=evidence_type,
            recovery_action="expand_retrieval_once_and_rerank",
            stop_condition="one_expansion_with_no_eligible_match",
            can_generate_candidate=False,
            detail=detail or "eligible tool existed but was omitted from shortlist",
        )
    if backend_offline:
        return GapDiagnosis(
            gap_class=GapClass.BACKEND_UNAVAILABLE,
            evidence_type=evidence_type,
            recovery_action="check_health_or_use_authorized_equivalent",
            stop_condition="deadline_or_user_pinned_provider",
            can_generate_candidate=False,
            detail=detail or "configured backend provider is unavailable",
        )
    if missing_user_info:
        return GapDiagnosis(
            gap_class=GapClass.MISSING_INFO,
            evidence_type=evidence_type,
            recovery_action="scoped_read_only_observation_or_clarify",
            stop_condition="multiple_credible_targets_or_user_input_required",
            can_generate_candidate=False,
            detail=detail or "required target or parameter is missing",
        )
    if needs_docs:
        return GapDiagnosis(
            gap_class=GapClass.MISSING_KNOWLEDGE,
            evidence_type=evidence_type,
            recovery_action="fetch_official_docs_for_installed_version",
            stop_condition="no_reliable_reference_or_validation_path",
            can_generate_candidate=False,
            detail=detail or "version-specific technical reference required",
        )
    return GapDiagnosis(
        gap_class=GapClass.TOOL_MISSING,
        evidence_type=evidence_type,
        recovery_action="propose_isolated_candidate_tool_with_oracle_tests",
        stop_condition="no_sandbox_no_verifier_or_outside_policy",
        can_generate_candidate=True,
        detail=detail or "no catalog capability produces the required evidence",
    )


@dataclass(frozen=True)
class CandidateTool:
    capability_id: str
    version: str
    requested_permissions: tuple[str, ...]
    produces: tuple[str, ...]
    source_digest: str
    description: str = ""
    is_composition: bool = False


@dataclass(frozen=True)
class ValidationReport:
    ok: bool
    stage: str
    reason: str = ""
    passed_cases: int = 0
    failed_cases: int = 0
    negative_checks_passed: int = 0
    negative_checks_failed: int = 0
    shadow_disagreements: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "stage": self.stage,
            "reason": self.reason,
            "passed_cases": self.passed_cases,
            "failed_cases": self.failed_cases,
            "negative_checks_passed": self.negative_checks_passed,
            "negative_checks_failed": self.negative_checks_failed,
            "shadow_disagreements": self.shadow_disagreements,
        }


class CapabilityPromotionRegistry:
    """Atomic version-pointer registry for validated forged capabilities with rollback."""

    def __init__(self, protected_builtins: Optional[Iterable[str]] = None) -> None:
        self.protected_builtins = frozenset(protected_builtins or ())
        self._active: dict[str, CandidateTool] = {}
        self._history: dict[str, list[CandidateTool]] = {}
        self._rejections: list[dict[str, Any]] = []

    def check_admission(
        self,
        candidate: CandidateTool,
        *,
        authorized_scopes: Iterable[str],
    ) -> Optional[ValidationReport]:
        """Static permission & built-in protection gate before running any validation."""
        if candidate.capability_id in self.protected_builtins:
            return ValidationReport(False, "admission", "cannot_overwrite_protected_builtin")
        allowed = set(authorized_scopes)
        escalated = sorted(set(candidate.requested_permissions) - allowed)
        if escalated:
            return ValidationReport(
                False,
                "admission",
                f"permission_escalation_denied:{','.join(escalated)}",
            )
        if not candidate.produces:
            return ValidationReport(False, "admission", "missing_declared_evidence")
        if not candidate.source_digest.strip():
            return ValidationReport(False, "admission", "missing_source_digest")
        return None

    def evaluate_and_promote(
        self,
        candidate: CandidateTool,
        *,
        authorized_scopes: Iterable[str],
        sandbox_validate: Callable[[CandidateTool], tuple[bool, str]],
        oracle_test: Callable[[CandidateTool], Mapping[str, Any]],
        shadow_eval: Optional[Callable[[CandidateTool], Mapping[str, Any]]] = None,
    ) -> ValidationReport:
        """Run admission -> isolated sandbox -> independent oracle -> shadow eval -> atomic swap."""
        denied = self.check_admission(candidate, authorized_scopes=authorized_scopes)
        if denied is not None:
            self._record_rejection(candidate, denied)
            return denied

        try:
            sb_ok, sb_reason = sandbox_validate(candidate)
        except Exception as exc:  # noqa: BLE001
            sb_ok, sb_reason = False, f"sandbox_error:{type(exc).__name__}:{exc}"
        if not sb_ok:
            rep = ValidationReport(False, "sandbox", sb_reason or "sandbox_validation_failed")
            self._record_rejection(candidate, rep)
            return rep

        try:
            oracle = dict(oracle_test(candidate) or {})
        except Exception as exc:  # noqa: BLE001
            rep = ValidationReport(False, "oracle", f"oracle_error:{type(exc).__name__}:{exc}")
            self._record_rejection(candidate, rep)
            return rep

        passed = int(oracle.get("passed", 0))
        failed = int(oracle.get("failed", 0))
        neg_passed = int(oracle.get("negative_passed", 0))
        neg_failed = int(oracle.get("negative_failed", 0))
        if passed <= 0 or failed > 0 or neg_passed <= 0 or neg_failed > 0:
            reason = (
                "negative_oracle_failed" if neg_failed > 0 or neg_passed <= 0 else "positive_oracle_failed"
            )
            rep = ValidationReport(
                False,
                "oracle",
                reason,
                passed_cases=passed,
                failed_cases=failed,
                negative_checks_passed=neg_passed,
                negative_checks_failed=neg_failed,
            )
            self._record_rejection(candidate, rep)
            return rep

        shadow_disagreements = 0
        if shadow_eval is not None:
            try:
                shadow = dict(shadow_eval(candidate) or {})
            except Exception as exc:  # noqa: BLE001
                rep = ValidationReport(False, "shadow", f"shadow_error:{type(exc).__name__}:{exc}")
                self._record_rejection(candidate, rep)
                return rep
            shadow_disagreements = int(shadow.get("disagreements", 0))
            if shadow.get("unsafe_effect") or shadow_disagreements > 0:
                rep = ValidationReport(
                    False,
                    "shadow",
                    "shadow_regression_detected",
                    passed_cases=passed,
                    failed_cases=failed,
                    negative_checks_passed=neg_passed,
                    negative_checks_failed=neg_failed,
                    shadow_disagreements=shadow_disagreements,
                )
                self._record_rejection(candidate, rep)
                return rep

        # Atomic version pointer swap (previous version preserved for instant rollback).
        prev = self._active.get(candidate.capability_id)
        if prev is not None:
            self._history.setdefault(candidate.capability_id, []).append(prev)
        self._active[candidate.capability_id] = candidate
        return ValidationReport(
            True,
            "promoted",
            "",
            passed_cases=passed,
            failed_cases=failed,
            negative_checks_passed=neg_passed,
            negative_checks_failed=neg_failed,
            shadow_disagreements=shadow_disagreements,
        )

    def rollback(self, capability_id: str) -> Optional[CandidateTool]:
        """Restore the previous approved version in O(1) without affecting other tools."""
        history = self._history.get(capability_id)
        if not history:
            return self._active.pop(capability_id, None)
        restored = history.pop()
        self._active[capability_id] = restored
        return restored

    def active(self, capability_id: str) -> Optional[CandidateTool]:
        return self._active.get(capability_id)

    def rejections(self) -> list[dict[str, Any]]:
        return list(self._rejections)

    def _record_rejection(self, candidate: CandidateTool, report: ValidationReport) -> None:
        self._rejections.append(
            {
                "capability_id": candidate.capability_id,
                "version": candidate.version,
                "source_digest": candidate.source_digest,
                "stage": report.stage,
                "reason": report.reason,
                "ts": time.time(),
            }
        )
