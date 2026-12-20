"""Per-conversation workspace that preserves intent across turns (D09).

The workspace is distinct from durable personal memory and is strictly scoped
by ``(principal_id, session_id)``: a pronoun or follow-up in one chat can never
select another session's target.  It tracks active goals, entity bindings,
verified results with their original observation time, corrections, unresolved
questions, completed effects with expiry, quoted-message links and resumes.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Optional

from .contracts import EntityRef, GoalSpec, Outcome, OutcomeState

_PRONOUNS = frozenset(
    {"it", "that", "this", "them", "those", "one", "same", "the other", "the other one", "other", "previous", "last"}
)
_DEFAULT_ENTITY_TTL = 1800.0
_DEFAULT_RESULT_TTL = 24 * 3600.0
_MAX_ENTITIES = 32
_MAX_RESULTS = 32
_MAX_TURNS = 24
_MAX_CORRECTIONS = 24
_MAX_EFFECTS = 32


def _norm(text: Any) -> str:
    return " ".join(str(text or "").strip().casefold().split())


def subject_key(entity: Optional[EntityRef], *, kind: str = "generic") -> str:
    if entity is None:
        return f"{kind}:"
    name = _norm(entity.display_name or entity.canonical_id)
    return f"{entity.kind or kind}:{name}"


def _kind_compatible(entity_kind: str, kinds: Iterable[str]) -> bool:
    wanted = [str(k).strip().casefold() for k in kinds if str(k).strip()]
    if not wanted:
        return True
    ek = str(entity_kind or "").strip().casefold()
    if ek in wanted:
        return True
    # generic compatible buckets
    aliases = {
        "software_package": {"software_package", "application", "program", "package"},
        "application": {"application", "software_package", "application_window", "program"},
        "application_window": {"application_window", "application", "window"},
        "window": {"application_window", "application", "window"},
    }
    return any(ek in aliases.get(w, {w}) for w in wanted)


@dataclass
class EntityBinding:
    entity: EntityRef
    bound_at: float
    expires_at: float
    goal_id: str = ""
    source_message_id: Optional[str] = None
    provisional: bool = False

    def is_fresh(self, now: float) -> bool:
        return now <= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity": self.entity.model_dump(mode="json"),
            "bound_at": self.bound_at,
            "expires_at": self.expires_at,
            "goal_id": self.goal_id,
            "source_message_id": self.source_message_id,
            "provisional": self.provisional,
        }

    @classmethod
    def from_dict(cls, row: Mapping[str, Any]) -> "EntityBinding":
        return cls(
            entity=EntityRef.model_validate(dict(row.get("entity") or {})),
            bound_at=float(row.get("bound_at") or 0.0),
            expires_at=float(row.get("expires_at") or 0.0),
            goal_id=str(row.get("goal_id") or ""),
            source_message_id=(str(row["source_message_id"]) if row.get("source_message_id") else None),
            provisional=bool(row.get("provisional")),
        )


@dataclass
class VerifiedResultRecord:
    subject_key: str
    goal_text: str
    detail: str
    outcome_state: str
    evidence_ids: list[str] = field(default_factory=list)
    observed_at: float = field(default_factory=time.time)
    recorded_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + _DEFAULT_RESULT_TTL)
    run_id: str = ""
    goal_id: str = ""

    def is_fresh(self, now: float) -> bool:
        return now <= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject_key": self.subject_key,
            "goal_text": self.goal_text,
            "detail": self.detail,
            "outcome_state": self.outcome_state,
            "evidence_ids": list(self.evidence_ids),
            "observed_at": self.observed_at,
            "recorded_at": self.recorded_at,
            "expires_at": self.expires_at,
            "run_id": self.run_id,
            "goal_id": self.goal_id,
        }

    @classmethod
    def from_dict(cls, row: Mapping[str, Any]) -> "VerifiedResultRecord":
        return cls(
            subject_key=str(row.get("subject_key") or ""),
            goal_text=str(row.get("goal_text") or ""),
            detail=str(row.get("detail") or ""),
            outcome_state=str(row.get("outcome_state") or ""),
            evidence_ids=[str(x) for x in row.get("evidence_ids") or []],
            observed_at=float(row.get("observed_at") or 0.0),
            recorded_at=float(row.get("recorded_at") or 0.0),
            expires_at=float(row.get("expires_at") or 0.0),
            run_id=str(row.get("run_id") or ""),
            goal_id=str(row.get("goal_id") or ""),
        )


@dataclass
class ReferenceResolution:
    resolved: bool
    strategy: Literal["explicit_id", "quoted", "current_goal", "recent_entity", "clarification"]
    entity: Optional[EntityRef] = None
    candidates: list[str] = field(default_factory=list)
    question: str = ""
    stale: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "resolved": self.resolved,
            "strategy": self.strategy,
            "entity": self.entity.model_dump(mode="json") if self.entity else None,
            "candidates": list(self.candidates),
            "question": self.question,
            "stale": self.stale,
        }


class ConversationWorkspace:
    """Bounded per-session conversation state (serialisable)."""

    def __init__(self, *, principal_id: str = "owner", session_id: str = "default") -> None:
        self.principal_id = str(principal_id)
        self.session_id = str(session_id)
        self.updated_at: float = time.time()
        self.turns: list[dict[str, Any]] = []
        self.active_goals: list[dict[str, Any]] = []
        self.entity_bindings: list[EntityBinding] = []
        self.verified_results: list[VerifiedResultRecord] = []
        self.unresolved_questions: list[dict[str, Any]] = []
        self.corrections: list[dict[str, Any]] = []
        self.completed_effects: list[dict[str, Any]] = []
        self.quoted_links: dict[str, dict[str, Any]] = {}
        self.approvals: list[dict[str, Any]] = []
        self.resumes: list[dict[str, Any]] = []

    # ── turns & quoting ─────────────────────────────────────────────────────
    def record_user_turn(
        self,
        text: str,
        *,
        message_id: Optional[str] = None,
        quoted_message_id: Optional[str] = None,
        quoted_text: str = "",
        role: str = "user",
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        turn = {
            "role": role,
            "text": str(text or "")[:1000],
            "message_id": message_id,
            "quoted_message_id": quoted_message_id,
            "quoted_text": str(quoted_text or "")[:500],
            "ts": ts,
        }
        self.turns.append(turn)
        self.turns = self.turns[-_MAX_TURNS:]
        if quoted_message_id and role == "user":
            # Link the quoted provider message to whatever target the assistant previously mentioned there.
            linked = self._target_from_message(str(quoted_message_id)) or self._target_from_text(quoted_text)
            if linked is not None:
                self.quoted_links[str(quoted_message_id)] = {
                    "entity": linked.entity.model_dump(mode="json"),
                    "ts": ts,
                }
        self.updated_at = ts
        return turn

    def record_assistant_turn(self, text: str, *, message_id: Optional[str] = None, now: Optional[float] = None) -> dict[str, Any]:
        # Assistant messages never create goals or entity bindings; they only carry quote targets.
        ts = time.time() if now is None else float(now)
        turn = {"role": "assistant", "text": str(text or "")[:1000], "message_id": message_id, "ts": ts}
        self.turns.append(turn)
        self.turns = self.turns[-_MAX_TURNS:]
        if message_id:
            target = self._target_from_text(text)
            if target is not None:
                self.quoted_links[str(message_id)] = {"entity": target.entity.model_dump(mode="json"), "ts": ts}
        return turn

    def _target_from_message(self, message_id: str) -> Optional[EntityBinding]:
        link = self.quoted_links.get(message_id)
        if not link:
            return None
        try:
            entity = EntityRef.model_validate(dict(link["entity"]))
        except Exception:  # noqa: BLE001
            return None
        return EntityBinding(entity=entity, bound_at=float(link.get("ts") or 0.0), expires_at=time.time() + _DEFAULT_ENTITY_TTL)

    def _target_from_text(self, text: str) -> Optional[EntityBinding]:
        low = _norm(text)
        if not low:
            return None
        for binding in reversed(self.entity_bindings):
            name = _norm(binding.entity.display_name or binding.entity.canonical_id)
            if name and name in low:
                return binding
        return None

    # ── goals & entities ────────────────────────────────────────────────────
    def set_active_goals(self, goals: Iterable[GoalSpec], *, now: Optional[float] = None) -> None:
        ts = time.time() if now is None else float(now)
        rows: list[dict[str, Any]] = []
        for goal in goals:
            rows.append(
                {
                    "goal_id": goal.goal_id,
                    "mode": goal.mode.value,
                    "subject_class": goal.subject_class,
                    "subject": goal.subject.model_dump(mode="json") if goal.subject else None,
                    "desired_relation": goal.desired_relation,
                    "desired_value": goal.desired_value,
                    "source_text": goal.source_text[:500],
                    "started_at": ts,
                }
            )
            if goal.subject is not None and (goal.subject.display_name or goal.subject.canonical_id):
                self.bind_entity(
                    goal.subject,
                    goal_id=goal.goal_id,
                    source="goal",
                    ttl_seconds=goal.freshness_seconds if goal.freshness_seconds > 0 else _DEFAULT_ENTITY_TTL,
                    now=ts,
                )
        self.active_goals = rows[:16]
        self.updated_at = ts

    def bind_entity(
        self,
        entity: EntityRef,
        *,
        goal_id: str = "",
        source: str = "user",
        ttl_seconds: float = _DEFAULT_ENTITY_TTL,
        provisional: bool = False,
        source_message_id: Optional[str] = None,
        now: Optional[float] = None,
    ) -> EntityBinding:
        ts = time.time() if now is None else float(now)
        if not entity.observed_at or entity.observed_at <= 0:
            entity = entity.model_copy(update={"observed_at": ts})
        binding = EntityBinding(
            entity=entity,
            bound_at=ts,
            expires_at=ts + float(ttl_seconds or _DEFAULT_ENTITY_TTL),
            goal_id=goal_id,
            source_message_id=source_message_id,
            provisional=provisional,
        )
        key = subject_key(entity) + f"|{source}"
        self.entity_bindings = [
            b for b in self.entity_bindings if subject_key(b.entity) + f"|{b.source}" != key
        ][-_MAX_ENTITIES + 1 :]
        self.entity_bindings.append(binding)
        self.updated_at = ts
        return binding

    def current_goal(self, *, kinds: Iterable[str] = ()) -> Optional[dict[str, Any]]:
        for row in reversed(self.active_goals):
            if not kinds:
                return row
            subject = row.get("subject") or {}
            kind = str(subject.get("kind") or row.get("subject_class") or "")
            if _kind_compatible(kind, kinds):
                return row
        return None

    def clear_active_goals(self, *, supersede_reason: str = "") -> None:
        if supersede_reason:
            self.corrections.append(
                {
                    "text": supersede_reason,
                    "ts": time.time(),
                    "invalidated_goals": [g.get("goal_id") for g in self.active_goals],
                    "invalidated_approvals": list(self.approvals),
                }
            )
            self.corrections = self.corrections[-_MAX_CORRECTIONS:]
        self.active_goals = []
        self.approvals = []

    # ── reference resolution ────────────────────────────────────────────────
    def resolve_reference(
        self,
        mention: str = "",
        *,
        compatible_kinds: Iterable[str] = (),
        explicit_id: Optional[str] = None,
        quoted_message_id: Optional[str] = None,
        now: Optional[float] = None,
    ) -> ReferenceResolution:
        ts = time.time() if now is None else float(now)
        kinds = tuple(compatible_kinds or ())
        raw_mention = str(mention or "").strip()
        is_pronoun = (not raw_mention) or _norm(raw_mention) in _PRONOUNS or _norm(raw_mention) in {
            "it", "that", "this", "them", "the app", "the application", "the app window", "the window",
        }

        # 1. Explicit ID / exact name.
        if explicit_id:
            for b in reversed(self._fresh(ts)):
                if _norm(b.entity.canonical_id) == _norm(explicit_id) or _norm(b.entity.display_name) == _norm(explicit_id):
                    return ReferenceResolution(True, "explicit_id", entity=b.entity)
            return ReferenceResolution(
                False, "clarification", question=f"No entity with id {explicit_id!r} is bound in this conversation."
            )

        # 2. Quoted message link.
        if quoted_message_id:
            link = self.quoted_links.get(str(quoted_message_id))
            if link:
                entity = EntityRef.model_validate(dict(link["entity"]))
                link_ts = float(link.get("ts") or ts)
                if ts - link_ts <= _DEFAULT_RESULT_TTL:
                    return ReferenceResolution(True, "quoted", entity=entity)
                return ReferenceResolution(False, "clarification", entity=entity, stale=True, question="That quoted target is stale; which current target do you mean?")

        # 3. Current goal target.
        goal = self.current_goal(kinds=kinds)
        if goal is not None and goal.get("subject"):
            try:
                entity = EntityRef.model_validate(dict(goal["subject"]))
            except Exception:  # noqa: BLE001
                entity = None
            if entity is not None and (entity.display_name or entity.canonical_id):
                if is_pronoun or self._mention_matches(entity, raw_mention):
                    return ReferenceResolution(True, "current_goal", entity=entity)

        # 4. Unique recent compatible entity (mention mismatch can never be overridden by recency).
        candidates: list[EntityBinding] = []
        for b in self._fresh(ts):
            if not _kind_compatible(b.entity.kind, kinds):
                continue
            if not is_pronoun and not self._mention_matches(b.entity, raw_mention):
                continue
            if self._superseded(b.entity):
                continue
            candidates.append(b)
        unique: dict[str, EntityBinding] = {}
        for b in candidates:
            unique.setdefault(_norm(b.entity.display_name or b.entity.canonical_id), b)
        values = list(unique.values())
        if len(values) == 1 and not values[0].entity.ambiguity:
            return ReferenceResolution(True, "recent_entity", entity=values[0].entity)
        if len(values) > 1:
            names = [str(v.entity.display_name or v.entity.canonical_id) for v in values][:6]
            return ReferenceResolution(
                False,
                "clarification",
                candidates=names,
                question="Which one do you mean: " + ", ".join(names) + "?",
            )
        if raw_mention and not is_pronoun:
            return ReferenceResolution(
                False,
                "clarification",
                question=f"I could not match {raw_mention!r} to a target in this conversation.",
            )
        return ReferenceResolution(False, "clarification", question="Which target do you mean?")

    def _fresh(self, now: float) -> list[EntityBinding]:
        return [b for b in self.entity_bindings if b.is_fresh(now)]

    @staticmethod
    def _mention_matches(entity: EntityRef, mention: str) -> bool:
        m = _norm(mention)
        if not m:
            return False
        names = {_norm(entity.display_name), _norm(entity.canonical_id)}
        names.discard("")
        for name in names:
            if name == m or name in m or m in name:
                return True
        return False

    def _superseded(self, entity: EntityRef) -> bool:
        key = _norm(entity.display_name or entity.canonical_id)
        for corr in reversed(self.corrections):
            if not corr.get("invalidated_targets"):
                continue
            if any(_norm(t) == key for t in corr.get("invalidated_targets") or []):
                return True
            if float(corr.get("ts") or 0.0) >= float(entity.observed_at or 0.0) and corr.get("global"):
                return True
        return False

    # ── corrections, stop scope, resume ─────────────────────────────────────
    def record_correction(
        self,
        text: str,
        *,
        invalidated_targets: Iterable[str] = (),
        global_invalidation: bool = False,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """A user correction invalidates downstream goals, approvals and stale bindings."""
        ts = time.time() if now is None else float(now)
        record = {
            "text": str(text or "")[:500],
            "ts": ts,
            "invalidated_goals": [g.get("goal_id") for g in self.active_goals],
            "invalidated_approvals": list(self.approvals),
            "invalidated_targets": [str(t) for t in invalidated_targets],
            "global": bool(global_invalidation),
        }
        self.corrections.append(record)
        self.corrections = self.corrections[-_MAX_CORRECTIONS:]
        self.active_goals = []
        self.approvals = []
        # Completed effects stay for audit; verified results for superseded targets are dropped.
        if global_invalidation:
            self.verified_results = []
            self.entity_bindings = []
        else:
            targets = {_norm(t) for t in record["invalidated_targets"]}
            self.verified_results = [r for r in self.verified_results if r.subject_key.split(":", 1)[-1] not in targets]
            self.entity_bindings = [
                b for b in self.entity_bindings
                if _norm(b.entity.display_name or b.entity.canonical_id) not in targets
            ]
        self.updated_at = ts
        return record

    def record_approval(self, *, step_id: int, capability_id: str, arguments_hash: str, approval_id: str = "") -> None:
        self.approvals.append(
            {
                "step_id": step_id,
                "capability_id": capability_id,
                "arguments_hash": arguments_hash,
                "approval_id": approval_id,
                "ts": time.time(),
            }
        )
        self.approvals = self.approvals[-16:]

    def resolve_stop_scope(self, active_jobs: Iterable[Mapping[str, Any]], *, scope: str = "") -> dict[str, Any]:
        """Inspect active jobs before interpreting 'stop': cancel, or clarify when ambiguous."""
        jobs = [dict(j) for j in active_jobs or () if str(j.get("status") or "") in {"planned", "running", "awaiting_approval"}]
        scope_low = _norm(scope)
        if scope_low:
            matching = [
                j for j in jobs
                if scope_low in _norm(j.get("goal")) or scope_low in _norm(j.get("run_id"))
            ]
            if len(matching) == 1:
                return {"action": "cancel", "run_id": matching[0].get("run_id"), "question": "", "candidates": []}
            if len(matching) > 1:
                return {
                    "action": "clarify",
                    "run_id": None,
                    "question": "Several matching active jobs exist; which one should stop?",
                    "candidates": [j.get("run_id") for j in matching],
                }
        if len(jobs) == 1:
            return {"action": "cancel", "run_id": jobs[0].get("run_id"), "question": "", "candidates": []}
        if len(jobs) > 1:
            return {
                "action": "clarify",
                "run_id": None,
                "question": "Multiple tasks are active; which one should I stop?",
                "candidates": [{"run_id": j.get("run_id"), "goal": str(j.get("goal") or "")[:80]} for j in jobs[:6]],
            }
        return {
            "action": "clarify",
            "run_id": None,
            "question": "No active task is running. Do you mean close a window or stop an application?",
            "candidates": [],
        }

    def schedule_resume(self, *, task: str, condition: str, run_id: str = "", goal_ids: Iterable[str] = ()) -> dict[str, Any]:
        row = {
            "task": str(task or "")[:500],
            "condition": str(condition or "")[:200],
            "run_id": str(run_id or ""),
            "goal_ids": [str(g) for g in goal_ids],
            "created_at": time.time(),
        }
        self.resumes.append(row)
        self.resumes = self.resumes[-8:]
        return row

    def due_resumes(self, now: Optional[float] = None) -> list[dict[str, Any]]:
        """Resumes whose condition is a due timestamp (epoch seconds) at or before now."""
        ts = time.time() if now is None else float(now)
        due: list[dict[str, Any]] = []
        for row in self.resumes:
            cond = str(row.get("condition") or "").strip()
            try:
                when = float(cond)
            except ValueError:
                continue
            if when <= ts:
                due.append(row)
        return due

    def consume_resume(self, task: str) -> bool:
        before = len(self.resumes)
        self.resumes = [r for r in self.resumes if str(r.get("task")) != str(task)]
        return len(self.resumes) != before

    # ── outcomes ────────────────────────────────────────────────────────────
    def record_outcome(
        self,
        goal: GoalSpec,
        outcome: Outcome,
        *,
        goal_text: str = "",
        run_id: str = "",
        now: Optional[float] = None,
        result_ttl_seconds: float = _DEFAULT_RESULT_TTL,
    ) -> None:
        ts = time.time() if now is None else float(now)
        if outcome.state in {OutcomeState.VERIFIED, OutcomeState.ALREADY_SATISFIED}:
            key = subject_key(goal.subject, kind=goal.subject_class)
            record = VerifiedResultRecord(
                subject_key=key,
                goal_text=str(goal_text or goal.source_text or "")[:300],
                detail=outcome.detail,
                outcome_state=outcome.state.value,
                evidence_ids=list(outcome.evidence_ids),
                observed_at=float(outcome.observed_at or ts),
                recorded_at=ts,
                expires_at=ts + float(result_ttl_seconds),
                run_id=str(run_id or ""),
                goal_id=goal.goal_id,
            )
            self.verified_results = [r for r in self.verified_results if r.subject_key != key][-(_MAX_RESULTS - 1) :]
            self.verified_results.append(record)
            self.active_goals = [g for g in self.active_goals if g.get("goal_id") != goal.goal_id]
        elif outcome.state in {OutcomeState.FAILED, OutcomeState.CANCELLED}:
            self.active_goals = [g for g in self.active_goals if g.get("goal_id") != goal.goal_id]
        elif outcome.state is OutcomeState.WAITING and outcome.open_questions:
            self.record_unresolved_question(outcome.open_questions[0], goal_id=goal.goal_id, now=ts)
        for effect in outcome.side_effects or []:
            self.completed_effects.append(
                {
                    "effect": str(effect),
                    "goal_id": goal.goal_id,
                    "run_id": str(run_id or ""),
                    "ts": ts,
                    "expires_at": ts + _DEFAULT_RESULT_TTL,
                }
            )
        self.completed_effects = self.completed_effects[-_MAX_EFFECTS:]
        self.updated_at = ts

    def record_unresolved_question(self, question: str, *, goal_id: str = "", now: Optional[float] = None) -> None:
        ts = time.time() if now is None else float(now)
        self.unresolved_questions.append({"question": str(question or "")[:300], "goal_id": goal_id, "ts": ts})
        self.unresolved_questions = self.unresolved_questions[-8:]
        self.updated_at = ts

    def last_verified_result(self, subject: Optional[str] = None, *, now: Optional[float] = None) -> Optional[VerifiedResultRecord]:
        ts = time.time() if now is None else float(now)
        rows = [r for r in self.verified_results if r.is_fresh(ts)]
        if subject:
            key = _norm(subject)
            matching = [r for r in rows if r.subject_key.split(":", 1)[-1] == key or key in r.subject_key]
            rows = matching
        if not rows:
            return None
        return max(rows, key=lambda r: (r.observed_at, r.recorded_at))

    def revalidate_after_pause(self, *, pause_seconds: float = 300.0, now: Optional[float] = None) -> list[dict[str, Any]]:
        """Drop stale bindings after a pause and return the mutable bindings needing revalidation."""
        ts = time.time() if now is None else float(now)
        stale: list[dict[str, Any]] = []
        kept: list[EntityBinding] = []
        for b in self.entity_bindings:
            if not b.is_fresh(ts):
                stale.append({"entity": b.entity.display_name or b.entity.canonical_id, "kind": b.entity.kind, "reason": "expired"})
                continue
            if ts - b.bound_at > float(pause_seconds) and b.entity.canonical_id:
                stale.append({"entity": b.entity.display_name or b.entity.canonical_id, "kind": b.entity.kind, "reason": "needs_revalidation"})
            kept.append(b)
        self.entity_bindings = kept
        self.active_goals = [
            g for g in self.active_goals
            if ts - float(g.get("started_at") or 0.0) <= max(float(pause_seconds), 3600.0)
        ]
        self.updated_at = ts
        return stale

    # ── serialization ───────────────────────────────────────────────────────
    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "principal_id": self.principal_id,
            "session_id": self.session_id,
            "updated_at": self.updated_at,
            "turns": self.turns[-_MAX_TURNS:],
            "active_goals": self.active_goals,
            "entity_bindings": [b.to_dict() for b in self.entity_bindings],
            "verified_results": [r.to_dict() for r in self.verified_results],
            "unresolved_questions": self.unresolved_questions,
            "corrections": self.corrections,
            "completed_effects": self.completed_effects,
            "quoted_links": self.quoted_links,
            "approvals": self.approvals,
            "resumes": self.resumes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ConversationWorkspace":
        ws = cls(
            principal_id=str(data.get("principal_id") or "owner"),
            session_id=str(data.get("session_id") or "default"),
        )
        ws.updated_at = float(data.get("updated_at") or time.time())
        ws.turns = list(data.get("turns") or [])[-_MAX_TURNS:]
        ws.active_goals = list(data.get("active_goals") or [])
        ws.entity_bindings = [EntityBinding.from_dict(r) for r in data.get("entity_bindings") or [] if isinstance(r, Mapping)]
        ws.verified_results = [VerifiedResultRecord.from_dict(r) for r in data.get("verified_results") or [] if isinstance(r, Mapping)]
        ws.unresolved_questions = list(data.get("unresolved_questions") or [])
        ws.corrections = list(data.get("corrections") or [])
        ws.completed_effects = list(data.get("completed_effects") or [])
        ws.quoted_links = dict(data.get("quoted_links") or {})
        ws.approvals = list(data.get("approvals") or [])
        ws.resumes = list(data.get("resumes") or [])
        return ws


class WorkspaceStore:
    """Session-scoped persistence for :class:`ConversationWorkspace` (SQLite or memory)."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else None
        self._memory: dict[tuple[str, str], str] = {}
        self._lock = threading.Lock()
        self._initialized = False
        if self.db_path is not None:
            self._init_db()

    def _connect(self) -> sqlite3.Connection:
        assert self.db_path is not None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS conversation_workspaces (
                        principal_id TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        data TEXT NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY (principal_id, session_id)
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()
            self._initialized = True

    def _key(self, principal_id: str, session_id: str) -> tuple[str, str]:
        return (str(principal_id or "owner"), str(session_id or "default"))

    def get(self, principal_id: str, session_id: str) -> ConversationWorkspace:
        key = self._key(principal_id, session_id)
        raw: Optional[str] = None
        if self.db_path is not None:
            with self._lock:
                conn = self._connect()
                try:
                    row = conn.execute(
                        "SELECT data FROM conversation_workspaces WHERE principal_id=? AND session_id=?",
                        key,
                    ).fetchone()
                    raw = row[0] if row else None
                finally:
                    conn.close()
        else:
            raw = self._memory.get(key)
        if raw:
            try:
                data = json.loads(raw)
                if data.get("principal_id") != key[0] or data.get("session_id") != key[1]:
                    raw = None
                else:
                    return ConversationWorkspace.from_dict(data)
            except Exception:  # noqa: BLE001
                raw = None
        return ConversationWorkspace(principal_id=key[0], session_id=key[1])

    def save(self, workspace: ConversationWorkspace) -> None:
        key = self._key(workspace.principal_id, workspace.session_id)
        workspace.updated_at = time.time()
        raw = json.dumps(workspace.to_dict(), ensure_ascii=False, default=str)
        if self.db_path is not None:
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute(
                        """
                        INSERT INTO conversation_workspaces(principal_id, session_id, data, updated_at)
                        VALUES(?, ?, ?, ?)
                        ON CONFLICT(principal_id, session_id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at
                        """,
                        (*key, raw, workspace.updated_at),
                    )
                    conn.commit()
                finally:
                    conn.close()
        else:
            self._memory[key] = raw

    def clear(self, principal_id: str, session_id: str) -> None:
        key = self._key(principal_id, session_id)
        if self.db_path is not None:
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute(
                        "DELETE FROM conversation_workspaces WHERE principal_id=? AND session_id=?",
                        key,
                    )
                    conn.commit()
                finally:
                    conn.close()
        else:
            self._memory.pop(key, None)
