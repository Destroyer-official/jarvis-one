"""Sequenced public execution trace with durable cursor replay (D05).

The trace is a replayable public record of what the agent is doing — no hidden
model reasoning and no synthetic progress percentages.  Every event carries
``run_id``, ``session_id``, ``message_id``, a monotonically increasing
``sequence``, timestamp, stage and a concise public detail.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Optional

TRACE_SCHEMA_VERSION = 1

STAGES: tuple[str, ...] = (
    "received",
    "understanding",
    "resolving",
    "planning",
    "waiting_model",
    "authorization",
    "executing",
    "verifying",
    "recovery",
    "result",
)

# Stages that must be persisted before broadcast so reloads never lose milestones.
MILESTONE_STAGES = frozenset({"received", "understanding", "planning", "authorization", "result"})

# Map legacy orchestrator progress stages to public trace stages.
LEGACY_STAGE_MAP = {
    "routing": "understanding",
    "context": "resolving",
    "planner": "planning",
    "synthesizing": "verifying",
    "done": "result",
    "received": "received",
    "planned": "planning",
    "step_start": "executing",
    "step_done": "verifying",
    "step_failed": "verifying",
    "step_repair": "recovery",
    "replan": "recovery",
    "awaiting_approval": "authorization",
}


class TraceMismatchError(ValueError):
    """Raised when an event references a different run than the recorder's."""


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class PublicEvent:
    run_id: str
    session_id: str
    stage: str
    detail: str
    sequence: int
    timestamp: str = field(default_factory=_iso_now)
    message_id: Optional[str] = None
    evidence_refs: tuple[str, ...] = ()
    data: Mapping[str, Any] = field(default_factory=dict)
    schema_version: int = TRACE_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "message_id": self.message_id,
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "stage": self.stage,
            "detail": self.detail,
            "evidence_refs": list(self.evidence_refs),
            "data": dict(self.data),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "PublicEvent":
        if not isinstance(payload, Mapping):
            raise ValueError("trace event must be an object")
        sequence = int(payload.get("sequence") or 0)
        if sequence <= 0:
            raise ValueError("trace event sequence must be positive")
        return cls(
            run_id=str(payload.get("run_id") or ""),
            session_id=str(payload.get("session_id") or ""),
            stage=str(payload.get("stage") or ""),
            detail=str(payload.get("detail") or ""),
            sequence=sequence,
            timestamp=str(payload.get("timestamp") or _iso_now()),
            message_id=(str(payload["message_id"]) if payload.get("message_id") is not None else None),
            evidence_refs=tuple(str(x) for x in (payload.get("evidence_refs") or [])),
            data=dict(payload.get("data") or {}) if isinstance(payload.get("data"), Mapping) else {},
            schema_version=int(payload.get("schema_version") or TRACE_SCHEMA_VERSION),
        )


class TraceRecorder:
    """Appends sequenced public events for one run and supports cursor replay."""

    def __init__(
        self,
        *,
        run_id: str,
        session_id: str,
        message_id: Optional[str] = None,
        max_events: int = 600,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not run_id:
            raise ValueError("run_id is required")
        self.run_id = str(run_id)
        self.session_id = str(session_id or "default")
        self.message_id = message_id
        self.max_events = max(50, int(max_events))
        self._clock = clock
        self._seq = 0
        self._events: list[PublicEvent] = []
        self._persister: Optional[Callable[["TraceRecorder"], None]] = None

    def set_persister(self, persister: Optional[Callable[["TraceRecorder"], None]]) -> None:
        """Register a durable sink called *before* broadcast for milestone stages."""
        self._persister = persister

    @property
    def latest_seq(self) -> int:
        return self._seq

    def events(self) -> list[PublicEvent]:
        return list(self._events)

    def assert_run(self, run_id: Optional[str]) -> None:
        if run_id is not None and str(run_id) != self.run_id:
            raise TraceMismatchError(f"trace belongs to run {self.run_id!r}, not {run_id!r}")

    def publish(
        self,
        stage: str,
        detail: str,
        *,
        evidence_refs: Iterable[str] = (),
        run_id: Optional[str] = None,
        **data: Any,
    ) -> PublicEvent:
        self.assert_run(run_id)
        self._seq += 1
        event = PublicEvent(
            run_id=self.run_id,
            session_id=self.session_id,
            message_id=self.message_id,
            stage=str(stage),
            detail=str(detail)[:400],
            sequence=self._seq,
            timestamp=self._iso_from_clock(),
            evidence_refs=tuple(str(x) for x in evidence_refs) or (),
            data={k: _json_safe(v) for k, v in data.items() if v is not None},
        )
        self._events.append(event)
        if len(self._events) > self.max_events:
            self._events = self._events[-self.max_events:]
        if self._persister is not None and event.stage in MILESTONE_STAGES:
            # Durable state is written before any broadcast happens in the caller.
            try:
                self._persister(self)
            except Exception:  # noqa: BLE001 - persistence failure must not stop execution
                pass
        return event

    def _iso_from_clock(self) -> str:
        try:
            return datetime.fromtimestamp(float(self._clock()), tz=timezone.utc).isoformat()
        except Exception:  # noqa: BLE001
            return _iso_now()

    def ingest(self, payload: Mapping[str, Any]) -> bool:
        """Merge one replayed event; returns False for duplicates or stale events.

        Raises :class:`TraceMismatchError` on a run/session mismatch.
        """
        if str(payload.get("run_id") or "") != self.run_id:
            raise TraceMismatchError(
                f"event run_id {payload.get('run_id')!r} does not match {self.run_id!r}"
            )
        if payload.get("session_id") and str(payload.get("session_id")) != self.session_id:
            raise TraceMismatchError("event session_id does not match recorder session")
        event = PublicEvent.from_dict(payload)
        if any(e.sequence == event.sequence for e in self._events):
            return False
        if event.sequence <= self._seq:
            return False
        self._events.append(event)
        self._seq = event.sequence
        return True

    def replay(self, after_seq: int = 0) -> list[dict[str, Any]]:
        """Events with ``sequence > after_seq`` ordered by sequence, de-duplicated."""
        cutoff = max(0, int(after_seq or 0))
        seen: set[int] = set()
        rows: list[dict[str, Any]] = []
        for event in sorted(self._events, key=lambda e: e.sequence):
            if event.sequence <= cutoff or event.sequence in seen:
                continue
            seen.add(event.sequence)
            rows.append(event.to_dict())
        return rows

    def snapshot(self, *, after_seq: Optional[int] = None) -> dict[str, Any]:
        events = self.replay(0 if after_seq is None else after_seq)
        return {
            "schema_version": TRACE_SCHEMA_VERSION,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "message_id": self.message_id,
            "latest_seq": self._seq,
            "events": events,
        }

    def to_dicts(self) -> list[dict[str, Any]]:
        return [e.to_dict() for e in self._events]

    def restore(self, rows: Iterable[Mapping[str, Any]]) -> None:
        """Load persisted events for this run, keeping only deduplicated valid rows."""
        restored: dict[int, PublicEvent] = {}
        for row in rows or ():
            try:
                event = PublicEvent.from_dict(row)
            except Exception:  # noqa: BLE001
                continue
            if event.run_id != self.run_id:
                continue
            restored.setdefault(event.sequence, event)
        if restored:
            self._events = [restored[k] for k in sorted(restored)][-self.max_events :]
            self._seq = max(self._seq, max(restored))


def replay_stored_events(
    run_id: str,
    rows: Iterable[Mapping[str, Any]],
    *,
    after_seq: int = 0,
    expected_session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Replay persisted events for ``run_id`` after a cursor with duplicate filtering.

    Rows for other runs are ignored; mismatched session ids raise.
    """
    cutoff = max(0, int(after_seq or 0))
    seen: set[int] = set()
    events: list[dict[str, Any]] = []
    latest = 0
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        if str(row.get("run_id") or "") != str(run_id):
            continue
        if expected_session_id is not None and row.get("session_id") and str(row.get("session_id")) != expected_session_id:
            raise TraceMismatchError("stored event session_id does not match")
        try:
            event = PublicEvent.from_dict(row)
        except Exception:  # noqa: BLE001
            continue
        latest = max(latest, event.sequence)
        if event.sequence <= cutoff or event.sequence in seen:
            continue
        seen.add(event.sequence)
        events.append(event.to_dict())
    events.sort(key=lambda e: e["sequence"])
    return {
        "schema_version": TRACE_SCHEMA_VERSION,
        "run_id": str(run_id),
        "latest_seq": latest,
        "events": events,
        "next_cursor": events[-1]["sequence"] if events else cutoff,
    }


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value[:400] if isinstance(value, str) else value
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in list(value.items())[:16]}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in list(value)[:16]]
    return str(value)[:200]
