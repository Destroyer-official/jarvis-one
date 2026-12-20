"""Six-Clock Microsecond Desktop Latency Profiler (Phase J).

Logs 6 `time.perf_counter()` durations per desktop action to
`data/telemetry/desktop_clocks.jsonl`:
  1. `observation_ms`  — UIA / DXGI grab
  2. `transport_ms`    — local IPC / stream framing
  3. `inference_ms`    — model TTFT + action line decode
  4. `dispatch_ms`     — safety gate + UIA / SendInput
  5. `app_response_ms` — time until DXGI dirty-rect or UIA delta confirms app reacted
  6. `feedback_ms`     — post-check + loop close
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from jarvis_one.platform.paths import DATA_DIR

DEFAULT_CLOCKS_PATH = DATA_DIR / "telemetry" / "desktop_clocks.jsonl"

CLOCK_FIELDS: tuple[str, ...] = (
    "observation_ms",
    "transport_ms",
    "inference_ms",
    "dispatch_ms",
    "app_response_ms",
    "feedback_ms",
)


@dataclass
class SixClockRecord:
    run_id: str
    step_index: int
    op: str
    mode: str
    observation_ms: float = 0.0
    transport_ms: float = 0.0
    inference_ms: float = 0.0
    dispatch_ms: float = 0.0
    app_response_ms: float = 0.0
    feedback_ms: float = 0.0
    ok: bool = True
    created_at: str = ""

    @property
    def total_ms(self) -> float:
        return (
            self.observation_ms
            + self.transport_ms
            + self.inference_ms
            + self.dispatch_ms
            + self.app_response_ms
            + self.feedback_ms
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in CLOCK_FIELDS:
            d[k] = round(float(d[k]), 3)
        d["total_ms"] = round(self.total_ms, 3)
        return d


class SixClockProfiler:
    """Appends structured 6-clock records to `data/telemetry/desktop_clocks.jsonl`."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else DEFAULT_CLOCKS_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, entry: SixClockRecord) -> dict[str, Any]:
        if not entry.created_at:
            entry.created_at = datetime.now(timezone.utc).isoformat()
        payload = entry.to_dict()
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload) + "\n")
        return payload

    def read_all(self, *, limit: int = 200) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, Any]] = []
        for line in lines[-max(1, int(limit)) :]:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def last_run_records(self) -> tuple[str, list[dict[str, Any]]]:
        rows = self.read_all(limit=500)
        if not rows:
            return "", []
        rid = str(rows[-1].get("run_id") or "")
        return rid, [r for r in rows if str(r.get("run_id") or "") == rid]

    def summary(self, *, limit: int = 100) -> dict[str, Any]:
        rows = self.read_all(limit=limit)
        if not rows:
            return {"count": 0, "averages_ms": {k: 0.0 for k in CLOCK_FIELDS}, "bottleneck": "none", "recent": []}
        avgs = {k: round(sum(float(r.get(k) or 0.0) for r in rows) / len(rows), 3) for k in CLOCK_FIELDS}
        bottleneck = max(avgs.items(), key=lambda kv: kv[1])[0]
        return {
            "count": len(rows),
            "averages_ms": avgs,
            "bottleneck": bottleneck,
            "recent": rows[-10:],
        }


def format_clocks_table(records: list[dict[str, Any]], *, run_id: str = "") -> str:
    """Render a clean human-readable 6-clock bottleneck table for CLI replay."""
    if not records:
        return "No desktop clock records found."
    header = f"Run: {run_id or records[0].get('run_id', '?')} ({len(records)} actions)"
    cols = f"{'#':>2} {'op':<12} {'obs':>7} {'xport':>7} {'infer':>7} {'disp':>7} {'app':>7} {'fb':>7} {'total':>8}"
    sep = "-" * len(cols)
    lines = [header, cols, sep]
    totals = {k: 0.0 for k in CLOCK_FIELDS}
    for r in records:
        for k in CLOCK_FIELDS:
            totals[k] += float(r.get(k) or 0.0)
        lines.append(
            f"{int(r.get('step_index', 0)):>2} {str(r.get('op', '')):<12} "
            f"{float(r.get('observation_ms', 0)):>7.2f} {float(r.get('transport_ms', 0)):>7.2f} "
            f"{float(r.get('inference_ms', 0)):>7.2f} {float(r.get('dispatch_ms', 0)):>7.2f} "
            f"{float(r.get('app_response_ms', 0)):>7.2f} {float(r.get('feedback_ms', 0)):>7.2f} "
            f"{float(r.get('total_ms', 0)):>8.2f}"
        )
    bn = max(totals.items(), key=lambda kv: kv[1])[0]
    lines.append(sep)
    lines.append(f"Bottleneck clock: {bn} ({totals[bn]:.2f} ms total)")
    return "\n".join(lines)


def run_local_bench() -> dict[str, Any]:
    """Measure local capture + dirty-rect + UIA + llama-swap health latency."""
    import httpx  # noqa: PLC0415

    from .live_vision_bus import LiveVisionBus, compute_dirty_rect  # noqa: PLC0415
    from .uia_delta import UIADeltaTracker  # noqa: PLC0415

    out: dict[str, Any] = {}
    # 1. Capture + dirty-rect
    try:
        bus = LiveVisionBus()
        t0 = time.perf_counter()
        p1 = bus.capture_once()
        out["capture_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        out["capture_backend"] = p1.backend
        p2 = bus.capture_once()
        out["dirty_diff_ms"] = compute_dirty_rect(p1.frame, p2.frame).diff_ms
        bus.stop()
    except Exception as exc:  # noqa: BLE001
        out["capture_error"] = str(exc)

    # 2. UIA snapshot
    try:
        tr = UIADeltaTracker()
        snap = tr.snapshot_foreground()
        out["uia_ms"] = snap.latency_ms
        out["uia_controls"] = len(snap.controls)
    except Exception as exc:  # noqa: BLE001
        out["uia_error"] = str(exc)

    # 3. Local llama-swap :8080 probe
    t1 = time.perf_counter()
    try:
        with httpx.Client(timeout=3.0) as client:
            r = client.get("http://127.0.0.1:8080/v1/models")
            out["llama_swap_ok"] = r.status_code == 200
            out["llama_swap_ping_ms"] = round((time.perf_counter() - t1) * 1000.0, 2)
            models = r.json().get("data") or []
            out["loaded_models"] = [m.get("id") for m in models if (m.get("status") or {}).get("value") == "loaded"]
    except Exception as exc:  # noqa: BLE001
        out["llama_swap_ok"] = False
        out["llama_swap_error"] = str(exc)
    return out
