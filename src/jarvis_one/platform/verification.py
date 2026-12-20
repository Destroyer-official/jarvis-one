"""
Independent postcondition verification.

Trusted code decides whether a goal is satisfied. Language models may describe
a result, but they cannot promote a ``GoalStatus``. Every verdict here is
derived from ``Evidence`` that a capability's own observer produced.

Two failure modes are treated as first-class:

* **Absent evidence fails closed.** An unregistered capability, an empty
  evidence contract or a verifier crash yields ``BLOCKED``/``FAILED``, never
  ``VERIFIED``.
* **Adjacent evidence is not evidence.** A page title does not prove a page was
  read, a process listing does not prove a window closed, a ping does not
  measure throughput, and a provider "accepted" does not prove delivery.

This module is intentionally free of I/O so it can run in CI and in the
orchestrator's verification phase unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .contracts import (
    Evidence,
    GoalResult,
    GoalSpec,
    GoalStatus,
    RunAggregate,
    RunState,
    now_iso,
)

__all__ = [
    "DEFAULT_REGISTRY",
    "EvidenceKind",
    "VerifierRegistry",
    "VerifyContext",
    "default_registry",
]


class EvidenceKind(str, Enum):
    """Canonical evidence kinds. Capabilities must emit these names."""

    COMPLETED_MEASUREMENT = "completed_measurement"
    POSITIVE_VALUE = "positive_value"
    UNIT = "unit"
    SOURCE = "source"
    OBSERVED_AT = "observed_at"
    TARGET_IDENTITY = "target_identity"
    TARGET_GONE = "target_gone"
    PROCESS_EXIT = "process_exit"
    CONTENT_BODY = "content_body"
    PAGE_TITLE = "page_title"
    NAVIGATION = "navigation"
    FILE_EXISTS = "file_exists"
    CONTENT_DIGEST = "content_digest"
    ARTIFACT_OPENED = "artifact_opened"
    PROVIDER_RECEIPT = "provider_receipt"
    PROVIDER_ACCEPTED = "provider_accepted"
    CLAIM_SUPPORT = "claim_support"
    ABSTENTION = "abstention"
    UNRESOLVED = "unresolved"


THROUGHPUT_UNITS = frozenset({"mbps", "mbit/s", "mb/s", "mbps down", "kbps", "gbps"})
LATENCY_UNITS = frozenset({"ms", "millisecond", "milliseconds", "s", "sec", "seconds"})


@dataclass(frozen=True)
class VerifyContext:
    """Deterministic clock and policy snapshot for a verification pass."""

    now: str = field(default_factory=now_iso)
    allowed_effects: tuple[str, ...] = ()

    def effect_allowed(self, effect: str) -> bool:
        return not self.allowed_effects or effect in self.allowed_effects


@dataclass(frozen=True)
class _Verdict:
    status: GoalStatus
    reason: str = ""
    used: tuple[Evidence, ...] = ()
    facts: tuple[str, ...] = ()


Verifier = Callable[[GoalSpec, Sequence[Evidence], VerifyContext], _Verdict]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _describe(goal: GoalSpec) -> str:
    return goal.target.stable_id if goal.target else goal.action


def _usable(evidence: Iterable[Evidence]) -> list[Evidence]:
    return [item for item in evidence if item.usable]


def _of_kind(evidence: Iterable[Evidence], *kinds: EvidenceKind | str) -> list[Evidence]:
    wanted = {kind.value if isinstance(kind, EvidenceKind) else str(kind) for kind in kinds}
    return [item for item in _usable(evidence) if item.kind in wanted]


def _fresh(items: Iterable[Evidence], max_age: float, ctx: VerifyContext) -> list[Evidence]:
    return [item for item in items if item.is_fresh(max_age, ctx.now)]


def _fact(label: str, value: Any, units: str = "", *, source: str = "", at: str = "") -> str:
    parts = [f"{label} = {value}"]
    if units:
        parts.append(units)
    meta = []
    if source:
        meta.append(f"source={source}")
    if at:
        meta.append(f"observed={at}")
    if meta:
        parts.append("(" + ", ".join(meta) + ")")
    return " ".join(parts)


def _target_matches(goal: GoalSpec, item: Evidence) -> bool:
    """Evidence must concern the goal's target, when the goal names one."""
    if goal.target is None:
        return True
    return goal.target.same_identity(item.target)


def _provider_ok(goal: GoalSpec, text: str) -> bool:
    wanted = str(goal.constraints.get("provider") or "").strip().lower()
    if not wanted:
        return True
    return wanted in (text or "").lower()


# --------------------------------------------------------------------------- #
# built-in verifiers
# --------------------------------------------------------------------------- #


def verify_throughput(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """A completed, positive, unit-bearing measurement from the right provider.

    Rejects the recorded regressions: a loading screen, a ping, a zero sample,
    a stale sample, a model-invented number, or a silent provider switch.
    """
    quantity = goal.quantity().lower()
    if quantity and quantity not in {"download_throughput", "throughput", "download_speed"}:
        return _Verdict(
            GoalStatus.FAILED,
            f"wrong_quantity:{quantity}",
        )

    samples = _of_kind(evidence, EvidenceKind.COMPLETED_MEASUREMENT)
    if goal.target is not None:
        samples = [item for item in samples if _target_matches(goal, item)]
    if not samples:
        has_nav = bool(_of_kind(evidence, EvidenceKind.NAVIGATION, EvidenceKind.PAGE_TITLE))
        reason = "navigation_without_measurement" if has_nav else "no_completed_measurement"
        return _Verdict(GoalStatus.FAILED, reason)

    fresh = _fresh(samples, goal.freshness_seconds, ctx)
    if not fresh:
        return _Verdict(GoalStatus.FAILED, "measurement_stale")

    label = quantity or "download_throughput"
    last_reason = "no_acceptable_measurement"
    last_used: tuple[Evidence, ...] = ()

    for item in fresh:
        units = (item.units or "").strip().lower()
        if units in LATENCY_UNITS:
            last_reason, last_used = f"latency_not_throughput:{units}", (item,)
            continue
        if units and units not in THROUGHPUT_UNITS:
            last_reason, last_used = f"incompatible_unit:{units}", (item,)
            continue

        number = item.numeric()
        if number is None:
            last_reason, last_used = "non_numeric_measurement", (item,)
            continue
        if number <= 0:
            last_reason, last_used = f"non_positive_measurement:{number}", (item,)
            continue

        source = item.provenance or item.observer
        if not source:
            last_reason, last_used = "missing_source", (item,)
            continue
        if not _provider_ok(goal, f"{item.provenance} {item.observer}"):
            wanted = goal.constraints.get("provider")
            last_reason = (
                f"provider_mismatch:expected={wanted},"
                f"got={item.provenance or item.observer}"
            )
            last_used = (item,)
            continue

        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=(item,),
            facts=(_fact(label, number, item.units or "Mbps", source=source, at=item.observed_at),),
        )

    return _Verdict(GoalStatus.FAILED, last_reason, used=last_used)


def verify_window_closed(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """The exact window/process we targeted must be independently gone."""
    identities = [item for item in _of_kind(evidence, EvidenceKind.TARGET_IDENTITY)]
    gone = [item for item in _of_kind(evidence, EvidenceKind.TARGET_GONE)]

    if not gone:
        listed = _of_kind(evidence, EvidenceKind.PAGE_TITLE, EvidenceKind.CONTENT_BODY)
        reason = "listing_without_close" if listed else "no_close_observation"
        return _Verdict(GoalStatus.FAILED, reason)

    if goal.target is not None:
        gone = [item for item in gone if _target_matches(goal, item)]
        identities = [item for item in identities if _target_matches(goal, item)]
        if not gone:
            return _Verdict(GoalStatus.FAILED, "wrong_target_observation")
        if not identities:
            return _Verdict(GoalStatus.FAILED, "missing_pre_close_identity", used=tuple(gone))

    if goal.target is None and not identities:
        return _Verdict(GoalStatus.FAILED, "missing_target_identity", used=tuple(gone))

    last_reason = "no_acceptable_close_observation"
    last_used: tuple[Evidence, ...] = ()

    for item in gone:
        if item.value is False:
            last_reason = "target_still_present"
            last_used = (item,)
            continue
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            last_reason = "close_observation_stale"
            last_used = (item,)
            continue

        used = tuple(identities[:1]) + (item,)
        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=used,
            facts=(_fact("closed", _describe(goal), at=item.observed_at),),
        )

    return _Verdict(GoalStatus.FAILED, last_reason, used=last_used)


def verify_process_terminated(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """Termination needs identity plus a separate exit observation."""
    identities = _of_kind(evidence, EvidenceKind.TARGET_IDENTITY)
    exits = _of_kind(evidence, EvidenceKind.PROCESS_EXIT)
    gone = _of_kind(evidence, EvidenceKind.TARGET_GONE)

    if goal.target is not None:
        identities = [item for item in identities if _target_matches(goal, item)]
        exits = [item for item in exits if _target_matches(goal, item)]
        gone = [item for item in gone if _target_matches(goal, item)]

    if not identities:
        return _Verdict(GoalStatus.FAILED, "missing_target_identity")

    if not exits and not gone:
        return _Verdict(GoalStatus.FAILED, "missing_exit_observation", used=tuple(identities))

    for item in exits or gone:
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            return _Verdict(GoalStatus.FAILED, "exit_observation_stale", used=(item,))
        used = tuple(identities[:1]) + (item,)
        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=used,
            facts=(_fact("terminated", _describe(goal), at=item.observed_at),),
        )
    return _Verdict(GoalStatus.FAILED, "no_acceptable_exit_observation")


def verify_file_written(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """Re-read the file: it must exist and match the expected content."""
    exists = _of_kind(evidence, EvidenceKind.FILE_EXISTS)
    digests = _of_kind(evidence, EvidenceKind.CONTENT_DIGEST)
    if goal.target is not None:
        exists = [item for item in exists if _target_matches(goal, item)]
        digests = [item for item in digests if _target_matches(goal, item)]
    if not exists:
        return _Verdict(GoalStatus.FAILED, "file_absent")

    expected = str(
        goal.constraints.get("sha256") or goal.constraints.get("content_digest") or ""
    ).strip()

    for item in exists:
        if item.value is False:
            return _Verdict(GoalStatus.FAILED, "file_absent", used=(item,))
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            return _Verdict(GoalStatus.FAILED, "file_observation_stale", used=(item,))
        size = (item.target.details or {}).get("size") if item.target else None
        if isinstance(size, (int, float)) and size <= 0:
            return _Verdict(GoalStatus.FAILED, "empty_file", used=(item,))

        if expected:
            matched = [d for d in digests if str(d.value or "").strip() == expected]
            if not matched:
                return _Verdict(
                    GoalStatus.FAILED,
                    "content_mismatch" if digests else "missing_content_digest",
                    used=tuple(exists[:1]),
                )
            used = (item, matched[0])
        else:
            used = (item,)

        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=used,
            facts=(_fact("wrote", _describe(goal), at=item.observed_at),),
        )
    return _Verdict(GoalStatus.FAILED, "no_acceptable_file_observation")


def verify_package_absent(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """Package removal requires dual-source post-verification, never exit code alone."""
    gone = _of_kind(evidence, EvidenceKind.TARGET_GONE)
    if goal.target is not None:
        gone = [item for item in gone if _target_matches(goal, item)]
    if not gone:
        listed = _of_kind(evidence, EvidenceKind.CONTENT_BODY, EvidenceKind.PAGE_TITLE)
        return _Verdict(
            GoalStatus.FAILED,
            "listing_without_removal" if listed else "missing_removal_verification",
        )
    for item in gone:
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            return _Verdict(GoalStatus.FAILED, "removal_observation_stale", used=(item,))
        if item.value is True:
            return _Verdict(
                GoalStatus.VERIFIED,
                "",
                used=(item,),
                facts=(_fact("removed", _describe(goal), source=item.provenance or item.observer, at=item.observed_at),),
            )
    return _Verdict(GoalStatus.FAILED, "package_still_present", used=tuple(gone[:1]))


def verify_target_observed(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """An observation recorded a fresh, truthy identity for the target."""
    identities = _of_kind(evidence, EvidenceKind.TARGET_IDENTITY)
    if goal.target is not None:
        identities = [item for item in identities if _target_matches(goal, item)]
    if not identities:
        return _Verdict(GoalStatus.FAILED, "missing_target_identity")

    last_reason = "no_acceptable_target_observation"
    last_used: tuple[Evidence, ...] = ()
    for item in identities:
        if item.value is False or item.value is None or item.value == "":
            last_reason, last_used = "target_not_observed", (item,)
            continue
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            last_reason, last_used = "target_observation_stale", (item,)
            continue
        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=(item,),
            facts=(_fact("observed", _describe(goal), at=item.observed_at),),
        )
    return _Verdict(GoalStatus.FAILED, last_reason, used=last_used)


def verify_web_extracted(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """Navigation and titles are not content. A body must be observed."""
    bodies = _of_kind(evidence, EvidenceKind.CONTENT_BODY)
    if goal.target is not None:
        bodies = [item for item in bodies if _target_matches(goal, item)]
    if not bodies:
        if _of_kind(evidence, EvidenceKind.PAGE_TITLE, EvidenceKind.NAVIGATION):
            return _Verdict(GoalStatus.FAILED, "navigation_without_content")
        return _Verdict(GoalStatus.FAILED, "no_content_observed")

    min_chars = int(goal.constraints.get("min_chars") or 40)
    expect = str(goal.constraints.get("expect") or "").strip().lower()

    for item in bodies:
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            return _Verdict(GoalStatus.FAILED, "content_stale", used=(item,))
        text = item.value if isinstance(item.value, str) else str(item.value or "")
        if len(text.strip()) < min_chars:
            return _Verdict(GoalStatus.FAILED, "content_too_short", used=(item,))
        if expect and expect not in text.lower():
            return _Verdict(GoalStatus.FAILED, f"expected_text_absent:{expect}", used=(item,))

        source = item.provenance or item.observer
        used = (item,) + tuple(_of_kind(evidence, EvidenceKind.NAVIGATION)[:1])
        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=used,
            facts=(
                _fact(
                    "read",
                    f"{len(text.strip())} chars",
                    source=source,
                    at=item.observed_at,
                ),
            ),
        )
    return _Verdict(GoalStatus.FAILED, "no_acceptable_content")


def verify_message_delivered(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """A receipt, not an acknowledgement, proves delivery.

    ``UNKNOWN`` is propagated rather than downgraded to failure: a timed-out
    send may well have arrived.
    """
    unknown = _of_kind(evidence, EvidenceKind.UNRESOLVED)
    receipts = _of_kind(evidence, EvidenceKind.PROVIDER_RECEIPT)
    if goal.target is not None:
        unknown = [item for item in unknown if _target_matches(goal, item)]
        receipts = [item for item in receipts if _target_matches(goal, item)]

    if not receipts:
        accepted = _of_kind(evidence, EvidenceKind.PROVIDER_ACCEPTED)
        if goal.target is not None:
            accepted = [item for item in accepted if _target_matches(goal, item)]
        if accepted:
            return _Verdict(GoalStatus.FAILED, "accepted_without_receipt", used=tuple(accepted))
        if unknown:
            return _Verdict(GoalStatus.UNKNOWN, "delivery_state_unknown", used=tuple(unknown))
        return _Verdict(GoalStatus.FAILED, "no_delivery_receipt")

    for item in receipts:
        ref = str(item.value or "").strip()
        if not ref:
            return _Verdict(GoalStatus.FAILED, "empty_provider_reference", used=(item,))
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            return _Verdict(GoalStatus.FAILED, "receipt_stale", used=(item,))
        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=(item,),
            facts=(_fact("delivered_to", _describe(goal), source=item.provenance or item.observer,
                         at=item.observed_at),),
        )
    return _Verdict(GoalStatus.FAILED, "no_acceptable_receipt")


def verify_artifact_created(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """An artifact counts only once it has been reopened and inspected."""
    opened = _of_kind(evidence, EvidenceKind.ARTIFACT_OPENED)
    if goal.target is not None:
        opened = [item for item in opened if _target_matches(goal, item)]
    if not opened:
        if _of_kind(evidence, EvidenceKind.FILE_EXISTS):
            return _Verdict(GoalStatus.FAILED, "written_but_not_reopened")
        return _Verdict(GoalStatus.FAILED, "artifact_absent")

    expected = str(goal.constraints.get("sha256") or "").strip()
    digests = _of_kind(evidence, EvidenceKind.CONTENT_DIGEST)

    for item in opened:
        if item.value is False:
            return _Verdict(GoalStatus.FAILED, "artifact_failed_to_open", used=(item,))
        if not item.is_fresh(goal.freshness_seconds, ctx.now):
            return _Verdict(GoalStatus.FAILED, "artifact_observation_stale", used=(item,))
        if expected:
            matched = [d for d in digests if str(d.value or "").strip() == expected]
            if not matched:
                return _Verdict(GoalStatus.FAILED, "artifact_content_mismatch", used=(item,))
            used = (item, matched[0])
        else:
            used = (item,)
        return _Verdict(
            GoalStatus.VERIFIED,
            "",
            used=used,
            facts=(_fact("produced", _describe(goal), at=item.observed_at),),
        )
    return _Verdict(GoalStatus.FAILED, "no_acceptable_artifact_observation")


def verify_research_answer(
    goal: GoalSpec, evidence: Sequence[Evidence], ctx: VerifyContext
) -> _Verdict:
    """Every material claim needs support, or the answer must abstain."""
    claims = _of_kind(evidence, EvidenceKind.CLAIM_SUPPORT)
    abstentions = _of_kind(evidence, EvidenceKind.ABSTENTION)

    if not claims:
        if abstentions and goal.fallback == "report_unavailable":
            item = abstentions[0]
            return _Verdict(
                GoalStatus.VERIFIED,
                "",
                used=(item,),
                facts=(_fact("abstained", str(item.value or "insufficient evidence")),),
            )
        return _Verdict(GoalStatus.FAILED, "unsupported_claims")

    unsupported: list[str] = []
    used: list[Evidence] = []
    facts: list[str] = []
    for item in claims:
        payload = item.value if isinstance(item.value, Mapping) else {}
        claim = str(payload.get("claim") or "").strip()
        url = str(payload.get("url") or "").strip()
        passage = str(payload.get("passage_ref") or "").strip()
        if not claim:
            continue
        if not url or not passage:
            unsupported.append(claim[:60])
            continue
        used.append(item)
        facts.append(f"claim '{claim[:60]}' <- {url} ({passage})")

    if unsupported:
        return _Verdict(
            GoalStatus.FAILED,
            f"unsupported_claims:{len(unsupported)}",
            used=tuple(used),
            facts=tuple(facts),
        )
    if not used:
        return _Verdict(GoalStatus.FAILED, "no_material_claims_to_check")
    return _Verdict(GoalStatus.VERIFIED, "", used=tuple(used), facts=tuple(facts))


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #

_ALIASES: dict[str, str] = {
    "speed.test_download": "throughput",
    "system.internet_speed": "throughput",
    "system.speed_test": "throughput",
    "system.download_speed": "throughput",
    "system.close_app": "window_closed",
    "system.close_window": "window_closed",
    "system.close_browser": "window_closed",
    "system.kill_process": "process_terminated",
    "system.end_task": "process_terminated",
    "file.write": "file_written",
    "file.write_text": "file_written",
    "files.write": "file_written",
    "system.file_write": "file_written",
    "system.file_read": "target_observed",
    "system.open": "target_observed",
    "system.packages_list": "target_observed",
    "system.package_resolve": "target_observed",
    "system.package_uninstall": "package_absent",
    "research.fetch_url": "web_extracted",
    "web.extract": "web_extracted",
    "browser.read_page": "web_extracted",
    "whatsapp.send": "message_delivered",
    "message.send": "message_delivered",
    "email.send": "message_delivered",
    "research.deep_run": "research_answer",
    "research.answer": "research_answer",
    "artifact.write": "artifact_created",
    "document.create": "artifact_created",
}


class VerifierRegistry:
    """Capability name -> independent postcondition predicate."""

    def __init__(self) -> None:
        self._verifiers: dict[str, Verifier] = {}
        self._aliases: dict[str, str] = dict(_ALIASES)

    # -- registration ----------------------------------------------------- #

    def register(self, capability: str, verifier: Verifier) -> None:
        self._verifiers[str(capability)] = verifier

    def register_alias(self, alias: str, canonical: str) -> None:
        self._aliases[str(alias)] = str(canonical)

    def resolve(self, capability: str) -> str:
        return self._aliases.get(capability, capability)

    def has(self, capability: str) -> bool:
        return self.resolve(capability) in self._verifiers

    def capabilities(self) -> list[str]:
        return sorted(self._verifiers)

    # -- verification ----------------------------------------------------- #

    def verify(
        self,
        goal: GoalSpec,
        evidence: Sequence[Evidence],
        context: VerifyContext | None = None,
    ) -> GoalResult:
        ctx = context or VerifyContext()

        if goal.unresolved_references:
            names = ", ".join(goal.unresolved_references)
            return GoalResult(
                goal_id=goal.goal_id,
                status=GoalStatus.BLOCKED,
                reason=f"unresolved_reference:{names}",
            )

        if not goal.required_evidence:
            return GoalResult(
                goal_id=goal.goal_id,
                status=GoalStatus.BLOCKED,
                reason="no_evidence_contract",
            )

        canonical = self.resolve(goal.action)
        verifier = self._verifiers.get(canonical)
        if verifier is None:
            return GoalResult(
                goal_id=goal.goal_id,
                status=GoalStatus.BLOCKED,
                reason=f"no_verifier:{goal.action}",
            )

        scoped = [item for item in evidence if item.capability in ("", canonical, goal.action)]
        try:
            verdict = verifier(goal, scoped, ctx)
        except Exception as exc:  # noqa: BLE001 - a broken verifier must not pass
            return GoalResult(
                goal_id=goal.goal_id,
                status=GoalStatus.FAILED,
                reason=f"verifier_error:{type(exc).__name__}:{exc}"[:200],
            )

        return GoalResult(
            goal_id=goal.goal_id,
            status=verdict.status,
            reason=verdict.reason,
            evidence_ids=tuple(item.evidence_id for item in verdict.used),
            facts=verdict.facts,
        )

    def verify_all(
        self,
        goals: Sequence[GoalSpec],
        evidence: Sequence[Evidence],
        context: VerifyContext | None = None,
    ) -> list[GoalResult]:
        """Verify every goal, honouring declared dependencies."""
        ctx = context or VerifyContext()
        results: dict[str, GoalResult] = {}
        ordered = sorted(goals, key=lambda goal: (len(goal.depends_on), goal.goal_id))

        for goal in ordered:
            blocked_by = [
                dep
                for dep in goal.depends_on
                if dep in results and results[dep].status is not GoalStatus.VERIFIED
            ]
            if blocked_by:
                results[goal.goal_id] = GoalResult(
                    goal_id=goal.goal_id,
                    status=GoalStatus.BLOCKED,
                    reason="dependency_unverified:" + ",".join(blocked_by),
                )
                continue
            results[goal.goal_id] = self.verify(goal, evidence, ctx)

        return [results[goal.goal_id] for goal in goals]

    # -- aggregation ------------------------------------------------------ #

    def aggregate(
        self,
        run_id: str,
        goals: Sequence[GoalSpec],
        results: Sequence[GoalResult],
        *,
        cancelled: bool = False,
    ) -> RunAggregate:
        """Completed only when every *required* goal is verified."""
        by_id = {result.goal_id: result for result in results}
        required = [goal for goal in goals if goal.required]
        optional = [goal for goal in goals if not goal.required]

        if cancelled:
            return RunAggregate(
                run_id=run_id,
                status=RunState.CANCELLED,
                results=tuple(results),
                missing=tuple(goal.goal_id for goal in required),
                explanation="cancelled before verification",
            )

        if not required:
            return RunAggregate(
                run_id=run_id,
                status=RunState.BLOCKED,
                results=tuple(results),
                explanation="no required goals declared",
            )

        def verdict(goal_id: str) -> GoalResult:
            return by_id.get(
                goal_id,
                GoalResult(goal_id=goal_id, status=GoalStatus.UNKNOWN, reason="not_evaluated"),
            )

        missing = [g.goal_id for g in required if not verdict(g.goal_id).ok]
        verified = [g.goal_id for g in required if verdict(g.goal_id).ok]
        failed = [g.goal_id for g in required if verdict(g.goal_id).status is GoalStatus.FAILED]
        unknown = [
            g.goal_id
            for g in required
            if verdict(g.goal_id).status in (GoalStatus.UNKNOWN, GoalStatus.PENDING)
        ]

        if not missing:
            status = RunState.COMPLETED
            explanation = f"{len(verified)}/{len(required)} required goals verified"
        elif verified:
            status = RunState.PARTIAL
            explanation = (
                f"{len(verified)}/{len(required)} required goals verified; "
                f"missing: {', '.join(missing)}"
            )
        elif failed:
            status = RunState.FAILED
            explanation = f"required goals failed: {', '.join(failed)}"
        elif unknown:
            status = RunState.BLOCKED
            explanation = f"outcome unknown for: {', '.join(unknown)}"
        else:
            status = RunState.BLOCKED
            explanation = f"no goal could be verified: {', '.join(missing)}"

        if optional:
            explanation += f" (+{len(optional)} optional)"

        return RunAggregate(
            run_id=run_id,
            status=status,
            results=tuple(results),
            missing=tuple(missing),
            explanation=explanation,
        )


def default_registry() -> VerifierRegistry:
    """Registry preloaded with the shipped verifiers and their aliases."""
    registry = VerifierRegistry()
    registry.register("throughput", verify_throughput)
    registry.register("window_closed", verify_window_closed)
    registry.register("process_terminated", verify_process_terminated)
    registry.register("file_written", verify_file_written)
    registry.register("web_extracted", verify_web_extracted)
    registry.register("message_delivered", verify_message_delivered)
    registry.register("artifact_created", verify_artifact_created)
    registry.register("research_answer", verify_research_answer)
    registry.register("target_observed", verify_target_observed)
    registry.register("package_absent", verify_package_absent)
    return registry


DEFAULT_REGISTRY = default_registry()
