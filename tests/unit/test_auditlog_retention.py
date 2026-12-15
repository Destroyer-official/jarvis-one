"""Audit log retention: rotation must bound total archive disk use."""

from __future__ import annotations

import os
import time

from jarvis_one.platform.auditlog import SecurityAuditLog


def _entry(log: SecurityAuditLog, n: int) -> None:
    log.write(tool="t", decision="allow", arguments={"i": n, "pad": "x" * 200})


def test_audit_prunes_to_newest_archives(tmp_path):
    base = tmp_path / "audit.jsonl"
    # Pre-existing archives with increasing mtimes.
    for i in range(6):
        p = tmp_path / f"audit.{1000 + i}.jsonl"
        p.write_text("old\n", encoding="utf-8")
        ts = 1_700_000_000 + i * 100
        os.utime(p, (ts, ts))
    log = SecurityAuditLog(base, max_bytes=10**9, max_archives=2)
    remaining = sorted(p.name for p in tmp_path.glob("audit.*.jsonl"))
    assert remaining == ["audit.1004.jsonl", "audit.1005.jsonl"]


def test_audit_rotation_prunes(tmp_path):
    base = tmp_path / "audit.jsonl"
    log = SecurityAuditLog(base, max_bytes=300, max_archives=2)
    for i in range(30):
        _entry(log, i)
    archives = list(tmp_path.glob("audit.*.jsonl"))
    assert 1 <= len(archives) <= 2
    assert base.exists()
    records = log.tail(5)
    assert records  # active file still readable


def test_audit_max_archives_zero(tmp_path):
    base = tmp_path / "audit.jsonl"
    log = SecurityAuditLog(base, max_bytes=300, max_archives=0)
    for i in range(10):
        _entry(log, i)
    assert list(tmp_path.glob("audit.*.jsonl")) == []
