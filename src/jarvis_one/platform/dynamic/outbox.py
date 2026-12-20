"""Transactional durable outbox and crash-safe reconciliation (D12).

Separates computation recovery from external side-effect recovery:
- Every external action/message gets a deterministic ``idempotency_key`` persisted
  in SQLite WAL *before* dispatch (``UNIQUE(channel, idempotency_key)``).
- State transitions:
  ``queued`` -> ``sending`` (with bounded lease) -> ``accepted`` -> ``delivered``
  or ``unknown`` / ``failed`` / ``cancelled``.
- If a worker crashes while holding a ``sending`` lease and the lease expires,
  reconciliation moves the row to ``unknown`` — NEVER blindly back to ``queued`` —
  preventing duplicate external sends after an ambiguous timeout or crash.
- Pre-send transient errors (confirmed never dispatched) may return to ``queued``
  with bounded exponential backoff.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Optional


class OutboxState(str, Enum):
    QUEUED = "queued"
    SENDING = "sending"
    ACCEPTED = "accepted"
    DELIVERED = "delivered"
    UNKNOWN = "unknown"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TERMINAL_STATES = frozenset({OutboxState.DELIVERED, OutboxState.FAILED, OutboxState.CANCELLED})


def make_idempotency_key(
    *,
    run_id: str,
    step_id: int | str,
    channel: str,
    recipient: str,
    payload_hash: str,
) -> str:
    """Deterministic key stable across retries and process restarts."""
    raw = "|".join([str(run_id), str(step_id), str(channel).casefold(), str(recipient).casefold(), str(payload_hash)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def hash_payload(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OutboxRecord:
    outbox_id: str
    run_id: str
    channel: str
    recipient: str
    idempotency_key: str
    payload_hash: str
    payload_json: str
    state: OutboxState
    attempt_count: int
    max_attempts: int
    next_attempt_at: float
    lease_owner: str
    lease_expires_at: float
    provider_ref: str
    last_error: str
    created_at: float
    updated_at: float

    @property
    def payload(self) -> Any:
        try:
            return json.loads(self.payload_json)
        except json.JSONDecodeError:
            return {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "outbox_id": self.outbox_id,
            "run_id": self.run_id,
            "channel": self.channel,
            "recipient": self.recipient,
            "idempotency_key": self.idempotency_key,
            "payload_hash": self.payload_hash,
            "state": self.state.value,
            "attempt_count": self.attempt_count,
            "max_attempts": self.max_attempts,
            "provider_ref": self.provider_ref,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class DurableOutbox:
    """SQLite WAL-backed transactional outbox with crash-safe lease reconciliation."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = ":memory:" if self._is_memory else str(Path(db_path))
        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dynamic_outbox (
                    outbox_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    next_attempt_at REAL NOT NULL DEFAULT 0,
                    lease_owner TEXT NOT NULL DEFAULT '',
                    lease_expires_at REAL NOT NULL DEFAULT 0,
                    provider_ref TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(channel, idempotency_key)
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_dynamic_outbox_state
                ON dynamic_outbox(state, next_attempt_at)
                """
            )
            self._conn.commit()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> OutboxRecord:
        return OutboxRecord(
            outbox_id=row["outbox_id"],
            run_id=row["run_id"],
            channel=row["channel"],
            recipient=row["recipient"],
            idempotency_key=row["idempotency_key"],
            payload_hash=row["payload_hash"],
            payload_json=row["payload_json"],
            state=OutboxState(row["state"]),
            attempt_count=int(row["attempt_count"]),
            max_attempts=int(row["max_attempts"]),
            next_attempt_at=float(row["next_attempt_at"]),
            lease_owner=row["lease_owner"],
            lease_expires_at=float(row["lease_expires_at"]),
            provider_ref=row["provider_ref"],
            last_error=row["last_error"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    def enqueue(
        self,
        *,
        run_id: str,
        channel: str,
        recipient: str,
        payload: Any,
        step_id: int | str = 1,
        idempotency_key: str = "",
        max_attempts: int = 3,
        now: Optional[float] = None,
    ) -> tuple[OutboxRecord, bool]:
        """Insert a durable intent row. Returns ``(record, created)``.

        Duplicate ``(channel, idempotency_key)`` returns the existing row with
        ``created=False`` and never enqueues a second copy.
        """
        ts = time.time() if now is None else float(now)
        p_hash = hash_payload(payload)
        p_json = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        idem = idempotency_key.strip() or make_idempotency_key(
            run_id=run_id,
            step_id=step_id,
            channel=channel,
            recipient=recipient,
            payload_hash=p_hash,
        )
        outbox_id = f"obx-{uuid.uuid4().hex[:16]}"
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM dynamic_outbox WHERE channel = ? AND idempotency_key = ?",
                (channel, idem),
            ).fetchone()
            if existing is not None:
                return self._row_to_record(existing), False
            self._conn.execute(
                """
                INSERT INTO dynamic_outbox (
                    outbox_id, run_id, channel, recipient, idempotency_key,
                    payload_hash, payload_json, state, attempt_count, max_attempts,
                    next_attempt_at, lease_owner, lease_expires_at, provider_ref,
                    last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, '', 0, '', '', ?, ?)
                """,
                (
                    outbox_id,
                    run_id,
                    channel,
                    recipient,
                    idem,
                    p_hash,
                    p_json,
                    OutboxState.QUEUED.value,
                    max(1, int(max_attempts)),
                    ts,
                    ts,
                    ts,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM dynamic_outbox WHERE outbox_id = ?",
                (outbox_id,),
            ).fetchone()
            return self._row_to_record(row), True

    def get(self, outbox_id: str) -> Optional[OutboxRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM dynamic_outbox WHERE outbox_id = ?",
                (outbox_id,),
            ).fetchone()
            return self._row_to_record(row) if row is not None else None

    def list_by_state(self, *states: OutboxState) -> list[OutboxRecord]:
        with self._lock:
            if not states:
                rows = self._conn.execute("SELECT * FROM dynamic_outbox ORDER BY created_at ASC").fetchall()
            else:
                placeholders = ",".join("?" for _ in states)
                rows = self._conn.execute(
                    f"SELECT * FROM dynamic_outbox WHERE state IN ({placeholders}) ORDER BY created_at ASC",
                    tuple(s.value for s in states),
                ).fetchall()
            return [self._row_to_record(r) for r in rows]

    def claim_next(
        self,
        *,
        worker_id: str,
        lease_seconds: float = 30.0,
        now: Optional[float] = None,
    ) -> Optional[OutboxRecord]:
        """Atomically lease one ready ``queued`` row for dispatch."""
        ts = time.time() if now is None else float(now)
        lease_until = ts + max(1.0, float(lease_seconds))
        with self._lock:
            row = self._conn.execute(
                """
                SELECT outbox_id FROM dynamic_outbox
                WHERE state = ? AND next_attempt_at <= ?
                ORDER BY next_attempt_at ASC, created_at ASC
                LIMIT 1
                """,
                (OutboxState.QUEUED.value, ts),
            ).fetchone()
            if row is None:
                return None
            oid = row["outbox_id"]
            cur = self._conn.execute(
                """
                UPDATE dynamic_outbox
                SET state = ?, attempt_count = attempt_count + 1,
                    lease_owner = ?, lease_expires_at = ?, updated_at = ?
                WHERE outbox_id = ? AND state = ?
                """,
                (OutboxState.SENDING.value, worker_id, lease_until, ts, oid, OutboxState.QUEUED.value),
            )
            self._conn.commit()
            if cur.rowcount != 1:
                return None
            updated = self._conn.execute("SELECT * FROM dynamic_outbox WHERE outbox_id = ?", (oid,)).fetchone()
            return self._row_to_record(updated)

    def claim_by_id(
        self,
        outbox_id: str,
        *,
        worker_id: str,
        lease_seconds: float = 30.0,
        now: Optional[float] = None,
    ) -> Optional[OutboxRecord]:
        """Atomically lease one specific ``queued`` row by ID."""
        ts = time.time() if now is None else float(now)
        lease_until = ts + max(1.0, float(lease_seconds))
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE dynamic_outbox
                SET state = ?, attempt_count = attempt_count + 1,
                    lease_owner = ?, lease_expires_at = ?, updated_at = ?
                WHERE outbox_id = ? AND state = ?
                """,
                (OutboxState.SENDING.value, worker_id, lease_until, ts, outbox_id, OutboxState.QUEUED.value),
            )
            self._conn.commit()
            if cur.rowcount != 1:
                return None
            return self.get(outbox_id)

    def mark_accepted(
        self,
        outbox_id: str,
        *,
        provider_ref: str,
        now: Optional[float] = None,
    ) -> Optional[OutboxRecord]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE dynamic_outbox
                SET state = ?, provider_ref = ?, lease_owner = '', lease_expires_at = 0,
                    last_error = '', updated_at = ?
                WHERE outbox_id = ? AND state IN (?, ?)
                """,
                (
                    OutboxState.ACCEPTED.value,
                    str(provider_ref or ""),
                    ts,
                    outbox_id,
                    OutboxState.SENDING.value,
                    OutboxState.UNKNOWN.value,
                ),
            )
            self._conn.commit()
            if cur.rowcount != 1:
                return self.get(outbox_id)
            return self.get(outbox_id)

    def record_receipt(
        self,
        outbox_id: str,
        *,
        delivered: bool,
        provider_ref: str = "",
        error: str = "",
        now: Optional[float] = None,
    ) -> Optional[OutboxRecord]:
        """Record an independent provider delivery receipt (delivered or failed)."""
        ts = time.time() if now is None else float(now)
        new_state = OutboxState.DELIVERED if delivered else OutboxState.FAILED
        with self._lock:
            row = self._conn.execute("SELECT * FROM dynamic_outbox WHERE outbox_id = ?", (outbox_id,)).fetchone()
            if row is None:
                return None
            rec = self._row_to_record(row)
            if rec.state in _TERMINAL_STATES:
                return rec
            self._conn.execute(
                """
                UPDATE dynamic_outbox
                SET state = ?,
                    provider_ref = CASE WHEN ? != '' THEN ? ELSE provider_ref END,
                    lease_owner = '', lease_expires_at = 0,
                    last_error = ?, updated_at = ?
                WHERE outbox_id = ?
                """,
                (new_state.value, provider_ref, provider_ref, str(error or ""), ts, outbox_id),
            )
            self._conn.commit()
            return self.get(outbox_id)

    def mark_send_outcome_unknown(
        self,
        outbox_id: str,
        *,
        error: str = "ambiguous_timeout",
        now: Optional[float] = None,
    ) -> Optional[OutboxRecord]:
        """Mark an ambiguous/timed-out send as ``unknown`` — never auto-resend!"""
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                """
                UPDATE dynamic_outbox
                SET state = ?, lease_owner = '', lease_expires_at = 0,
                    last_error = ?, updated_at = ?
                WHERE outbox_id = ? AND state = ?
                """,
                (OutboxState.UNKNOWN.value, str(error or "ambiguous_timeout"), ts, outbox_id, OutboxState.SENDING.value),
            )
            self._conn.commit()
            return self.get(outbox_id)

    def mark_pre_send_failure(
        self,
        outbox_id: str,
        *,
        error: str,
        retryable: bool = True,
        backoff_seconds: float = 5.0,
        now: Optional[float] = None,
    ) -> Optional[OutboxRecord]:
        """Handle a failure confirmed to have happened *before* leaving the process."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            rec = self.get(outbox_id)
            if rec is None or rec.state is not OutboxState.SENDING:
                return rec
            if retryable and rec.attempt_count < rec.max_attempts:
                delay = max(0.0, float(backoff_seconds)) * (2 ** max(0, rec.attempt_count - 1))
                next_state = OutboxState.QUEUED
                next_at = ts + delay
            else:
                next_state = OutboxState.FAILED
                next_at = ts
            self._conn.execute(
                """
                UPDATE dynamic_outbox
                SET state = ?, next_attempt_at = ?, lease_owner = '', lease_expires_at = 0,
                    last_error = ?, updated_at = ?
                WHERE outbox_id = ?
                """,
                (next_state.value, next_at, str(error or ""), ts, outbox_id),
            )
            self._conn.commit()
            return self.get(outbox_id)

    def cancel(self, outbox_id: str, *, reason: str = "cancelled", now: Optional[float] = None) -> Optional[OutboxRecord]:
        """Cancel only rows not yet accepted/delivered. Returns unchanged row if already sent."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            rec = self.get(outbox_id)
            if rec is None or rec.state is not OutboxState.QUEUED:
                return rec
            self._conn.execute(
                """
                UPDATE dynamic_outbox
                SET state = ?, last_error = ?, updated_at = ?
                WHERE outbox_id = ? AND state = ?
                """,
                (OutboxState.CANCELLED.value, str(reason), ts, outbox_id, OutboxState.QUEUED.value),
            )
            self._conn.commit()
            return self.get(outbox_id)

    def reconcile_expired_leases(self, *, now: Optional[float] = None) -> list[OutboxRecord]:
        """After crash/restart, move expired ``sending`` leases to ``unknown`` (never ``queued``)."""
        ts = time.time() if now is None else float(now)
        reconciled: list[OutboxRecord] = []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT outbox_id FROM dynamic_outbox
                WHERE state = ? AND lease_expires_at > 0 AND lease_expires_at <= ?
                """,
                (OutboxState.SENDING.value, ts),
            ).fetchall()
            for row in rows:
                oid = row["outbox_id"]
                self._conn.execute(
                    """
                    UPDATE dynamic_outbox
                    SET state = ?, lease_owner = '', lease_expires_at = 0,
                        last_error = 'lease_expired_reconcile_required', updated_at = ?
                    WHERE outbox_id = ? AND state = ?
                    """,
                    (OutboxState.UNKNOWN.value, ts, oid, OutboxState.SENDING.value),
                )
                updated = self.get(oid)
                if updated is not None:
                    reconciled.append(updated)
            self._conn.commit()
        return reconciled

    def reconcile_unknown(
        self,
        probe_fn: Callable[[OutboxRecord], Mapping[str, Any]],
        *,
        now: Optional[float] = None,
    ) -> list[OutboxRecord]:
        """Query the provider to resolve ``unknown`` rows without resending.

        ``probe_fn(record)`` returns a mapping with ``status`` in:
        - ``"delivered"`` (with optional ``provider_ref``)
        - ``"accepted"`` (with optional ``provider_ref``)
        - ``"not_sent"`` (confirmed absent at provider -> safe to re-queue once!)
        - ``"failed"`` (provider rejected)
        - anything else -> stays ``unknown``
        """
        ts = time.time() if now is None else float(now)
        results: list[OutboxRecord] = []
        for rec in self.list_by_state(OutboxState.UNKNOWN):
            try:
                status_info = dict(probe_fn(rec) or {})
            except Exception as exc:  # noqa: BLE001
                results.append(rec)
                continue
            status = str(status_info.get("status") or "").casefold()
            ref = str(status_info.get("provider_ref") or rec.provider_ref or "")
            if status == "delivered":
                updated = self.record_receipt(rec.outbox_id, delivered=True, provider_ref=ref, now=ts)
            elif status == "accepted":
                updated = self.mark_accepted(rec.outbox_id, provider_ref=ref, now=ts)
            elif status == "failed":
                updated = self.record_receipt(rec.outbox_id, delivered=False, provider_ref=ref, error=str(status_info.get("error") or "provider_failed"), now=ts)
            elif status == "not_sent":
                with self._lock:
                    self._conn.execute(
                        """
                        UPDATE dynamic_outbox
                        SET state = ?, next_attempt_at = ?, last_error = 'reconciled_not_sent', updated_at = ?
                        WHERE outbox_id = ? AND state = ?
                        """,
                        (OutboxState.QUEUED.value, ts, ts, rec.outbox_id, OutboxState.UNKNOWN.value),
                    )
                    self._conn.commit()
                    updated = self.get(rec.outbox_id)
            else:
                updated = rec
            if updated is not None:
                results.append(updated)
        return results
