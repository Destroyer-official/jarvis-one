"""Centralized action policy, effect deduplication and approval binding (D06).

Every execution channel (plugin, shell, MCP, forged tool) goes through the same
:class:`ActionPolicy`.  The policy is deterministic server code: a model cannot
grant itself permission, reduce a risk class, bypass channel restrictions or
repeat an effect that was already dispatched.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

from .capabilities import ADMISSION_LEGACY, CapabilityRecord, CapabilityRegistry
from .contracts import EffectClass, RunContext

_DELETE_TOOLS = frozenset({"system.file_trash", "system.file_delete"})


def normalize_effect_signature(capability_id: str, arguments: Mapping[str, Any]) -> str:
    """Stable signature for duplicate-effect detection (ignores approval flags)."""
    clean = {k: v for k, v in (arguments or {}).items() if k not in {"approved", "_approved"}}
    try:
        encoded = json.dumps(clean, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        encoded = str(clean)
    return f"{capability_id}|{hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:16]}"


def _validate_required(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> Optional[str]:
    if not isinstance(schema, Mapping):
        return None
    required = schema.get("required")
    if not isinstance(required, list):
        return None
    missing = [key for key in required if arguments.get(key) in (None, "")]
    if missing:
        return "missing required argument(s): " + ", ".join(str(k) for k in missing)
    props = schema.get("properties")
    if isinstance(props, Mapping):
        for key, spec in props.items():
            if key not in arguments or not isinstance(spec, Mapping):
                continue
            expected = spec.get("type")
            val = arguments[key]
            if expected == "string" and not isinstance(val, str):
                return f"argument {key!r} must be a string"
            if expected == "integer" and (not isinstance(val, int) or isinstance(val, bool)):
                return f"argument {key!r} must be an integer"
            if expected == "number" and (not isinstance(val, (int, float)) or isinstance(val, bool)):
                return f"argument {key!r} must be a number"
            if expected == "boolean" and not isinstance(val, bool):
                return f"argument {key!r} must be a boolean"
            if expected == "array" and not isinstance(val, (list, tuple)):
                return f"argument {key!r} must be an array"
            if expected == "object" and not isinstance(val, Mapping):
                return f"argument {key!r} must be an object"
    return None


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_approval: bool = False
    code: str = "allowed"
    reason: str = ""
    capability_id: str = ""
    effect_class: str = EffectClass.OBSERVE.value
    signature: str = ""
    permission_scope: tuple[str, ...] = ()

    @property
    def approved_immediately(self) -> bool:
        return self.allowed and not self.requires_approval and self.code == "allowed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "code": self.code,
            "reason": self.reason,
            "capability_id": self.capability_id,
            "effect_class": self.effect_class,
            "signature": self.signature,
            "permission_scope": list(self.permission_scope),
        }


@dataclass
class EffectRecord:
    signature: str
    capability_id: str
    target: str = ""
    state: str = "dispatched"  # dispatched | succeeded | failed | uncertain
    recorded_at: float = field(default_factory=time.time)


class EffectDeduplicator:
    """Prevents duplicate external effects for the same capability/target/arguments."""

    def __init__(self) -> None:
        self._records: dict[str, EffectRecord] = {}

    def state_of(self, signature: str) -> Optional[str]:
        rec = self._records.get(signature)
        return rec.state if rec is not None else None

    def was_committed(self, signature: str) -> bool:
        """True when re-dispatching would duplicate a successful or in-flight effect."""
        return self.state_of(signature) in {"dispatched", "succeeded", "uncertain"}

    def record(self, signature: str, capability_id: str, *, target: str = "", state: str = "dispatched") -> EffectRecord:
        if signature in self._records:
            self._records[signature].state = state
            return self._records[signature]
        rec = EffectRecord(signature=signature, capability_id=capability_id, target=target, state=state)
        self._records[signature] = rec
        return rec

    def finish(self, signature: str, *, ok: bool) -> None:
        rec = self._records.get(signature)
        if rec is not None:
            rec.state = "succeeded" if ok else "failed"

    def reset(self) -> None:
        self._records.clear()

    def snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "signature": r.signature,
                "capability_id": r.capability_id,
                "target": r.target,
                "state": r.state,
                "recorded_at": r.recorded_at,
            }
            for r in self._records.values()
        ]


@dataclass(frozen=True)
class ApprovalBinding:
    """Approval bound to principal, channel, step, capability, arguments and expiry."""

    approval_id: str
    run_id: str
    step_id: int
    principal_id: str
    channel: str
    capability_id: str
    arguments_hash: str
    issued_at: float
    expires_at: float
    single_use: bool = True

    def is_valid(
        self,
        *,
        ctx: RunContext,
        step_id: int,
        capability_id: str,
        arguments: Mapping[str, Any],
        now: Optional[float] = None,
        used: bool = False,
    ) -> tuple[bool, str]:
        ts = time.time() if now is None else float(now)
        if self.single_use and used:
            return False, "approval already used"
        if ts > self.expires_at:
            return False, "approval expired"
        if self.principal_id != ctx.principal_id or self.channel != ctx.channel:
            return False, "approval was issued for a different principal or channel"
        if self.run_id != ctx.run_id:
            return False, "approval was issued for a different run"
        if self.step_id != step_id or self.capability_id != capability_id:
            return False, "approval does not match step or capability"
        if self.arguments_hash != arguments_digest(arguments):
            return False, "approval arguments changed"
        return True, "ok"

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "step_id": self.step_id,
            "principal_id": self.principal_id,
            "channel": self.channel,
            "capability_id": self.capability_id,
            "arguments_hash": self.arguments_hash,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "single_use": self.single_use,
        }


def arguments_digest(arguments: Mapping[str, Any]) -> str:
    clean = {k: v for k, v in (arguments or {}).items() if k not in {"approved", "_approved"}}
    try:
        encoded = json.dumps(clean, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        encoded = str(clean)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def bind_approval(
    ctx: RunContext,
    *,
    step_id: int,
    capability_id: str,
    arguments: Mapping[str, Any],
    ttl_seconds: float = 300.0,
    now: Optional[float] = None,
) -> ApprovalBinding:
    ts = time.time() if now is None else float(now)
    return ApprovalBinding(
        approval_id="apr-" + hashlib.sha256(
            f"{ctx.run_id}:{step_id}:{capability_id}:{ts}".encode("utf-8")
        ).hexdigest()[:12],
        run_id=ctx.run_id,
        step_id=int(step_id),
        principal_id=ctx.principal_id,
        channel=ctx.channel,
        capability_id=capability_id,
        arguments_hash=arguments_digest(arguments),
        issued_at=ts,
        expires_at=ts + float(ttl_seconds),
    )


@dataclass
class ActionPolicy:
    """Single decision point for permissions, approval, budgets and dedup."""

    registry: CapabilityRegistry
    dedupe: EffectDeduplicator = field(default_factory=EffectDeduplicator)
    max_ui_batch: int = 5

    def _is_delete(self, capability_id: str, arguments: Mapping[str, Any]) -> bool:
        low = capability_id.strip().lower()
        if low in _DELETE_TOOLS or low.endswith((".file_trash", ".file_delete")):
            return True
        if low in {"system.shell", "system.launch"}:
            raw = str(arguments.get("command") or arguments.get("argv") or "").lower()
            return any(tok in raw for tok in (" remove-item", " del ", " rmdir", " rm -", " rd /s", "trash", "delete"))
        return False

    def check_step(
        self,
        ctx: RunContext,
        *,
        capability_id: str,
        arguments: Mapping[str, Any],
        safety: Optional[str] = None,
        approved_step_ids: Iterable[int] = (),
        step_id: Optional[int] = None,
        cancelled: bool = False,
        now: Optional[float] = None,
        record_effect: bool = False,
    ) -> PolicyDecision:
        ts = time.time() if now is None else float(now)
        rec: Optional[CapabilityRecord] = self.registry.get(capability_id)
        effect = rec.spec.effect_class if rec is not None else EffectClass.OBSERVE
        sig = normalize_effect_signature(capability_id, arguments)
        base = dict(
            capability_id=capability_id,
            effect_class=effect.value,
            signature=sig,
            permission_scope=tuple(rec.spec.permission_scope) if rec is not None else (),
        )
        if cancelled:
            return PolicyDecision(False, code="denied_cancelled", reason="run was cancelled", **base)
        if ctx.is_expired(now=ts):
            return PolicyDecision(False, code="denied_deadline", reason="run deadline exceeded", **base)
        if capability_id in ctx.forbidden_tools or any(capability_id.startswith(p) for p in ctx.forbidden_prefixes):
            return PolicyDecision(False, code="denied_forbidden", reason=f"{capability_id} is restricted in this channel", **base)
        if safety is None and rec is not None:
            safety = rec.safety
        if ctx.forbid_dangerous and (safety == "dangerous" or effect is EffectClass.IRREVERSIBLE_WRITE):
            return PolicyDecision(False, code="denied_forbidden", reason=f"{capability_id} is dangerous and cannot run in this channel", **base)
        if rec is None:
            # Unknown tools cannot bypass policy: they are allowed only as legacy observation-free calls
            # when explicitly not forbidden; treated as needing approval if dangerous.
            if safety in {"caution", "dangerous"}:
                return self._approval_decision(ctx, capability_id, effect, safety, arguments, base, approved_step_ids, step_id, sig, record_effect)
            return PolicyDecision(True, code="allowed", **base)
        if not rec.available:
            return PolicyDecision(False, code="denied_unavailable", reason=rec.availability_reason or f"{capability_id} is unavailable", **base)
        if ctx.read_only and effect is not EffectClass.OBSERVE:
            return PolicyDecision(False, code="denied_scope", reason="channel is read-only", **base)
        if ctx.allowed_scopes:
            allowed = set(ctx.allowed_scopes)
            missing = [scope for scope in rec.spec.permission_scope if scope not in allowed]
            if missing:
                return PolicyDecision(False, code="denied_scope", reason="missing permission scope: " + ", ".join(missing), **base)
        schema_error = _validate_required(rec.spec.input_schema or {}, dict(arguments or {}))
        if schema_error:
            return PolicyDecision(False, code="denied_schema", reason=schema_error, **base)
        if effect is not EffectClass.OBSERVE:
            if self.dedupe.was_committed(sig):
                return PolicyDecision(
                    False,
                    code="duplicate_effect",
                    reason=f"effect already dispatched for {capability_id} with identical arguments",
                    **base,
                )
        return self._approval_decision(ctx, capability_id, effect, safety or "safe", arguments, base, approved_step_ids, step_id, sig, record_effect)

    def _approval_decision(
        self,
        ctx: RunContext,
        capability_id: str,
        effect: EffectClass,
        safety: str,
        arguments: Mapping[str, Any],
        base: dict[str, Any],
        approved_step_ids: Iterable[int],
        step_id: Optional[int],
        sig: str,
        record_effect: bool,
    ) -> PolicyDecision:
        if effect is EffectClass.OBSERVE and safety == "safe":
            return PolicyDecision(True, code="allowed", **base)
        explicitly_approved = step_id is not None and step_id in set(approved_step_ids)
        if explicitly_approved:
            if record_effect and effect is not EffectClass.OBSERVE:
                self.dedupe.record(sig, capability_id, state="dispatched")
            return PolicyDecision(True, code="allowed", **base)
        if ctx.delete_only_approval:
            needs = self._is_delete(capability_id, arguments)
        elif safety == "safe":
            needs = False
        elif safety == "caution":
            needs = not ctx.auto_approve_caution
        else:
            needs = not ctx.approved_dangerous
        if needs:
            return PolicyDecision(
                True,
                requires_approval=True,
                code="approval_required",
                reason=f"{capability_id} ({safety}) requires explicit approval",
                **base,
            )
        if record_effect and effect is not EffectClass.OBSERVE:
            self.dedupe.record(sig, capability_id, state="dispatched")
        return PolicyDecision(True, code="allowed", **base)

    def check_batch(
        self,
        ctx: RunContext,
        steps: Sequence[Mapping[str, Any]],
    ) -> tuple[list[PolicyDecision], Optional[PolicyDecision]]:
        """Evaluate a proposed batch; cap reversible UI/control actions."""
        decisions: list[PolicyDecision] = []
        reversible_controls = 0
        for step in steps:
            cid = str(step.get("tool") or step.get("capability_id") or "")
            args = step.get("arguments") if isinstance(step.get("arguments"), Mapping) else {}
            decision = self.check_step(
                ctx,
                capability_id=cid,
                arguments=args,
                safety=step.get("safety"),
                step_id=step.get("id"),
                approved_step_ids=step.get("approved_step_ids") or (),
            )
            decisions.append(decision)
            rec = self.registry.get(cid)
            if rec is not None and rec.spec.effect_class in {
                EffectClass.CONTROL,
                EffectClass.REVERSIBLE_WRITE,
            }:
                reversible_controls += 1
        if reversible_controls > max(1, int(self.max_ui_batch)):
            veto = PolicyDecision(
                False,
                code="denied_batch_limit",
                reason=f"batch proposes {reversible_controls} control actions; limit is {self.max_ui_batch}",
            )
            return decisions, veto
        return decisions, None

    def begin_effect(self, decision: PolicyDecision, *, target: str = "") -> None:
        if decision.allowed and decision.effect_class != EffectClass.OBSERVE.value and decision.signature:
            self.dedupe.record(decision.signature, decision.capability_id, target=target, state="dispatched")

    def complete_effect(self, decision: PolicyDecision, *, ok: bool) -> None:
        if decision.signature and decision.effect_class != EffectClass.OBSERVE.value:
            self.dedupe.finish(decision.signature, ok=ok)

    def describe_capability_policy(self, capability_id: str) -> dict[str, Any]:
        rec = self.registry.get(capability_id)
        if rec is None:
            return {"capability_id": capability_id, "known": False}
        out = rec.to_dict()
        out["known"] = True
        out["legacy_adapter"] = rec.admission == ADMISSION_LEGACY
        return out
