"""Semantic capability retrieval and constrained intent extraction (D07).

The intent layer converts a natural-language request into typed
:class:`GoalSpec` objects using semantic retrieval over the capability registry
and (when authoritative mode is enabled) a compact, schema-constrained model
decision.  It never grants permissions and never certifies outcomes: models
produce :class:`GoalProposal`s, trusted code attaches predicates and evidence.

Shadow mode uses the local semantic extractor only (no extra model call) so the
decision can be compared against the legacy route without invoking both plans.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

from .capabilities import CapabilityRecord, CapabilityRegistry
from .contracts import (
    GoalMode,
    GoalProposal,
    GoalSpec,
    INTENT_SCHEMA,
    IntentDecision,
    IntentProposal,
    EntityRef,
    EvidenceType,
    RunContext,
)

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]*")

# Language-level helper words used only to isolate an entity mention from a
# request; they are not application names and never route a request on their own.
_HELPER_WORDS = frozenset(
    {
        "a", "an", "the", "my", "our", "your", "this", "that", "these", "those", "it", "its",
        "is", "are", "was", "were", "be", "been", "am", "do", "does", "did", "can", "could",
        "would", "should", "will", "please", "pls", "kindly", "just", "now", "also", "and", "or",
        "in", "on", "of", "for", "from", "to", "with", "at", "by", "as", "if", "whether", "about",
        "i", "you", "we", "me", "us", "want", "need", "like", "would", "help", "check", "verify",
        "see", "show", "list", "find", "tell", "give", "get", "know", "what", "which", "where",
        "how", "status", "state", "info", "information", "currently", "right", "installed",
        "install", "uninstall", "uninstalled", "remove", "removed", "delete", "deleted", "erase",
        "erase", "uninstalling", "removing", "close", "closed", "quit", "stop", "stopped", "kill",
        "terminate", "open", "opened", "launch", "launching", "start", "started", "running",
        "app", "apps", "application", "applications", "program", "programs", "software", "package",
        "packages", "window", "windows", "browser", "browsers", "system", "pc", "computer",
        "laptop", "machine", "device", "here", "there", "speed", "download", "internet",
        "network", "test", "measure", "measurement", "bandwidth", "connection", "file", "files",
        "folder", "folders", "directory", "message", "messages", "send", "sent", "via", "whatsapp",
        "mobile", "number", "fast", "latest", "current", "available", "my", "sys", "yes",
        "no", "sure", "not", "don't", "dont", "never",
    }
)

# Generic removal/query polarity lexemes (language-level, not app-specific).
_REMOVAL_LEXEMES = frozenset({"uninstall", "uninstalling", "remove", "removing", "removed", "delete", "deleting", "erase", "erasing", "purge", "purging", "get", "rid"})
_INSTALL_LEXEMES = frozenset({"install", "installing", "installed", "setup", "reinstall", "update", "upgrade"})
_CLOSE_LEXEMES = frozenset({"close", "closing", "quit", "quitting", "stop", "stopping", "terminate", "terminating", "kill", "killing", "end"})
_OPEN_LEXEMES = frozenset({"open", "opening", "launch", "launching", "start", "starting", "run", "running"})
_QUESTION_LEXEMES = frozenset({"is", "are", "was", "were", "check", "whether", "if", "show", "list", "find", "what", "which", "does", "do"})

_ACTION_SCORE_THRESHOLD = 0.30
_MARGIN_SCORE_FLOOR = 0.18
_MARGIN_RATIO_THRESHOLD = 2.0
_MARGIN_DIFF_THRESHOLD = 0.10
_AMBIGUITY_MARGIN = 0.05

# Function words excluded from real lexical-overlap verification (never app names).
_STOPWORDS = frozenset(
    {
        "a", "an", "the", "my", "our", "your", "this", "that", "these", "those", "it", "its",
        "is", "are", "was", "were", "be", "been", "am", "do", "does", "did", "can", "could",
        "would", "should", "will", "please", "pls", "kindly", "just", "now", "also", "and", "or",
        "in", "on", "of", "for", "from", "to", "with", "at", "by", "as", "if", "whether", "about",
        "i", "you", "we", "me", "us", "sys", "system", "app", "application", "browser", "window",
        "one", "only", "want", "need", "like", "help", "what", "which", "where", "how", "so",
    }
)


def _shared_capability_tokens(goal_text: str, rec: CapabilityRecord) -> set[str]:
    """Return real content tokens shared between the user goal and the capability ID/description.

    Prevents char-trigram hash collisions (e.g. ``helo`` -> ``whatsapp.send``)
    from triggering an action with zero genuine word overlap.
    """
    goal_toks = {t for t in _tokens(goal_text) if len(t) >= 3 and t not in _STOPWORDS}
    if not goal_toks:
        return set()
    id_toks = {t for t in _tokens(rec.capability_id.replace(".", " ").replace("_", " ")) if len(t) >= 3}
    desc_toks = {t for t in _tokens(rec.description) if len(t) >= 3 and t not in _STOPWORDS}
    return goal_toks & (id_toks | desc_toks)


def _id_token_hits(goal_text: str, rec: CapabilityRecord) -> int:
    goal_toks = {t for t in _tokens(goal_text) if len(t) >= 3 and t not in _STOPWORDS}
    id_toks = {t for t in _tokens(rec.capability_id.replace(".", " ").replace("_", " ")) if len(t) >= 3}
    return len(goal_toks & id_toks)

# Pure linguistic mood / polarity guards (never app-specific).
_NEGATION_MOOD_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never|prevent|avoid|stop\s+from|refrain\s+from|without)\b",
    re.IGNORECASE,
)
_EXPLANATORY_MOOD_RE = re.compile(
    r"^\s*(?:how\s+(?:do|would|can|could|should|to)|explain\s+how|steps\s+to|why\s+(?:does|would|should)|what\s+happens\s+if)\b",
    re.IGNORECASE,
)


def _tokens(text: str) -> list[str]:
    return [t.casefold() for t in _TOKEN_RE.findall(str(text or ""))]


def extract_entity_mention(goal: str, capability: Optional[CapabilityRecord] = None) -> str:
    """Isolate the likely entity phrase generically (no application-name table)."""
    toks = _TOKEN_RE.findall(str(goal or ""))
    lowered = [t.casefold() for t in toks]
    cap_words: set[str] = set()
    if capability is not None:
        cap_words = set(_tokens(capability.description + " " + capability.capability_id.replace(".", " ")))
        for ev in (*capability.spec.produces, *capability.spec.observes):
            cap_words.update(ev.split("_"))
    kept: list[str] = []
    for raw, low in zip(toks, lowered):
        if low in _HELPER_WORDS or low in cap_words:
            continue
        if len(low) < 2:
            continue
        kept.append(raw)
    mention = " ".join(kept).strip(" ?.!,")
    return mention[:120]


def _desired_evidence_for(goal: GoalSpec, registry: CapabilityRegistry) -> list[str]:
    """Server-side required evidence derived from the capability registry."""
    from .evidence import GoalBinder  # local import to avoid cycle

    binder = GoalBinder(registry)
    bound = binder.bind(goal)
    spec = bound.spec
    if spec is not None:
        key = str(goal.desired_value if goal.desired_value is not None else "").strip().casefold().replace(" ", "_")
        ev = spec.desired_effect_evidence.get(key)
        if goal.mode in {GoalMode.ACT, GoalMode.CONTROL} and (ev or spec.default_effect_evidence):
            return [ev or spec.default_effect_evidence]
        return list(spec.required_evidence)
    if goal.mode in {GoalMode.ACT, GoalMode.CONTROL}:
        return [EvidenceType.GENERIC_TOOL_RESULT]
    return []


@dataclass
class IntentExtraction:
    source: str = "semantic"
    decision: IntentDecision = IntentDecision.INFORMATION
    goals: list[GoalSpec] = field(default_factory=list)
    direct_reply: str = ""
    confidence: float = 0.0
    clarification_needed: bool = False
    clarification_question: str = ""
    candidates: list[dict[str, Any]] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    latency_ms: float = 0.0
    validation_errors: list[str] = field(default_factory=list)

    @property
    def intent(self) -> str:
        if not self.goals:
            return "chat"
        for g in self.goals:
            if g.mode in {GoalMode.ACT, GoalMode.CONTROL, GoalMode.SCHEDULE}:
                return "action"
            if g.mode is GoalMode.OBSERVE and (g.desired_relation or g.required_evidence):
                return "action"
        if self.decision in {IntentDecision.CHANGE, IntentDecision.INSTRUCTION, IntentDecision.CONTINUATION}:
            if any(g.mode is not GoalMode.CONVERSATION for g in self.goals):
                return "action"
        return "chat"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "decision": self.decision.value,
            "intent": self.intent,
            "confidence": round(float(self.confidence), 4),
            "goals": [g.model_dump(mode="json") for g in self.goals],
            "direct_reply": self.direct_reply,
            "clarification_needed": self.clarification_needed,
            "clarification_question": self.clarification_question,
            "candidates": [
                {"capability_id": c.get("capability_id") or c.get("name"), "score": c.get("score")}
                for c in self.candidates[:10]
            ],
            "provider": self.provider,
            "model": self.model,
            "latency_ms": round(float(self.latency_ms), 2),
            "validation_errors": list(self.validation_errors),
        }


def _semantic_goal_from_capability(
    goal_text: str,
    goal_id: str,
    rec: CapabilityRecord,
    score: float,
    *,
    eligible: Optional[Iterable[str]],
    forbidden: Iterable[str],
    forbid_dangerous: bool,
) -> GoalSpec:
    toks = set(_tokens(goal_text))
    subject_kind = rec.spec.subject_kinds[0] if rec.spec.subject_kinds else "generic"
    mention = extract_entity_mention(goal_text, rec) if rec.spec.entity_argument else ""
    origin: Any = "legacy"
    if subject_kind == "software_package":
        if toks & _REMOVAL_LEXEMES:
            mode, relation, value = GoalMode.ACT, "installation_state", "absent"
        elif toks & _QUESTION_LEXEMES or rec.spec.effect_class.value == "observe":
            mode, relation, value = GoalMode.OBSERVE, "installation_state", "present"
        elif toks & _INSTALL_LEXEMES:
            mode, relation, value = GoalMode.ACT, "installation_state", "present"
        else:
            mode, relation, value = GoalMode.OBSERVE, "installation_state", "present"
    elif subject_kind == "application_window":
        if toks & _CLOSE_LEXEMES:
            mode, relation, value = GoalMode.ACT, "window_state", "closed"
        elif toks & _OPEN_LEXEMES:
            mode, relation, value = GoalMode.ACT, "window_state", "open"
        else:
            mode, relation, value = GoalMode.OBSERVE, "window_state", "open"
    elif subject_kind == "application":
        mode, relation, value = GoalMode.ACT, "launch_state", "opened"
    elif subject_kind in {"network_measurement", "measurement"} or "speed" in rec.capability_id:
        mode, relation, value = GoalMode.OBSERVE, "download_speed", "measured"
    elif subject_kind in {"file", "directory"}:
        if rec.spec.effect_class.value == "observe":
            mode, relation, value = GoalMode.OBSERVE, "file_state", "content"
        else:
            mode, relation, value = GoalMode.ACT, "file_state", "created"
    elif subject_kind == "message":
        mode, relation, value = GoalMode.ACT, "delivery_state", "submitted"
    else:
        mode = GoalMode.ACT if rec.spec.effect_class.value != "observe" else GoalMode.OBSERVE
        relation, value = "", None
    subject = (
        EntityRef(kind=subject_kind, display_name=mention, source="user")
        if subject_kind != "generic"
        else None
    )
    goal = GoalSpec(
        goal_id=goal_id,
        source_text=goal_text[:2000],
        mode=mode,
        subject_class=subject_kind,
        subject=subject,
        desired_relation=relation,
        desired_value=value,
        origin=origin,
    )
    # only attach server-derived evidence for strict, recognized relations
    if relation:
        goal.required_evidence = []  # filled below with registry once goal exists
    return goal


class SemanticIntentExtractor:
    """Local, deterministic semantic classifier over the capability catalog."""

    def extract(
        self,
        goal_text: str,
        *,
        registry: CapabilityRegistry,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
        limit: int = 10,
    ) -> IntentExtraction:
        t0 = time.perf_counter()
        matches = registry.relevant(
            goal_text,
            limit=limit,
            eligible=eligible,
            forbid_dangerous=forbid_dangerous,
        )
        forbidden_set = set(forbidden or ())
        matches = [
            m for m in matches
            if str(m.get("name") or m.get("capability_id") or "") not in forbidden_set
        ]
        extraction = IntentExtraction(source="semantic", candidates=matches)
        if not matches:
            extraction.decision = IntentDecision.SOCIAL if len(_tokens(goal_text)) <= 3 else IntentDecision.INFORMATION
            extraction.confidence = 0.0
            extraction.goals = [
                GoalSpec(goal_id="g1", source_text=goal_text[:2000], mode=GoalMode.CONVERSATION, origin="legacy")
            ]
            extraction.latency_ms = (time.perf_counter() - t0) * 1000.0
            return extraction
        top = matches[0]
        top_id = str(top.get("capability_id") or top.get("name") or "")
        top_score = float(top.get("score") or 0.0)
        second_score = float(matches[1].get("score") or 0.0) if len(matches) > 1 else 0.0
        rec = registry.get(top_id)
        extraction.confidence = top_score
        # Respect explicit negation or how-to / explanatory mood: never propose a mutation.
        if _NEGATION_MOOD_RE.search(goal_text) or _EXPLANATORY_MOOD_RE.search(goal_text):
            extraction.decision = IntentDecision.INFORMATION
            extraction.goals = [
                GoalSpec(goal_id="g1", source_text=goal_text[:2000], mode=GoalMode.EXPLAIN, origin="legacy")
            ]
            extraction.latency_ms = (time.perf_counter() - t0) * 1000.0
            return extraction
        # Re-rank near-ties (or zero-overlap hash winners) in hashed lexical fallback using real
        # non-stopword capability ID hits, preferring an action whose prerequisite matches a tied observer.
        if (
            len(matches) > 1
            and (
                top_score < 0.35
                or not _shared_capability_tokens(goal_text, rec)
                or (top_score - second_score <= 0.08)
            )
        ):
            ranked = []
            top_cands = []
            for idx, m in enumerate(matches[:6]):
                cid = str(m.get("capability_id") or m.get("name") or "")
                cand_rec = registry.get(cid)
                sc = float(m.get("score") or 0.0)
                if cand_rec is None or sc < _MARGIN_SCORE_FLOOR:
                    continue
                id_hits = _id_token_hits(goal_text, cand_rec)
                shared = len(_shared_capability_tokens(goal_text, cand_rec))
                if shared > 0:
                    top_cands.append((cand_rec, id_hits, shared, sc, -idx, m))
            # If one tied candidate is a mutating/control action that *requires* what another tied observer produces,
            # prefer the action (e.g. "close running X" -> system.close_app over system.apps_running).
            obs_produces: set[str] = set()
            for cand_rec, id_hits, *_ in top_cands:
                if cand_rec.spec.effect_class.value == "observe" and id_hits >= 1:
                    obs_produces.update(cand_rec.spec.produces or ())
            for cand_rec, id_hits, shared, sc, neg_idx, m in top_cands:
                is_action_over_prereq = (
                    1
                    if (
                        cand_rec.spec.effect_class.value != "observe"
                        and id_hits >= 1
                        and (set(cand_rec.spec.requires or ()) & obs_produces)
                    )
                    else 0
                )
                ranked.append((is_action_over_prereq, id_hits, shared, sc, neg_idx, m, cand_rec))
            if ranked:
                ranked.sort(reverse=True)
                _, best_id_hits, best_shared, best_sc, _, best_m, best_rec = ranked[0]
                if best_shared > 0 and (
                    not rec
                    or not _shared_capability_tokens(goal_text, rec)
                    or best_id_hits > _id_token_hits(goal_text, rec)
                    or ranked[0][0] == 1
                ):
                    top = best_m
                    top_id = str(top.get("capability_id") or top.get("name") or "")
                    top_score = best_sc
                    rec = best_rec
                    extraction.confidence = top_score
                    # Compare margin only against genuine lexical contenders (not pure hash noise).
                    second_score = max(
                        (
                            float(m.get("score") or 0.0)
                            for m in matches
                            if str(m.get("capability_id") or m.get("name") or "") != top_id
                            and (registry.get(str(m.get("capability_id") or m.get("name") or "")) is not None)
                            and bool(_shared_capability_tokens(goal_text, registry.get(str(m.get("capability_id") or m.get("name") or ""))))  # type: ignore[arg-type]
                        ),
                        default=0.0,
                    )
        shared_top = _shared_capability_tokens(goal_text, rec) if rec is not None else set()
        id_top_hits = _id_token_hits(goal_text, rec) if rec is not None else 0
        # Always measure margin against genuine lexical contenders (never pure hash collisions).
        lexical_second = max(
            (
                float(m.get("score") or 0.0)
                for m in matches
                if str(m.get("capability_id") or m.get("name") or "") != top_id
                and (registry.get(str(m.get("capability_id") or m.get("name") or "")) is not None)
                and bool(_shared_capability_tokens(goal_text, registry.get(str(m.get("capability_id") or m.get("name") or ""))))  # type: ignore[arg-type]
            ),
            default=0.0,
        )
        second_score = lexical_second
        # Guard against hash-fallback noise on short greetings (e.g. "helo" -> whatsapp.send).
        if rec is None or not shared_top:
            extraction.decision = IntentDecision.SOCIAL if len(_tokens(goal_text)) <= 4 else IntentDecision.INFORMATION
            extraction.goals = [
                GoalSpec(goal_id="g1", source_text=goal_text[:2000], mode=GoalMode.CONVERSATION, origin="legacy")
            ]
            extraction.latency_ms = (time.perf_counter() - t0) * 1000.0
            return extraction
        strong_margin = (
            top_score >= _MARGIN_SCORE_FLOOR
            and bool(shared_top)
            and (
                (second_score <= 0.0)
                or (top_score >= _MARGIN_RATIO_THRESHOLD * second_score)
                or (top_score - second_score >= _MARGIN_DIFF_THRESHOLD)
                or (id_top_hits >= 1)
            )
        )
        if top_score < _ACTION_SCORE_THRESHOLD and not strong_margin:
            extraction.decision = IntentDecision.SOCIAL if len(_tokens(goal_text)) <= 4 else IntentDecision.INFORMATION
            extraction.goals = [
                GoalSpec(goal_id="g1", source_text=goal_text[:2000], mode=GoalMode.CONVERSATION, origin="legacy")
            ]
            extraction.latency_ms = (time.perf_counter() - t0) * 1000.0
            return extraction
        # Ambiguity: two top candidates with near-equal score and different effects.
        contenders = [m for m in matches[1:3] if top_score - float(m.get("score") or 0.0) <= _AMBIGUITY_MARGIN]
        top_effect = rec.spec.effect_class.value
        conflicting = []
        top_requires = set(rec.spec.requires or ())
        for m in contenders:
            other = registry.get(str(m.get("capability_id") or m.get("name") or ""))
            if other is None or other.spec.effect_class.value == top_effect:
                continue
            # Ignore pure hash-collision contenders with zero real content overlap.
            if not _shared_capability_tokens(goal_text, other):
                continue
            # If the top capability matched an explicit token in its own ID while the contender didn't,
            # the top capability is strictly more specific.
            if id_top_hits > 0 and _id_token_hits(goal_text, other) == 0:
                continue
            # An observer that literally produces a prerequisite required by the top
            # capability is a supporting step, not a competing effect.
            if other.spec.effect_class.value == "observe" and (set(other.spec.produces or ()) & top_requires):
                continue
            conflicting.append(other.capability_id)
        goal = _semantic_goal_from_capability(
            goal_text, "g1", rec, top_score,
            eligible=eligible, forbidden=forbidden, forbid_dangerous=forbid_dangerous,
        )
        if goal.desired_relation:
            goal.required_evidence = _desired_evidence_for(goal, registry)
        wants_change = goal.mode in {GoalMode.ACT, GoalMode.CONTROL}
        if conflicting and wants_change:
            extraction.clarification_needed = True
            extraction.clarification_question = (
                f"The request could mean {top_id} or {conflicting[0]}. Which effect do you want?"
            )
            extraction.decision = IntentDecision.INFORMATION
        elif (
            goal.subject_class not in {"generic", "network_measurement", "measurement", "system_power"}
            and not (goal.subject and (goal.subject.display_name or "").strip())
            and not (
                goal.mode is GoalMode.OBSERVE
                and bool(set(_tokens(goal_text)) & {"list", "all", "running", "installed", "open"})
            )
        ):
            extraction.clarification_needed = True
            extraction.clarification_question = "Which application, file or item do you mean?"
            extraction.decision = IntentDecision.INFORMATION
        elif wants_change:
            extraction.decision = IntentDecision.CHANGE
        else:
            extraction.decision = IntentDecision.INFORMATION
        if extraction.decision in {IntentDecision.INFORMATION, IntentDecision.SOCIAL} and wants_change:
            # Uncertain change request -> keep as observe-only, do not mutate.
            goal.mode = GoalMode.OBSERVE
            goal.required_evidence = _desired_evidence_for(goal, registry)
        extraction.goals = [goal]
        extraction.latency_ms = (time.perf_counter() - t0) * 1000.0
        return extraction


class ModelIntentExtractor:
    """Schema-constrained model-driven intent extraction (D07 authoritative mode)."""

    def __init__(self, models: Any, *, timeout: float = 20.0) -> None:
        self.models = models
        self.timeout = timeout
        self._semantic = SemanticIntentExtractor()

    def _prompt(
        self,
        goal_text: str,
        matches: Sequence[Mapping[str, Any]],
        *,
        context_lines: Sequence[str] = (),
        clarification_hint: str = "",
    ) -> tuple[str, str]:
        system = (
            "You classify one user request for JARVIS ONE. Output ONLY valid JSON matching the schema. "
            "Decide whether the user wants information, instructions, a real change, a continuation, a cancellation, "
            "a hypothetical answer, or social conversation. Distinguish 'how would I remove it?', 'is it installed?', "
            "'remove it' and 'do not remove it'. Use only the candidate capabilities shown; never invent tools, "
            "never claim an action was performed, never grant permissions. Extract each concrete goal with its "
            "subject kind, subject mention, desired relation and desired value (for software installation_state use "
            "present/absent; for window_state use closed/open; for download_speed use measured). "
            "If the target is ambiguous or missing, set clarification_needed=true and ask one targeted question."
        )
        lines = ["Candidate capabilities:"]
        for m in matches[:10]:
            meta = m.get("metadata") or {}
            lines.append(
                f"- {meta.get('capability_id') or m.get('name')}: {str(meta.get('description') or m.get('description') or '')[:160]} "
                f"[effect={meta.get('effect_class')}, produces={meta.get('produces')}]"
            )
        if context_lines:
            lines.append("Recent same-session context:")
            lines.extend(f"- {line[:200]}" for line in list(context_lines)[-4:])
        if clarification_hint:
            lines.append(f"Clarification context: {clarification_hint[:200]}")
        lines.append(f"User request: {goal_text}")
        return system, "\n".join(lines)

    async def extract(
        self,
        goal_text: str,
        *,
        registry: CapabilityRegistry,
        ctx: Optional[RunContext] = None,
        backend: Optional[str] = None,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
        context_lines: Sequence[str] = (),
    ) -> IntentExtraction:
        t0 = time.perf_counter()
        matches = registry.relevant(goal_text, limit=10, eligible=eligible, forbid_dangerous=forbid_dangerous)
        forbidden_set = set(forbidden or ())
        matches = [m for m in matches if str(m.get("name") or "") not in forbidden_set]
        system, prompt = self._prompt(goal_text, matches, context_lines=context_lines)
        errors: list[str] = []
        try:
            import asyncio

            res = await asyncio.wait_for(
                self.models.generate(
                    prompt,
                    system=system,
                    temperature=0.0,
                    max_tokens=512,
                    backend=backend,
                    json_schema=INTENT_SCHEMA,
                    smart=False,
                    task_hint="intent",
                ),
                timeout=self.timeout,
            )
            parsed = res.get("parsed")
            if parsed is None:
                parsed = json.loads(str(res.get("content") or "{}"))
            proposal = IntentProposal.model_validate(parsed)
        except Exception as exc:  # noqa: BLE001 - fall back to semantic extraction
            errors.append(f"{type(exc).__name__}: {exc}"[:240])
            fallback = self._semantic.extract(
                goal_text,
                registry=registry,
                eligible=eligible,
                forbidden=forbidden,
                forbid_dangerous=forbid_dangerous,
            )
            fallback.validation_errors = errors
            fallback.source = "semantic_fallback"
            fallback.latency_ms = (time.perf_counter() - t0) * 1000.0
            return fallback
        goals: list[GoalSpec] = []
        for idx, prop in enumerate(proposal.goals, start=1):
            goals.append(self._goal_from_proposal(goal_text, f"g{idx}", prop, registry))
        if not goals and proposal.decision not in {IntentDecision.SOCIAL, IntentDecision.INFORMATION}:
            goals.append(GoalSpec(goal_id="g1", source_text=goal_text[:2000], mode=GoalMode.CONVERSATION, origin="model"))
        verdict = IntentExtraction(
            source="model",
            decision=proposal.decision,
            goals=goals,
            direct_reply=proposal.direct_reply,
            confidence=float(proposal.confidence),
            clarification_needed=bool(proposal.clarification_needed),
            clarification_question=proposal.clarification_question,
            candidates=matches,
            provider=str(res.get("backend") or ""),
            model=str(res.get("model") or ""),
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            validation_errors=errors,
        )
        # Low-confidence change requests must clarify rather than mutate.
        if (
            any(g.mode in {GoalMode.ACT, GoalMode.CONTROL} for g in goals)
            and verdict.confidence < 0.55
            and not verdict.clarification_needed
        ):
            verdict.clarification_needed = True
            verdict.clarification_question = "Can you confirm exactly what you want changed?"
        return verdict

    def _goal_from_proposal(
        self,
        goal_text: str,
        goal_id: str,
        prop: GoalProposal,
        registry: CapabilityRegistry,
    ) -> GoalSpec:
        mode = GoalMode.EXPLAIN if prop.hypothetical else prop.mode
        subject_kind = prop.subject_kind or "generic"
        mention = (prop.subject_mention or "").strip()
        subject = (
            EntityRef(kind=subject_kind, display_name=mention, source="model")
            if subject_kind != "generic"
            else None
        )
        goal = GoalSpec(
            goal_id=prop.goal_id or goal_id,
            source_text=goal_text[:2000],
            mode=mode,
            subject_class=subject_kind,
            subject=subject,
            desired_relation=prop.desired_relation[:64],
            desired_value=prop.desired_value,
            constraints=dict(prop.constraints or {}),
            origin="model",
        )
        if mode in {GoalMode.ACT, GoalMode.CONTROL, GoalMode.SCHEDULE}:
            goal.required_evidence = _desired_evidence_for(goal, registry)
        return goal


class IntentRouter:
    """Chooses shadow vs authoritative extraction and records shadow comparisons."""

    def __init__(
        self,
        *,
        mode: str = "shadow",
        semantic: Optional[SemanticIntentExtractor] = None,
        model_extractor: Optional[ModelIntentExtractor] = None,
    ) -> None:
        self.mode = str(mode or "shadow").lower()
        self.semantic = semantic or SemanticIntentExtractor()
        self.model_extractor = model_extractor

    def extract_shadow(
        self,
        goal_text: str,
        *,
        registry: CapabilityRegistry,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
    ) -> IntentExtraction:
        return self.semantic.extract(
            goal_text,
            registry=registry,
            eligible=eligible,
            forbidden=forbidden,
            forbid_dangerous=forbid_dangerous,
        )

    async def extract_authoritative(
        self,
        goal_text: str,
        *,
        registry: CapabilityRegistry,
        models: Any = None,
        ctx: Optional[RunContext] = None,
        backend: Optional[str] = None,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
        context_lines: Sequence[str] = (),
        allow_model: bool = False,
    ) -> IntentExtraction:
        if allow_model and models is not None and self.model_extractor is not None:
            return await self.model_extractor.extract(
                goal_text,
                registry=registry,
                ctx=ctx,
                backend=backend,
                eligible=eligible,
                forbidden=forbidden,
                forbid_dangerous=forbid_dangerous,
                context_lines=context_lines,
            )
        return self.semantic.extract(
            goal_text,
            registry=registry,
            eligible=eligible,
            forbidden=forbidden,
            forbid_dangerous=forbid_dangerous,
        )

    @staticmethod
    def compare_with_legacy(
        extraction: IntentExtraction,
        *,
        legacy_intent: str,
        legacy_steps: Sequence[Any],
        legacy_source: str = "",
    ) -> dict[str, Any]:
        semantic_intent = extraction.intent
        legacy_tools = [str(getattr(s, "tool", "") or "") for s in legacy_steps or ()]
        top_caps = [str(c.get("capability_id") or c.get("name") or "") for c in extraction.candidates[:3]]
        agreed = (semantic_intent == legacy_intent) or (
            semantic_intent == "action" and bool(legacy_steps) and any(t in top_caps for t in legacy_tools)
        )
        return {
            "legacy_intent": legacy_intent,
            "legacy_source": legacy_source,
            "legacy_tools": legacy_tools[:5],
            "semantic_intent": semantic_intent,
            "semantic_decision": extraction.decision.value,
            "confidence": round(float(extraction.confidence), 4),
            "top_capabilities": top_caps,
            "goals": [
                {
                    "goal_id": g.goal_id,
                    "mode": g.mode.value,
                    "subject_class": g.subject_class,
                    "target": (g.subject.display_name if g.subject else ""),
                    "relation": g.desired_relation,
                    "value": g.desired_value,
                }
                for g in extraction.goals[:4]
            ],
            "agree": agreed,
            "clarification_needed": extraction.clarification_needed,
        }
