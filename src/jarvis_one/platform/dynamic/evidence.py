"""Evidence ledger, trusted predicates, outcomes and shared response formatting (D03/D04).

A successful tool call only proves its *declared effect*.  :class:`EvidenceLedger`
stores immutable observations extracted from tool results; :class:`GoalBinder`
attaches a trusted success predicate to a goal (never taken from the model);
:class:`EvidenceEvaluator` decides the outcome state from evidence, not from a
return code or a phrase in the user request.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from .capabilities import CapabilityRegistry, CapabilityRecord
from .contracts import (
    Authority,
    CapabilityGap,
    Completeness,
    EffectClass,
    EvidenceType,
    GoalMode,
    GoalSpec,
    Observation,
    Outcome,
    OutcomeState,
    RunContext,
)

_REDACT_KEYS = frozenset(
    {
        "uninstall",
        "uninstall_string",
        "uninstallstring",
        "token",
        "secret",
        "password",
        "api_key",
        "authorization",
        "image_b64",
        "cookie",
        "cookies",
        "private",
        "content",
        "body",
        "message",
        "text",
        "code",
    }
)


def _iso(ts: Optional[float]) -> str:
    if ts is None:
        return "unknown time"
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (TypeError, ValueError, OSError):
        return "unknown time"


def sanitize_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact sensitive keys and truncate large structures."""
    if _depth > 5:
        return "[bounded]"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for idx, (key, item) in enumerate(value.items()):
            if idx >= 48:
                out["..."] = "[truncated]"
                break
            k = str(key)
            if k.casefold() in _REDACT_KEYS:
                out[k] = "[redacted]" if item not in (None, "", [], {}) else item
            else:
                out[k] = sanitize_value(item, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        items = [sanitize_value(v, _depth=_depth + 1) for v in list(value)[:48]]
        if len(value) > 48:
            items.append(f"...({len(value) - 48} more)")
        return items
    if isinstance(value, str) and len(value) > 600:
        return value[:600] + "...(truncated)"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:400]


def result_failure_reason(result: Any) -> Optional[str]:
    """Recognise declared failure shapes in tool results (same rules as kernel)."""
    if not isinstance(result, Mapping):
        return None
    if result.get("allowed") is False and result.get("decision") not in {"approval_required"}:
        return str(result.get("reason") or result.get("decision") or "blocked")
    if result.get("available") is False and (result.get("reason") or result.get("error")):
        return str(result.get("reason") or result.get("error"))
    if result.get("ok") is False:
        rc = result.get("returncode")
        return str(
            result.get("error")
            or result.get("reason")
            or result.get("stderr")
            or (f"returncode={rc}" if rc not in (None, 0) else "tool returned ok=False")
        )
    if result.get("error") and not result.get("ok", True):
        return str(result.get("error"))
    if result.get("is_error") is True:
        return str(result.get("text") or "MCP tool returned an error")
    raw = result.get("text")
    if isinstance(raw, str) and raw.lstrip().startswith("{"):
        try:
            inner = json.loads(raw)
            if isinstance(inner, Mapping) and inner.get("ok") is False:
                return str(inner.get("error") or inner.get("reason") or "MCP tool returned ok=false")
        except Exception:  # noqa: BLE001
            pass
    return None


# ── Ledger ──────────────────────────────────────────────────────────────────


class EvidenceLedger:
    """Append-only observation store for one run."""

    def __init__(self, observations: Optional[Iterable[Observation]] = None) -> None:
        self._items: list[Observation] = []
        self._by_id: dict[str, Observation] = {}
        for obs in observations or ():
            self.add(obs)

    def add(self, observation: Observation) -> Observation:
        if observation.id in self._by_id:
            return self._by_id[observation.id]
        self._items.append(observation)
        self._by_id[observation.id] = observation
        return observation

    def extend(self, observations: Iterable[Observation]) -> list[Observation]:
        return [self.add(obs) for obs in observations]

    def all(self) -> list[Observation]:
        return list(self._items)

    def get(self, observation_id: str) -> Optional[Observation]:
        return self._by_id.get(observation_id)

    def find(
        self,
        evidence_type: Optional[str] = None,
        *,
        tool: Optional[str] = None,
        ok_only: bool = False,
        fresh_within: Optional[float] = None,
        now: Optional[float] = None,
    ) -> list[Observation]:
        rows: list[Observation] = []
        for obs in self._items:
            if evidence_type is not None and obs.evidence_type != evidence_type:
                continue
            if tool is not None and obs.producing_adapter != tool:
                continue
            if ok_only and obs.errors:
                continue
            if fresh_within is not None and not obs.is_fresh(now=now, max_age=fresh_within):
                continue
            rows.append(obs)
        return rows

    def latest(
        self,
        evidence_type: str,
        *,
        tool: Optional[str] = None,
        ok_only: bool = False,
        fresh_within: Optional[float] = None,
        now: Optional[float] = None,
    ) -> Optional[Observation]:
        rows = self.find(
            evidence_type,
            tool=tool,
            ok_only=ok_only,
            fresh_within=fresh_within,
            now=now,
        )
        if not rows:
            return None
        return max(rows, key=lambda o: float(o.collected_at))

    def to_dicts(self) -> list[dict[str, Any]]:
        return [obs.model_dump(mode="json") for obs in self._items]

    @classmethod
    def from_dicts(cls, rows: Iterable[Mapping[str, Any]]) -> "EvidenceLedger":
        ledger = cls()
        for row in rows or ():
            try:
                ledger.add(Observation.model_validate(dict(row)))
            except Exception:  # noqa: BLE001 - skip malformed legacy rows
                continue
        return ledger


# ── Observation recording ───────────────────────────────────────────────────

_AUTHORITY_BY_PREFIX = {
    "system.": Authority.OS_API,
    "automation.": Authority.OS_API,
    "whatsapp.": Authority.PROVIDER,
    "research.": Authority.PROVIDER,
    "memory.": Authority.MEMORY,
    "schedules.": Authority.REGISTRY,
    "forge.": Authority.TOOL,
}


def _authority_for(tool_name: str) -> Authority:
    for prefix, authority in _AUTHORITY_BY_PREFIX.items():
        if tool_name.startswith(prefix):
            return authority
    return Authority.TOOL


def _first_arg(arguments: Mapping[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, (list, tuple)) and val:
            return " ".join(str(v) for v in val)[:200]
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return str(val)
    return ""


def _inventory_complete(result: Mapping[str, Any], limit: int = 200) -> bool:
    if result.get("available") is False:
        return False
    if "complete" in result:
        return bool(result.get("complete")) and result.get("truncated") is not True
    if not isinstance(result.get("apps"), list):
        return False
    if result.get("truncated") is True:
        return False
    # Registry scan returned its cap -> inventory may be incomplete.
    count = result.get("count")
    if isinstance(count, int) and count >= max(int(limit), 1000) - 1 and not result.get("query"):
        return False
    return True


def _extract_observation_value(
    evidence_type: str,
    tool_name: str,
    arguments: Mapping[str, Any],
    result: Mapping[str, Any],
) -> tuple[Any, str, Completeness]:
    """Extract the typed observation value + units + completeness for one evidence type."""
    if evidence_type == EvidenceType.INSTALLED_APP_INVENTORY:
        if isinstance(result.get("apps"), list):
            apps = result["apps"]
        elif isinstance(result.get("candidates"), list):
            apps = result["candidates"]
        elif isinstance(result.get("exact_match"), Mapping):
            apps = [result["exact_match"]]
        else:
            apps = []
        clean = []
        for app in apps[:200]:
            if isinstance(app, Mapping):
                clean.append(
                    {
                        "name": str(app.get("name") or ""),
                        "version": str(app.get("version") or ""),
                        "publisher": str(app.get("publisher") or ""),
                        "id": str(app.get("id") or app.get("package_id") or app.get("registry_key") or ""),
                        "scope": str(app.get("scope") or ""),
                        "architecture": str(app.get("architecture") or ""),
                        "source": str(app.get("source") or result.get("source") or ""),
                        "removal_method": str(app.get("removal_method") or ""),
                    }
                )
        complete = _inventory_complete(result)
        return (
            {
                "query": str(result.get("query") or arguments.get("query") or ""),
                "source": str(result.get("source") or ""),
                "apps": clean,
                "count": len(clean),
                "available": bool(result.get("available", True)),
                "status": str(result.get("status") or ""),
            },
            "applications",
            Completeness.COMPLETE if complete else Completeness.PARTIAL,
        )
    if evidence_type in {EvidenceType.SOFTWARE_REMOVAL_RECEIPT, EvidenceType.SOFTWARE_REMOVAL_VERIFIED}:
        pkg = result.get("package") if isinstance(result.get("package"), Mapping) else {}
        verification = result.get("verification") if isinstance(result.get("verification"), Mapping) else {}
        v_status = str(verification.get("status") or result.get("status") or "")
        return (
            {
                "status": v_status,
                "removed": result.get("removed") is True and v_status == "removed",
                "changed": bool(result.get("changed")),
                "pending_restart": result.get("pending_restart") is True or v_status == "pending_restart",
                "removal_method": str(result.get("removal_method") or ""),
                "reason": str(result.get("reason") or ""),
                "package_id": str(pkg.get("id") or ""),
                "package_name": str(pkg.get("name") or arguments.get("query") or ""),
                "package_version": str(pkg.get("version") or ""),
                "package_scope": str(pkg.get("scope") or ""),
                "sources_checked": verification.get("sources_checked") or [],
                "present_in": list(verification.get("present_in") or []),
                "absent_in": list(verification.get("absent_in") or []),
                "failed_sources": list(verification.get("failed_sources") or []),
                "ok": result.get("ok") is True,
            },
            "",
            Completeness.COMPLETE
            if v_status in {"removed", "already_absent", "still_installed", "pending_restart"}
            else Completeness.UNKNOWN,
        )
    if evidence_type == EvidenceType.RUNNING_WINDOW_LIST:
        rows = result.get("windows") if isinstance(result.get("windows"), list) else result.get("apps")
        rows = rows if isinstance(rows, list) else []
        clean = [
            {
                "pid": w.get("pid"),
                "title": str(w.get("title") or "")[:120],
                "name": str(w.get("name") or w.get("process") or w.get("exe") or w.get("app") or "")[:120],
            }
            for w in rows[:200]
            if isinstance(w, Mapping)
        ]
        complete = bool(result.get("available", True)) and len(rows) < 100
        return ({"windows": clean, "count": len(clean)}, "windows", Completeness.COMPLETE if complete else Completeness.PARTIAL)
    if evidence_type == EvidenceType.RUNNING_PROCESS_LIST:
        rows = result.get("processes") if isinstance(result.get("processes"), list) else []
        clean = [
            {"pid": p.get("pid"), "name": str(p.get("name") or "")[:120]}
            for p in rows[:200]
            if isinstance(p, Mapping)
        ]
        return ({"processes": clean, "count": len(clean)}, "processes", Completeness.COMPLETE)
    if evidence_type in {EvidenceType.WINDOW_CLOSE_RECEIPT, EvidenceType.WINDOW_ABSENT}:
        return (
            {
                "closed": result.get("closed") is True,
                "app": str(result.get("app") or arguments.get("app") or ""),
                "ok": result.get("ok") is not False,
            },
            "",
            Completeness.COMPLETE if "closed" in result else Completeness.UNKNOWN,
        )
    if evidence_type == EvidenceType.APP_OPEN_RECEIPT:
        return (
            {
                "ok": result.get("ok") is not False,
                "target": str(result.get("target") or arguments.get("target") or arguments.get("argv") or ""),
                "name": str(result.get("name") or ""),
                "pid": result.get("pid"),
            },
            "",
            Completeness.COMPLETE,
        )
    if evidence_type == EvidenceType.DOWNLOAD_MEASUREMENT:
        return (
            {
                "ok": result.get("ok") is True,
                "download_mbps": result.get("download_mbps"),
                "source": result.get("source"),
                "measured_at": result.get("measured_at"),
                "method": result.get("method"),
            },
            "Mbps",
            Completeness.COMPLETE if result.get("ok") is True and "download_mbps" in result else Completeness.UNKNOWN,
        )
    if evidence_type == EvidenceType.FILE_WRITTEN:
        return (
            {
                "ok": result.get("ok") is not False,
                "path": str(result.get("path") or arguments.get("path") or arguments.get("dst") or ""),
            },
            "",
            Completeness.COMPLETE,
        )
    if evidence_type == EvidenceType.FILE_LISTING:
        rows = result.get("files") if isinstance(result.get("files"), list) else []
        names = [
            {"name": str(f.get("name") or "")[:160], "is_dir": bool(f.get("is_dir"))}
            for f in rows[:200]
            if isinstance(f, Mapping)
        ]
        return (
            {"path": str(result.get("path") or result.get("folder") or arguments.get("path") or arguments.get("folder") or ""), "files": names, "count": len(names)},
            "entries",
            Completeness.COMPLETE,
        )
    if evidence_type == EvidenceType.FILE_CONTENT:
        content = str(result.get("content") or result.get("text") or "")
        return (
            {
                "ok": result.get("ok") is not False,
                "path": str(result.get("path") or arguments.get("path") or ""),
                "length": len(content),
                "preview": content[:160],
            },
            "characters",
            Completeness.COMPLETE,
        )
    if evidence_type == EvidenceType.DIRECTORY_EXISTS:
        return (
            {"ok": result.get("ok") is not False, "path": str(result.get("path") or arguments.get("path") or "")},
            "",
            Completeness.COMPLETE,
        )
    if evidence_type == EvidenceType.MESSAGE_SUBMISSION_RECEIPT:
        return (
            {
                "ok": result.get("ok") is not False,
                "to": str(result.get("to") or arguments.get("to") or ""),
                "id": str(result.get("id") or result.get("message_id") or result.get("key") or ""),
                "status": str(result.get("status") or ""),
            },
            "receipt",
            Completeness.COMPLETE if result.get("ok") is not False else Completeness.UNKNOWN,
        )
    if evidence_type == EvidenceType.SCHEDULE_PERSISTED:
        return (
            {"ok": result.get("ok") is not False, "id": str(result.get("id") or result.get("job_id") or "")},
            "",
            Completeness.COMPLETE,
        )
    if evidence_type == EvidenceType.RESEARCH_SOURCES:
        sources = result.get("sources") if isinstance(result.get("sources"), list) else []
        return ({"source_count": len(sources), "ok": result.get("ok") is not False}, "sources", Completeness.COMPLETE)
    if evidence_type == EvidenceType.TIME_READING:
        return ({"local_time": result.get("local_time") or result.get("iso") or result.get("utc")}, "", Completeness.COMPLETE)
    if evidence_type == EvidenceType.DISK_USAGE:
        return ({"disks": sanitize_value(result.get("disks") or [])}, "partitions", Completeness.COMPLETE)
    if evidence_type == EvidenceType.SYSTEM_INFO_SNAPSHOT:
        return ({"os": result.get("os"), "cpu": sanitize_value(result.get("cpu")), "memory": sanitize_value(result.get("memory"))}, "", Completeness.COMPLETE)
    if evidence_type == EvidenceType.SCREENSHOT_CAPTURE:
        return ({"path": result.get("path") or result.get("file") or "", "ok": result.get("ok") is not False}, "", Completeness.COMPLETE)
    return (sanitize_value(result), "", Completeness.COMPLETE)


class ObservationRecorder:
    """Turns a tool step result into immutable observations using the capability registry."""

    def __init__(self, registry: CapabilityRegistry) -> None:
        self.registry = registry

    def record_tool_step(
        self,
        *,
        run_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        result: Any,
        step_id: Optional[int] = None,
        collected_at: Optional[float] = None,
        target_override: str = "",
    ) -> list[Observation]:
        ts = time.time() if collected_at is None else float(collected_at)
        rec = self.registry.get(tool_name)
        args = dict(arguments or {})
        failure = result_failure_reason(result)
        result_map = result if isinstance(result, Mapping) else {"value": result}
        evidence_types: list[str] = []
        if rec is not None:
            evidence_types = list(dict.fromkeys([*rec.spec.observes, *rec.spec.produces]))
        if not evidence_types:
            evidence_types = [EvidenceType.GENERIC_TOOL_RESULT]
        target_id = str(target_override or "").strip()
        if not target_id and rec is not None and rec.spec.entity_argument:
            target_id = _first_arg(args, [rec.spec.entity_argument])
        if not target_id:
            target_id = _first_arg(args, ["query", "app", "target", "path", "pid", "to", "name"])
        adapter = tool_name
        observations: list[Observation] = []
        base_complete = Completeness.UNKNOWN if (failure or result_map.get("available") is False) else Completeness.COMPLETE
        for ev_type in evidence_types:
            if failure:
                fail_value: Any = None
                fail_complete = Completeness.UNKNOWN
                if ev_type in {EvidenceType.SOFTWARE_REMOVAL_RECEIPT, EvidenceType.SOFTWARE_REMOVAL_VERIFIED}:
                    fail_value, _, fail_complete = _extract_observation_value(ev_type, tool_name, args, result_map)
                observations.append(
                    Observation(
                        run_id=run_id,
                        evidence_type=ev_type,
                        producing_adapter=adapter,
                        target_id=target_id,
                        collected_at=ts,
                        value=fail_value,
                        authority=_authority_for(tool_name),
                        completeness=fail_complete,
                        errors=[failure[:300]],
                        step_id=step_id,
                    )
                )
                continue
            value, units, completeness = _extract_observation_value(ev_type, tool_name, args, result_map)
            if completeness is Completeness.COMPLETE and base_complete is not Completeness.COMPLETE:
                completeness = base_complete
            observations.append(
                Observation(
                    run_id=run_id,
                    evidence_type=ev_type,
                    producing_adapter=adapter,
                    target_id=target_id,
                    collected_at=ts,
                    value=value,
                    units=units,
                    provenance={"tool": tool_name, "arguments": sanitize_value(args)},
                    authority=_authority_for(tool_name),
                    scope=str(result_map.get("scope") or result_map.get("source") or ""),
                    completeness=completeness,
                    errors=[],
                    step_id=step_id,
                )
            )
        return observations


# ── Predicates ──────────────────────────────────────────────────────────────


@dataclass
class PredicateResult:
    passed: bool
    predicate: str = ""
    reason_code: str = ""
    evidence_ids: tuple[str, ...] = ()
    detail: str = ""
    missing_evidence: tuple[str, ...] = ()
    missing_predicates: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    state_hint: Optional[OutcomeState] = None
    observed_at: Optional[float] = None
    side_effects: tuple[str, ...] = ()


@dataclass
class BoundGoal:
    goal: GoalSpec
    predicate_key: str
    spec: Optional["PredicateSpec"] = None

    @property
    def strict(self) -> bool:
        return self.spec is not None


@dataclass
class EvaluationContext:
    registry: CapabilityRegistry
    ledger: EvidenceLedger
    now: float = field(default_factory=time.time)
    step_records: tuple[Any, ...] = ()
    eligible: Optional[tuple[str, ...]] = None
    forbidden: tuple[str, ...] = ()
    forbid_dangerous: bool = False
    cancelled: bool = False
    waiting: bool = False
    ctx: Optional[RunContext] = None


def _goal_target(goal: GoalSpec) -> str:
    if goal.subject is not None:
        return str(goal.subject.display_name or goal.subject.canonical_id or "").strip()
    return ""


def _norm(value: Any) -> str:
    return str(value if value is not None else "").strip().casefold().replace(" ", "_")


def _app_matches(entry: Mapping[str, Any], target: str) -> bool:
    t = target.strip().casefold().removesuffix(".exe")
    if not t:
        return False
    for key in ("name", "id", "process", "exe", "app", "title"):
        val = str(entry.get(key) or "").strip().casefold().removesuffix(".exe")
        if not val:
            continue
        if val == t:
            return True
        if key in {"name", "title"} and (t in val or val in t):
            return True
    return False


def _match_inventory(apps: Sequence[Mapping[str, Any]], target: str) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    t = target.strip().casefold()
    if not t:
        return [], []
    exact = [
        app for app in apps
        if str(app.get("name") or "").strip().casefold() == t
        or str(app.get("id") or "").strip().casefold() == t
    ]
    if exact:
        return exact, []
    partial = [app for app in apps if t in str(app.get("name") or "").casefold() or str(app.get("name") or "").casefold() in t]
    return [], partial


def _eval_software_installation(goal: GoalSpec, ec: EvaluationContext) -> PredicateResult:
    target = _goal_target(goal)
    if not target:
        return PredicateResult(
            False,
            reason_code="missing_target",
            missing_predicates=("target_identified",),
            open_questions=("Which application do you mean?",),
        )
    fresh = goal.freshness_seconds
    desired_raw = goal.desired_value
    desired_present = _norm(desired_raw) in {"present", "installed", "install", "exists", "available", "true"}
    # If this goal seeks removal and we have a dedicated post-action verification observation,
    # evaluate it first so removed / already_absent / pending_restart / inconsistent are distinct.
    if not desired_present:
        removals = ec.ledger.find(EvidenceType.SOFTWARE_REMOVAL_VERIFIED, fresh_within=fresh, now=ec.now)
        if removals:
            latest = max(removals, key=lambda o: float(o.collected_at))
            rv = latest.value if isinstance(latest.value, Mapping) else {}
            r_status = str(rv.get("status") or "")
            pkg_name = str(rv.get("package_name") or target)
            if r_status == "removed" and rv.get("removed") is True:
                sources = ", ".join(str(s) for s in (rv.get("absent_in") or []) if s)
                suffix = f" (verified absent in: {sources})" if sources else ""
                return PredicateResult(
                    True,
                    reason_code="removed",
                    evidence_ids=(latest.id,),
                    detail=f"{pkg_name} was uninstalled and verified absent{suffix}",
                    observed_at=latest.collected_at,
                    state_hint=OutcomeState.VERIFIED,
                )
            if r_status == "already_absent":
                return PredicateResult(
                    True,
                    reason_code="already_absent",
                    evidence_ids=(latest.id,),
                    detail=f"{pkg_name} was already absent; no uninstall was performed",
                    observed_at=latest.collected_at,
                    state_hint=OutcomeState.ALREADY_SATISFIED,
                )
            if r_status == "pending_restart":
                return PredicateResult(
                    False,
                    reason_code="pending_restart",
                    evidence_ids=(latest.id,),
                    missing_predicates=("software_absent",),
                    detail=f"{pkg_name} removal requires a system restart to complete",
                    observed_at=latest.collected_at,
                    state_hint=OutcomeState.WAITING,
                )
            if r_status == "inconsistent_inventory":
                return PredicateResult(
                    False,
                    reason_code="inconsistent_inventory",
                    evidence_ids=(latest.id,),
                    missing_predicates=("software_absent",),
                    detail=f"inventory sources disagree on {pkg_name} (present in {rv.get('present_in')}, absent in {rv.get('absent_in')})",
                    observed_at=latest.collected_at,
                    state_hint=OutcomeState.UNKNOWN,
                )
            if r_status == "still_installed":
                return PredicateResult(
                    False,
                    reason_code="still_installed",
                    evidence_ids=(latest.id,),
                    missing_predicates=("software_absent",),
                    detail=f"{pkg_name} is still registered as installed after the removal attempt",
                    observed_at=latest.collected_at,
                    state_hint=OutcomeState.FAILED,
                )
            if r_status in {"cancelled", "blocked"}:
                return PredicateResult(
                    False,
                    reason_code=str(rv.get("reason") or r_status),
                    evidence_ids=(latest.id,),
                    missing_predicates=("software_absent",),
                    detail=f"{pkg_name} uninstall was {r_status}: {rv.get('reason') or r_status}",
                    observed_at=latest.collected_at,
                    state_hint=OutcomeState.CANCELLED if r_status == "cancelled" else OutcomeState.BLOCKED,
                )
            if r_status == "unknown":
                return PredicateResult(
                    False,
                    reason_code=str(rv.get("reason") or "removal_outcome_unknown"),
                    evidence_ids=(latest.id,),
                    missing_predicates=("software_absent",),
                    detail=f"{pkg_name} uninstall outcome is unknown and requires reconciliation",
                    observed_at=latest.collected_at,
                    state_hint=OutcomeState.UNKNOWN,
                )
    rows = ec.ledger.find(EvidenceType.INSTALLED_APP_INVENTORY, ok_only=True, fresh_within=fresh, now=ec.now)
    if not rows:
        failed = ec.ledger.find(EvidenceType.INSTALLED_APP_INVENTORY, now=ec.now)
        if failed:
            return PredicateResult(
                False,
                reason_code="inventory_error",
                evidence_ids=tuple(o.id for o in failed[-1:]),
                missing_evidence=(EvidenceType.INSTALLED_APP_INVENTORY,),
                missing_predicates=("authoritative_package_state",),
                detail="the installed-application inventory could not be read",
                state_hint=OutcomeState.UNKNOWN,
            )
        return PredicateResult(
            False,
            reason_code="missing_inventory_observation",
            missing_evidence=(EvidenceType.INSTALLED_APP_INVENTORY,),
            missing_predicates=("authoritative_package_state",),
            detail="no installed-application inventory observation is available",
        )
    obs = max(rows, key=lambda o: float(o.collected_at))
    value = obs.value if isinstance(obs.value, Mapping) else {}
    apps = value.get("apps") if isinstance(value.get("apps"), list) else []
    if obs.completeness is not Completeness.COMPLETE:
        return PredicateResult(
            False,
            reason_code="inventory_incomplete",
            evidence_ids=(obs.id,),
            missing_evidence=(EvidenceType.INSTALLED_APP_INVENTORY,),
            missing_predicates=("authoritative_package_state",),
            detail=f"inventory scope '{obs.scope or value.get('source') or 'unknown'}' is incomplete",
            observed_at=obs.collected_at,
            state_hint=OutcomeState.UNKNOWN,
        )
    exact, partial = _match_inventory(apps, target)
    scope_note = f" in the {value.get('source') or obs.scope or 'registered'} inventory"
    if desired_present:
        if len(exact) == 1:
            app = exact[0]
            name = str(app.get("name") or target)
            version = str(app.get("version") or "").strip()
            return PredicateResult(
                True,
                reason_code="installed",
                evidence_ids=(obs.id,),
                detail=f"{name} {version}".strip() + " is registered as installed",
                observed_at=obs.collected_at,
            )
        if len(exact) > 1:
            return PredicateResult(
                False,
                reason_code="target_ambiguous",
                evidence_ids=(obs.id,),
                missing_predicates=("target_unique",),
                open_questions=(f"Multiple registered packages match {target!r}: " + ", ".join(str(a.get("name")) for a in exact[:4]),),
                observed_at=obs.collected_at,
            )
        if partial:
            names = ", ".join(str(a.get("name")) for a in partial[:4])
            return PredicateResult(
                False,
                reason_code="target_ambiguous",
                evidence_ids=(obs.id,),
                missing_predicates=("target_unique",),
                open_questions=(f"No exact match for {target!r}; similar registered packages: {names}. Which one?",),
                observed_at=obs.collected_at,
            )
        return PredicateResult(
            False,
            reason_code="not_installed",
            evidence_ids=(obs.id,),
            missing_predicates=("software_installed",),
            detail=f"No exact match for {target}{scope_note}",
            observed_at=obs.collected_at,
        )
    # desired absent / removed
    if exact or partial:
        names = ", ".join(str(a.get("name") or target) for a in (exact or partial)[:3])
        return PredicateResult(
            False,
            reason_code="target_ambiguous" if (not exact and len(partial) > 1) else "still_installed",
            evidence_ids=(obs.id,),
            missing_predicates=("software_absent",),
            detail=f"{names} is still registered as installed{scope_note}",
            observed_at=obs.collected_at,
        )
    return PredicateResult(
        True,
        reason_code="absent",
        evidence_ids=(obs.id,),
        detail=f"{target} is not present{scope_note}",
        observed_at=obs.collected_at,
    )


def _eval_window_state(goal: GoalSpec, ec: EvaluationContext) -> PredicateResult:
    target = _goal_target(goal)
    if not target:
        return PredicateResult(
            False,
            reason_code="missing_target",
            missing_predicates=("target_identified",),
            open_questions=("Which application or window do you mean?",),
        )
    desired = _norm(goal.desired_value or "closed")
    lists = ec.ledger.find(EvidenceType.RUNNING_WINDOW_LIST, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
    receipts = ec.ledger.find(EvidenceType.WINDOW_CLOSE_RECEIPT, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
    invoice = max(lists, key=lambda o: float(o.collected_at)) if lists else None
    receipt = max(receipts, key=lambda o: float(o.collected_at)) if receipts else None

    def _window_present(obs: Observation) -> bool:
        val = obs.value if isinstance(obs.value, Mapping) else {}
        windows = val.get("windows") if isinstance(val.get("windows"), list) else []
        return any(_app_matches(w, target) for w in windows if isinstance(w, Mapping))

    if desired in {"closed", "close", "absent", "stopped", "stop", "not_running", "exit", "exited"}:
        if invoice is not None and not _window_present(invoice):
            return PredicateResult(
                True,
                reason_code="window_absent",
                evidence_ids=(invoice.id,),
                detail=f"No running window matching {target}",
                observed_at=invoice.collected_at,
            )
        if receipt is not None:
            val = receipt.value if isinstance(receipt.value, Mapping) else {}
            app = str(val.get("app") or target)
            if val.get("closed") is True and _app_matches({"name": app}, target):
                return PredicateResult(
                    True,
                    reason_code="window_closed_receipt",
                    evidence_ids=(receipt.id,),
                    detail=f"The {app} window closed",
                    observed_at=receipt.collected_at,
                    side_effects=("window_closed",),
                )
            return PredicateResult(
                False,
                reason_code="window_still_open",
                evidence_ids=(receipt.id,),
                missing_predicates=("window_absent",),
                missing_evidence=(EvidenceType.RUNNING_WINDOW_LIST,),
                detail=f"No confirmed window closure for {app}",
                observed_at=receipt.collected_at,
            )
        if invoice is not None and _window_present(invoice):
            return PredicateResult(
                False,
                reason_code="window_still_open",
                evidence_ids=(invoice.id,),
                missing_predicates=("window_absent",),
                detail=f"A window matching {target} is still running",
                observed_at=invoice.collected_at,
            )
        return PredicateResult(
            False,
            reason_code="missing_window_observation",
            missing_evidence=(EvidenceType.RUNNING_WINDOW_LIST,),
            missing_predicates=("window_absent",),
            detail="no window listing or verified close receipt is available",
        )
    if desired in {"open", "running", "opened", "launched"}:
        if invoice is not None and _window_present(invoice):
            return PredicateResult(
                True,
                reason_code="window_open",
                evidence_ids=(invoice.id,),
                detail=f"A window matching {target} is running",
                observed_at=invoice.collected_at,
            )
        opens = ec.ledger.find(EvidenceType.APP_OPEN_RECEIPT, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
        if opens:
            obs = max(opens, key=lambda o: float(o.collected_at))
            val = obs.value if isinstance(obs.value, Mapping) else {}
            if val.get("ok") is not False:
                return PredicateResult(
                    True,
                    reason_code="open_receipt",
                    evidence_ids=(obs.id,),
                    detail=f"Opened {val.get('name') or val.get('target') or target}",
                    observed_at=obs.collected_at,
                    side_effects=("application_opened",),
                )
        return PredicateResult(
            False,
            reason_code="app_not_open",
            missing_evidence=(EvidenceType.RUNNING_WINDOW_LIST,),
            missing_predicates=("application_open",),
            detail=f"No open window matching {target} was observed",
        )
    return PredicateResult(False, reason_code="unsupported_desired_state", detail=f"unsupported window state {desired!r}")


def _eval_download_measurement(goal: GoalSpec, ec: EvaluationContext) -> PredicateResult:
    rows = ec.ledger.find(EvidenceType.DOWNLOAD_MEASUREMENT, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
    valid: list[Observation] = []
    for obs in rows:
        val = obs.value if isinstance(obs.value, Mapping) else {}
        mbps = val.get("download_mbps")
        if (
            val.get("ok") is True
            and isinstance(mbps, (int, float))
            and not isinstance(mbps, bool)
            and 0 < float(mbps) < float("inf")
            and str(val.get("source") or "").strip()
            and str(val.get("measured_at") or "").strip()
        ):
            valid.append(obs)
    if valid:
        obs = max(valid, key=lambda o: float(o.collected_at))
        val = obs.value if isinstance(obs.value, Mapping) else {}
        return PredicateResult(
            True,
            reason_code="measured",
            evidence_ids=(obs.id,),
            detail=f"Download {float(val['download_mbps']):.2f} Mbps ({val.get('source')}, {str(val.get('measured_at'))[:19]} UTC)",
            observed_at=obs.collected_at,
        )
    if rows:
        return PredicateResult(
            False,
            reason_code="invalid_measurement",
            evidence_ids=tuple(o.id for o in rows[-1:]),
            missing_predicates=("download_measurement",),
            missing_evidence=(EvidenceType.DOWNLOAD_MEASUREMENT,),
            detail="the measurement result was incomplete or invalid",
            observed_at=rows[-1].collected_at,
        )
    return PredicateResult(
        False,
        reason_code="missing_measurement",
        missing_predicates=("download_measurement",),
        missing_evidence=(EvidenceType.DOWNLOAD_MEASUREMENT,),
        detail="no download-speed measurement was observed",
    )


def _eval_app_launch(goal: GoalSpec, ec: EvaluationContext) -> PredicateResult:
    rows = ec.ledger.find(EvidenceType.APP_OPEN_RECEIPT, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
    if rows:
        obs = max(rows, key=lambda o: float(o.collected_at))
        val = obs.value if isinstance(obs.value, Mapping) else {}
        name = val.get("name") or val.get("target") or _goal_target(goal)
        return PredicateResult(
            True,
            reason_code="open_receipt",
            evidence_ids=(obs.id,),
            detail=f"Launched {name}".strip(),
            observed_at=obs.collected_at,
            side_effects=("application_opened",),
        )
    windows = ec.ledger.find(EvidenceType.RUNNING_WINDOW_LIST, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
    target = _goal_target(goal)
    if target and windows:
        obs = max(windows, key=lambda o: float(o.collected_at))
        val = obs.value if isinstance(obs.value, Mapping) else {}
        if any(_app_matches(w, target) for w in val.get("windows") or [] if isinstance(w, Mapping)):
            return PredicateResult(True, reason_code="window_open", evidence_ids=(obs.id,), detail=f"{target} is running", observed_at=obs.collected_at)
    return PredicateResult(
        False,
        reason_code="not_launched",
        missing_evidence=(EvidenceType.APP_OPEN_RECEIPT,),
        missing_predicates=("application_opened",),
        detail=f"No launch receipt observed for {target or 'the application'}",
    )


def _eval_file_state(goal: GoalSpec, ec: EvaluationContext) -> PredicateResult:
    target = _goal_target(goal)
    desired = _norm(goal.desired_value or "created")
    fresh = goal.freshness_seconds
    if desired in {"created", "written", "exists", "saved", "content"}:
        for ev_type, ok_key in (
            (EvidenceType.FILE_WRITTEN, "ok"),
            (EvidenceType.DIRECTORY_EXISTS, "ok"),
            (EvidenceType.FILE_CONTENT, "ok"),
        ):
            rows = ec.ledger.find(ev_type, ok_only=True, fresh_within=fresh, now=ec.now)
            for obs in reversed(rows):
                val = obs.value if isinstance(obs.value, Mapping) else {}
                path = str(val.get("path") or "")
                if val.get(ok_key) is False:
                    continue
                if target and path and target.casefold() not in path.casefold():
                    continue
                return PredicateResult(
                    True,
                    reason_code=ev_type,
                    evidence_ids=(obs.id,),
                    detail=f"{path or target} confirmed by {obs.producing_adapter}",
                    observed_at=obs.collected_at,
                    side_effects=(ev_type,),
                )
    return PredicateResult(
        False,
        reason_code="file_evidence_missing",
        missing_evidence=(EvidenceType.FILE_WRITTEN,),
        missing_predicates=("file_state",),
        detail=f"No verification of file state for {target or 'the target file'}",
    )


def _eval_message(goal: GoalSpec, ec: EvaluationContext) -> PredicateResult:
    desired = _norm(goal.desired_value or "submitted")
    if desired in {"delivered", "delivery", "received"}:
        rows = ec.ledger.find(EvidenceType.MESSAGE_DELIVERED, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
        if rows:
            obs = rows[-1]
            return PredicateResult(True, reason_code="delivered", evidence_ids=(obs.id,), detail="Message delivery acknowledged by the provider", observed_at=obs.collected_at)
        return PredicateResult(
            False,
            reason_code="delivery_unobserved",
            missing_evidence=(EvidenceType.MESSAGE_DELIVERED,),
            missing_predicates=("message_delivered",),
            detail="message submission is not delivery confirmation",
        )
    rows = ec.ledger.find(EvidenceType.MESSAGE_SUBMISSION_RECEIPT, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
    if rows:
        obs = max(rows, key=lambda o: float(o.collected_at))
        val = obs.value if isinstance(obs.value, Mapping) else {}
        return PredicateResult(
            True,
            reason_code="submitted",
            evidence_ids=(obs.id,),
            detail=f"Message submitted to {val.get('to') or 'recipient'}".strip(),
            observed_at=obs.collected_at,
            side_effects=("message_submitted",),
        )
    return PredicateResult(
        False,
        reason_code="message_not_submitted",
        missing_evidence=(EvidenceType.MESSAGE_SUBMISSION_RECEIPT,),
        missing_predicates=("message_submitted",),
        detail="no message submission receipt was observed",
    )


@dataclass(frozen=True)
class PredicateSpec:
    key: str
    name: str
    required_evidence: tuple[str, ...]
    evaluator: Callable[[GoalSpec, EvaluationContext], PredicateResult]
    desired_effect_evidence: Mapping[str, str] = field(default_factory=dict)
    default_effect_evidence: str = ""


PREDICATES: dict[str, PredicateSpec] = {
    "software_package:installation_state": PredicateSpec(
        key="software_package:installation_state",
        name="software_installation_state",
        required_evidence=(EvidenceType.INSTALLED_APP_INVENTORY,),
        evaluator=_eval_software_installation,
        desired_effect_evidence={
            "present": EvidenceType.SOFTWARE_INSTALL_RECEIPT,
            "installed": EvidenceType.SOFTWARE_INSTALL_RECEIPT,
            "absent": EvidenceType.SOFTWARE_REMOVAL_VERIFIED,
            "removed": EvidenceType.SOFTWARE_REMOVAL_VERIFIED,
        },
        default_effect_evidence=EvidenceType.SOFTWARE_REMOVAL_VERIFIED,
    ),
    "application_window:window_state": PredicateSpec(
        key="application_window:window_state",
        name="window_running_state",
        required_evidence=(EvidenceType.RUNNING_WINDOW_LIST,),
        evaluator=_eval_window_state,
        desired_effect_evidence={
            "closed": EvidenceType.WINDOW_ABSENT,
            "close": EvidenceType.WINDOW_ABSENT,
            "absent": EvidenceType.WINDOW_ABSENT,
            "stopped": EvidenceType.WINDOW_ABSENT,
            "open": EvidenceType.APP_OPEN_RECEIPT,
            "opened": EvidenceType.APP_OPEN_RECEIPT,
        },
        default_effect_evidence=EvidenceType.WINDOW_ABSENT,
    ),
    "application:launch_state": PredicateSpec(
        key="application:launch_state",
        name="application_launch_state",
        required_evidence=(EvidenceType.APP_OPEN_RECEIPT,),
        evaluator=_eval_app_launch,
        desired_effect_evidence={"open": EvidenceType.APP_OPEN_RECEIPT, "opened": EvidenceType.APP_OPEN_RECEIPT, "launched": EvidenceType.APP_OPEN_RECEIPT},
        default_effect_evidence=EvidenceType.APP_OPEN_RECEIPT,
    ),
    "network_measurement:download_speed": PredicateSpec(
        key="network_measurement:download_speed",
        name="download_measurement",
        required_evidence=(EvidenceType.DOWNLOAD_MEASUREMENT,),
        evaluator=_eval_download_measurement,
        desired_effect_evidence={"measured": EvidenceType.DOWNLOAD_MEASUREMENT},
        default_effect_evidence=EvidenceType.DOWNLOAD_MEASUREMENT,
    ),
    "measurement:download_speed": PredicateSpec(
        key="measurement:download_speed",
        name="download_measurement",
        required_evidence=(EvidenceType.DOWNLOAD_MEASUREMENT,),
        evaluator=_eval_download_measurement,
        default_effect_evidence=EvidenceType.DOWNLOAD_MEASUREMENT,
    ),
    "file:file_state": PredicateSpec(
        key="file:file_state",
        name="file_state",
        required_evidence=(EvidenceType.FILE_WRITTEN,),
        evaluator=_eval_file_state,
        desired_effect_evidence={"created": EvidenceType.FILE_WRITTEN, "written": EvidenceType.FILE_WRITTEN},
        default_effect_evidence=EvidenceType.FILE_WRITTEN,
    ),
    "directory:file_state": PredicateSpec(
        key="directory:file_state",
        name="directory_state",
        required_evidence=(EvidenceType.DIRECTORY_EXISTS,),
        evaluator=_eval_file_state,
        desired_effect_evidence={"created": EvidenceType.DIRECTORY_EXISTS},
        default_effect_evidence=EvidenceType.DIRECTORY_EXISTS,
    ),
    "message:delivery_state": PredicateSpec(
        key="message:delivery_state",
        name="message_state",
        required_evidence=(EvidenceType.MESSAGE_SUBMISSION_RECEIPT,),
        evaluator=_eval_message,
        desired_effect_evidence={"submitted": EvidenceType.MESSAGE_SUBMISSION_RECEIPT, "sent": EvidenceType.MESSAGE_SUBMISSION_RECEIPT},
        default_effect_evidence=EvidenceType.MESSAGE_SUBMISSION_RECEIPT,
    ),
}

_SUBJECT_ALIASES = {
    "software": "software_package",
    "app_package": "software_package",
    "application_package": "software_package",
    "program": "software_package",
    "package": "software_package",
    "software_package": "software_package",
    "window": "application_window",
    "app_window": "application_window",
    "application_window": "application_window",
    "app": "application",
    "application": "application",
    "program_launch": "application",
    "network_measurement": "network_measurement",
    "speed_test": "network_measurement",
    "download_speed": "network_measurement",
    "measurement": "measurement",
    "file": "file",
    "document": "file",
    "directory": "directory",
    "folder": "directory",
    "message": "message",
    "whatsapp": "message",
}

_RELATION_ALIASES = {
    "installation_state": "installation_state",
    "install_state": "installation_state",
    "installed": "installation_state",
    "installation": "installation_state",
    "install": "installation_state",
    "uninstall": "installation_state",
    "uninstallation": "installation_state",
    "removal": "installation_state",
    "remove": "installation_state",
    "presence": "installation_state",
    "running_state": "window_state",
    "window_state": "window_state",
    "window_closed": "window_state",
    "close": "window_state",
    "closed": "window_state",
    "stop": "window_state",
    "launch_state": "launch_state",
    "launched": "launch_state",
    "open": "launch_state",
    "opened": "launch_state",
    "download_speed": "download_speed",
    "speed": "download_speed",
    "throughput": "download_speed",
    "bandwidth": "download_speed",
    "measurement": "download_speed",
    "file_state": "file_state",
    "created": "file_state",
    "written": "file_state",
    "content": "file_state",
    "exists": "file_state",
    "delivery_state": "delivery_state",
    "submission": "delivery_state",
    "submitted": "delivery_state",
    "sent": "delivery_state",
    "delivered": "delivery_state",
}


class GoalBinder:
    """Server-side binding of a goal to a trusted predicate (never model-supplied)."""

    def __init__(self, registry: CapabilityRegistry) -> None:
        self.registry = registry

    def bind(self, goal: GoalSpec) -> BoundGoal:
        subject = _SUBJECT_ALIASES.get(_norm(goal.subject_class), _norm(goal.subject_class))
        relation = _RELATION_ALIASES.get(_norm(goal.desired_relation), _norm(goal.desired_relation))
        key = f"{subject}:{relation}"
        spec = PREDICATES.get(key)
        if spec is None:
            # Generic measurement fallback when relation is download_speed under any measurement class.
            if relation == "download_speed":
                spec = PREDICATES["measurement:download_speed"]
                key = spec.key
        # For launch_state under an application_window subject (close/open follow-up) reuse window predicate.
        if spec is None and subject == "application_window" and relation == "launch_state":
            spec = PREDICATES["application_window:window_state"]
            key = spec.key
        return BoundGoal(goal=goal, predicate_key=spec.key if spec is not None else f"{subject}:generic", spec=spec)


# ── Evaluation ──────────────────────────────────────────────────────────────


@dataclass
class RunEvaluation:
    intent: str = "action"
    outcomes: list[Outcome] = field(default_factory=list)
    overall: OutcomeState = OutcomeState.UNKNOWN
    evaluated_at: float = field(default_factory=time.time)
    strict_goal_count: int = 0
    response_text: str = ""

    @property
    def verified(self) -> bool:
        return self.overall in {OutcomeState.VERIFIED, OutcomeState.ALREADY_SATISFIED}

    def outcome_for(self, goal_id: str) -> Optional[Outcome]:
        return next((o for o in self.outcomes if o.goal_id == goal_id), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "overall": self.overall.value,
            "verified": self.verified,
            "strict_goal_count": self.strict_goal_count,
            "evaluated_at": self.evaluated_at,
            "outcomes": [o.model_dump(mode="json") for o in self.outcomes],
            "response_text": self.response_text,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RunEvaluation":
        outcomes = []
        for row in data.get("outcomes") or []:
            try:
                outcomes.append(Outcome.model_validate(dict(row)))
            except Exception:  # noqa: BLE001
                continue
        try:
            overall = OutcomeState(str(data.get("overall") or "unknown"))
        except ValueError:
            overall = OutcomeState.UNKNOWN
        return cls(
            intent=str(data.get("intent") or "action"),
            outcomes=outcomes,
            overall=overall,
            evaluated_at=float(data.get("evaluated_at") or time.time()),
            strict_goal_count=int(data.get("strict_goal_count") or 0),
            response_text=str(data.get("response_text") or ""),
        )


def _step_get(step: Any, name: str, default: Any = None) -> Any:
    if isinstance(step, Mapping):
        return step.get(name, default)
    return getattr(step, name, default)


def _effect_executed_for(goal: GoalSpec, registry: CapabilityRegistry, step_records: Sequence[Any]) -> bool:
    for step in step_records:
        status = str(_step_get(step, "status", "") or "")
        if status != "done":
            continue
        tool = str(_step_get(step, "tool", "") or "")
        rec = registry.get(tool)
        if rec is not None and rec.spec.effect_class is not EffectClass.OBSERVE:
            return True
    return False


def _step_failure_detail(step_records: Sequence[Any]) -> str:
    failures = [
        f"{_step_get(s, 'tool', '?')}: {_step_get(s, 'error', '')}"
        for s in step_records
        if str(_step_get(s, "status", "")) in {"failed", "skipped"}
    ]
    return "; ".join(failures[-2:])[:300]


def overall_state(outcomes: Sequence[Outcome]) -> OutcomeState:
    if not outcomes:
        return OutcomeState.VERIFIED
    states = [o.state for o in outcomes]
    if all(s in {OutcomeState.VERIFIED, OutcomeState.ALREADY_SATISFIED} for s in states):
        if any(s is OutcomeState.VERIFIED for s in states) or any(o.reason_code not in {"already_in_desired_state"} for o in outcomes):
            return OutcomeState.VERIFIED
        return OutcomeState.ALREADY_SATISFIED
    if all(s is OutcomeState.CANCELLED for s in states):
        return OutcomeState.CANCELLED
    if any(s in {OutcomeState.UNKNOWN} for s in states):
        return OutcomeState.UNKNOWN
    if any(s in {OutcomeState.WAITING} for s in states):
        return OutcomeState.WAITING
    if any(s in {OutcomeState.VERIFIED, OutcomeState.ALREADY_SATISFIED, OutcomeState.PARTIAL} for s in states):
        return OutcomeState.PARTIAL
    if any(s is OutcomeState.BLOCKED for s in states):
        return OutcomeState.BLOCKED
    if all(s is OutcomeState.FAILED for s in states):
        return OutcomeState.FAILED
    return OutcomeState.FAILED


class EvidenceEvaluator:
    """Evaluates bound goals against the evidence ledger and formats honest replies."""

    def __init__(self, registry: CapabilityRegistry, binder: Optional[GoalBinder] = None) -> None:
        self.registry = registry
        self.binder = binder or GoalBinder(registry)

    def evaluate(
        self,
        goals: Sequence[GoalSpec],
        ledger: EvidenceLedger,
        *,
        step_records: Sequence[Any] = (),
        ctx: Optional[RunContext] = None,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Iterable[str] = (),
        forbid_dangerous: bool = False,
        cancelled: bool = False,
        waiting: bool = False,
        intent: str = "action",
        now: Optional[float] = None,
    ) -> RunEvaluation:
        ec = EvaluationContext(
            registry=self.registry,
            ledger=ledger,
            now=time.time() if now is None else float(now),
            step_records=tuple(step_records),
            eligible=tuple(eligible) if eligible is not None else None,
            forbidden=tuple(forbidden),
            forbid_dangerous=bool(forbid_dangerous),
            cancelled=bool(cancelled),
            waiting=bool(waiting),
            ctx=ctx,
        )
        outcomes: list[Outcome] = []
        strict_count = 0
        for goal in goals:
            bound = self.binder.bind(goal)
            if bound.strict:
                strict_count += 1
                result = bound.spec.evaluator(goal, ec)  # type: ignore[union-attr]
                result.predicate = result.predicate or bound.spec.name  # type: ignore[union-attr]
                outcome = self._outcome_from_predicate(goal, bound, result, ec)
            else:
                outcome = self._evaluate_generic(goal, ec)
            outcomes.append(outcome)
        evaluation = RunEvaluation(
            intent=intent,
            outcomes=outcomes,
            overall=overall_state(outcomes),
            evaluated_at=ec.now,
            strict_goal_count=strict_count,
        )
        evaluation.response_text = format_outcome_response(evaluation)
        return evaluation

    def _outcome_from_predicate(
        self,
        goal: GoalSpec,
        bound: BoundGoal,
        result: PredicateResult,
        ec: EvaluationContext,
    ) -> Outcome:
        spec = bound.spec
        assert spec is not None
        base: dict[str, Any] = {
            "goal_id": goal.goal_id,
            "evidence_ids": list(result.evidence_ids),
            "detail": result.detail,
            "observed_at": result.observed_at,
            "side_effects": list(result.side_effects),
            "open_questions": list(result.open_questions),
        }
        if result.passed:
            if result.state_hint is not None:
                return Outcome(**base, state=result.state_hint, reason_code=result.reason_code or "passed")
            if goal.mode in {GoalMode.OBSERVE, GoalMode.EXPLAIN, GoalMode.CONVERSATION}:
                return Outcome(
                    **base,
                    state=OutcomeState.VERIFIED,
                    reason_code=result.reason_code or "observed",
                    satisfied_predicates=[result.predicate],
                )
            # Action goal: distinguish "already in desired state" from an achieved change.
            effect_done = any(
                str(_step_get(s, "status", "")) == "done"
                and (self.registry.get(str(_step_get(s, "tool", "") or "")) is not None)
                and self.registry.get(str(_step_get(s, "tool", "") or "")).spec.effect_class is not EffectClass.OBSERVE  # type: ignore[union-attr]
                for s in ec.step_records
            )
            if effect_done:
                return Outcome(
                    **base,
                    state=OutcomeState.VERIFIED,
                    reason_code=result.reason_code or "effect_verified",
                    satisfied_predicates=[result.predicate],
                )
            return Outcome(
                **base,
                state=OutcomeState.ALREADY_SATISFIED,
                reason_code="already_in_desired_state",
                satisfied_predicates=[result.predicate],
            )
        # Not passed.
        if ec.cancelled:
            return Outcome(**base, state=OutcomeState.CANCELLED, reason_code="cancelled", missing_predicates=list(result.missing_predicates))
        if ec.waiting:
            return Outcome(
                **base,
                state=OutcomeState.WAITING,
                reason_code="awaiting_input",
                missing_predicates=list(result.missing_predicates),
                open_questions=list(result.open_questions) or ["awaiting approval or user input"],
                next_permissible_action="await_for_input",
            )
        if result.state_hint in {
            OutcomeState.WAITING,
            OutcomeState.CANCELLED,
            OutcomeState.BLOCKED,
            OutcomeState.UNKNOWN,
            OutcomeState.FAILED,
        }:
            next_action = {
                OutcomeState.WAITING: "await_for_input",
                OutcomeState.CANCELLED: "cancelled",
                OutcomeState.BLOCKED: "report_blocker",
                OutcomeState.UNKNOWN: "reconcile_state",
                OutcomeState.FAILED: "report_failure",
            }[result.state_hint]
            return Outcome(
                **base,
                state=result.state_hint,
                reason_code=result.reason_code or result.state_hint.value,
                missing_predicates=list(result.missing_predicates),
                next_permissible_action=next_action,
            )
        if result.open_questions and result.reason_code in {"target_ambiguous", "missing_target"}:
            return Outcome(
                **base,
                state=OutcomeState.WAITING,
                reason_code=result.reason_code,
                missing_predicates=list(result.missing_predicates or ("target_unique",)),
                open_questions=list(result.open_questions),
                next_permissible_action="clarify_target",
            )
        if (
            goal.mode in {GoalMode.OBSERVE, GoalMode.EXPLAIN, GoalMode.CONVERSATION}
            and result.evidence_ids
            and result.reason_code in {"not_installed", "still_installed", "window_still_open"}
        ):
            # A question about current state is answered (verified) by a definitive observation,
            # even when the observed state is "not present" or "still running".
            return Outcome(
                **base,
                state=OutcomeState.VERIFIED,
                reason_code=f"observed_{result.reason_code}",
                satisfied_predicates=[result.predicate or "observed_state"],
            )
        desired = _norm(goal.desired_value)
        effect_evidence = spec.desired_effect_evidence.get(desired, spec.default_effect_evidence)
        # An action that already ran and failed is only "blocked" when no alternative exists,
        # otherwise "partial" with an explicit next action.
        failures = [s for s in ec.step_records if str(_step_get(s, "status", "")) in {"failed", "skipped"}]
        failure_detail = _step_failure_detail(ec.step_records)
        if effect_evidence:
            chain = self.registry.resolve_evidence_chain(
                [effect_evidence],
                eligible=ec.eligible,
                forbidden=ec.forbidden,
                forbid_dangerous=ec.forbid_dangerous,
            )
            if not chain.covered:
                gap = chain.gaps[0] if chain.gaps else CapabilityGap(evidence_type=effect_evidence, kind="missing_capability")
                detail = result.detail or gap.detail
                return Outcome(
                    **{**base, "detail": detail},
                    state=OutcomeState.BLOCKED,
                    reason_code=f"{gap.kind}:{effect_evidence}",
                    missing_predicates=list(result.missing_predicates or (effect_evidence,)),
                    next_permissible_action="register_or_enable_capability",
                    open_questions=list(result.open_questions),
                )
            producers = [r.capability_id for r in self.registry.producers_of(effect_evidence)]
            if failures:
                return Outcome(
                    **base,
                    state=OutcomeState.FAILED,
                    reason_code="effect_failed",
                    missing_predicates=list(result.missing_predicates or (effect_evidence,)),
                    detail=f"{result.detail or 'Requested effect not verified'}" + (f" ({failure_detail})" if failure_detail else ""),
                    next_permissible_action=f"repair_with:{','.join(producers[:2])}",
                )
            return Outcome(
                **base,
                state=OutcomeState.PARTIAL,
                reason_code=f"effect_required:{effect_evidence}",
                missing_predicates=list(result.missing_predicates or (effect_evidence,)),
                next_permissible_action=f"execute:{producers[0]}" if producers else "plan_missing_evidence",
            )
        missing = list(result.missing_evidence)
        if missing:
            chain = self.registry.resolve_evidence_chain(
                missing,
                eligible=ec.eligible,
                forbidden=ec.forbidden,
                forbid_dangerous=ec.forbid_dangerous,
            )
            if not chain.covered:
                gap = chain.gaps[0] if chain.gaps else CapabilityGap(evidence_type=missing[0], kind="missing_capability")
                return Outcome(
                    **base,
                    state=OutcomeState.BLOCKED,
                    reason_code=f"{gap.kind}:{gap.evidence_type}",
                    missing_predicates=list(result.missing_predicates or tuple(missing)),
                    next_permissible_action="register_or_enable_capability",
                )
            if failures and result.reason_code not in {"inventory_error"}:
                return Outcome(
                    **base,
                    state=OutcomeState.FAILED,
                    reason_code="step_failed",
                    missing_predicates=list(result.missing_predicates or tuple(missing)),
                    detail=result.detail + (f" ({failure_detail})" if failure_detail else ""),
                    next_permissible_action="repair_step",
                )
            return Outcome(
                **base,
                state=OutcomeState.PARTIAL,
                reason_code=f"missing_evidence:{','.join(missing)}",
                missing_predicates=list(result.missing_predicates or tuple(missing)),
                next_permissible_action="plan_missing_evidence",
            )
        if failures:
            return Outcome(
                **base,
                state=OutcomeState.FAILED,
                reason_code="step_failed",
                missing_predicates=list(result.missing_predicates),
                next_permissible_action="repair_step",
            )
        return Outcome(
            **base,
            state=OutcomeState.PARTIAL,
            reason_code=result.reason_code or "not_satisfied",
            missing_predicates=list(result.missing_predicates or ("predicate_satisfied",)),
            next_permissible_action="continue_plan",
        )

    def _evaluate_generic(self, goal: GoalSpec, ec: EvaluationContext) -> Outcome:
        """Non-strict goals: required evidence if declared, otherwise explicit step success."""
        if goal.required_evidence:
            missing = [
                ev
                for ev in goal.required_evidence
                if not ec.ledger.find(ev, ok_only=True, fresh_within=goal.freshness_seconds, now=ec.now)
            ]
            if missing:
                chain = ec.registry.resolve_evidence_chain(missing, eligible=ec.eligible, forbidden=ec.forbidden, forbid_dangerous=ec.forbid_dangerous)
                if not chain.covered:
                    gap = chain.gaps[0]
                    return Outcome(
                        goal_id=goal.goal_id,
                        state=OutcomeState.BLOCKED,
                        reason_code=f"{gap.kind}:{gap.evidence_type}",
                        missing_predicates=missing,
                        next_permissible_action="register_or_enable_capability",
                        detail=gap.detail,
                    )
                return Outcome(
                    goal_id=goal.goal_id,
                    state=OutcomeState.PARTIAL,
                    reason_code="missing_evidence:" + ",".join(missing),
                    missing_predicates=missing,
                    next_permissible_action="plan_missing_evidence",
                )
        if ec.cancelled:
            return Outcome(goal_id=goal.goal_id, state=OutcomeState.CANCELLED, reason_code="cancelled")
        if ec.waiting:
            return Outcome(goal_id=goal.goal_id, state=OutcomeState.WAITING, reason_code="awaiting_input", next_permissible_action="await_for_input")
        done = [s for s in ec.step_records if str(_step_get(s, "status", "")) == "done"]
        failed = [s for s in ec.step_records if str(_step_get(s, "status", "")) in {"failed", "skipped"}]
        if done and not failed:
            ev_ids = [
                o.id
                for s in done
                for o in ec.ledger.all()
                if o.step_id is not None and o.step_id == _step_get(s, "id")
            ][:16]
            tool_names = [str(_step_get(s, "tool", "")) for s in done[:4]]
            return Outcome(
                goal_id=goal.goal_id,
                state=OutcomeState.VERIFIED,
                reason_code="step_completed",
                satisfied_predicates=[f"completed:{','.join(tool_names)}"],
                evidence_ids=ev_ids,
                detail="completed " + ", ".join(tool_names),
            )
        if failed and not done:
            return Outcome(
                goal_id=goal.goal_id,
                state=OutcomeState.FAILED,
                reason_code="step_failed",
                detail=_step_failure_detail(ec.step_records) or "step failed",
                next_permissible_action="repair_step",
            )
        if failed and done:
            return Outcome(
                goal_id=goal.goal_id,
                state=OutcomeState.PARTIAL,
                reason_code="partial_steps",
                detail=_step_failure_detail(ec.step_records),
                next_permissible_action="repair_step",
            )
        if goal.mode in {GoalMode.CONVERSATION, GoalMode.EXPLAIN} or ec.ledger.all() == []:
            return Outcome(
                goal_id=goal.goal_id,
                state=OutcomeState.VERIFIED if goal.mode in {GoalMode.CONVERSATION, GoalMode.EXPLAIN} else OutcomeState.UNKNOWN,
                reason_code="no_action_required" if goal.mode in {GoalMode.CONVERSATION, GoalMode.EXPLAIN} else "no_evidence",
            )
        return Outcome(goal_id=goal.goal_id, state=OutcomeState.UNKNOWN, reason_code="no_evidence", next_permissible_action="reconcile_state")


# ── Response formatting ─────────────────────────────────────────────────────


def format_outcome(outcome: Outcome) -> str:
    detail = (outcome.detail or "").strip().rstrip(".")
    state = outcome.state
    if state is OutcomeState.VERIFIED:
        text = f"Verified: {detail}." if detail else "Verified."
        if outcome.evidence_ids:
            text += f" [evidence: {outcome.evidence_ids[0]}]"
        return text
    if state is OutcomeState.ALREADY_SATISFIED:
        base = f"Already satisfied: {detail}." if detail else "Already satisfied."
        return base + " No change was made."
    if state is OutcomeState.PARTIAL:
        missing = ", ".join(outcome.missing_predicates or []) or "required evidence"
        text = f"Partial: {detail}." if detail else "Partial result."
        return f"{text} Still missing: {missing}."
    if state is OutcomeState.WAITING:
        question = outcome.open_questions[0] if outcome.open_questions else "more input is required"
        return f"Waiting: {question}"
    if state is OutcomeState.BLOCKED:
        reason = outcome.reason_code or "blocked"
        text = f"Blocked: {detail}." if detail else "Blocked: this goal cannot be verified or executed with the current capabilities."
        if ":" in reason:
            kind, evidence = reason.split(":", 1)
            if kind == "missing_capability":
                text += f" No authorized capability is registered to produce '{evidence}', and no change was made."
            elif kind == "permission_denied":
                text += f" Permission for '{evidence}' is denied in this channel, and no change was made."
            elif kind == "capability_unavailable":
                text += f" The capability for '{evidence}' is unavailable, and no change was made."
            elif kind == "unverified_capability":
                text += f" No capability can independently verify '{evidence}', so success is not claimed."
        return text
    if state is OutcomeState.UNKNOWN:
        return f"Unverified: {detail or 'the outcome could not be determined from available evidence'}."
    if state is OutcomeState.CANCELLED:
        return "Cancelled: scheduling stopped. Completed steps are listed separately."
    if state is OutcomeState.FAILED:
        return f"Failed: {detail or 'the requested outcome was not achieved'}."
    return detail or "No verified outcome."


def format_outcome_response(evaluation: RunEvaluation) -> str:
    if not evaluation.outcomes:
        return ""
    lines = [format_outcome(outcome) for outcome in evaluation.outcomes]
    return "\n".join(line for line in lines if line)
