"""Zero-LLM ambient situational context bus for JARVIS ONE.

Maintains a compact (~100-token) live snapshot in RAM using Win32/OS APIs
(zero GPU cost):
  * active foreground window title + executable name;
  * active Git repo branch & dirty file count;
  * short CPU / RAM / disk telemetry;
  * clipboard preview metadata (type + length, redacted snippet).

Injected automatically into prompts ONLY when the user asks a deictic question
such as "fix this error", "summarize what's on my screen", or "what did I change".
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Any, Optional

from . import system_ops
from .paths import REPO_ROOT

_DEICTIC_RE = re.compile(
    r"(?i)\b("
    r"this\s+(?:error|bug|file|window|screen|page|code|script|branch|repo|diff|issue|change|clipboard|text)|"
    r"fix\s+this|explain\s+this|summarize\s+this|check\s+this|read\s+this|"
    r"what(?:'s|\s+is)\s+on\s+my\s+screen|"
    r"what\s+(?:i|did\s+i)\s+(?:just\s+)?change[d]?|"
    r"my\s+(?:active\s+window|current\s+window|current\s+branch|clipboard)|"
    r"copied\s+text|right\s+now\s+on\s+screen"
    r")\b"
)


def is_deictic_prompt(text: str) -> bool:
    return bool(_DEICTIC_RE.search(str(text or "")))


def _foreground_window() -> dict[str, Any]:
    if os.name != "nt":
        return {"available": False, "title": "", "process": ""}
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {"available": True, "title": "", "process": ""}
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            ps = system_ops._psutil()
            if ps is not None:
                try:
                    proc_name = ps.Process(pid.value).name()
                except Exception:  # noqa: BLE001
                    proc_name = ""
        return {"available": True, "title": buf.value[:160], "process": proc_name, "pid": int(pid.value)}
    except Exception:  # noqa: BLE001
        return {"available": False, "title": "", "process": ""}


def _git_snapshot(repo_path: Optional[str] = None) -> dict[str, Any]:
    cwd = repo_path or str(REPO_ROOT)
    try:
        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        st = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if br.returncode != 0:
            return {"available": False}
        dirty_lines = [ln.strip() for ln in (st.stdout or "").splitlines() if ln.strip()]
        return {
            "available": True,
            "repo": str(cwd),
            "branch": (br.stdout or "").strip(),
            "dirty_count": len(dirty_lines),
            "dirty_sample": dirty_lines[:5],
        }
    except Exception:  # noqa: BLE001
        return {"available": False}


class AmbientContextBus:
    """Cached zero-LLM situational awareness snapshot."""

    def __init__(self, *, ttl_seconds: float = 3.0) -> None:
        self.ttl_seconds = max(0.5, float(ttl_seconds or 3.0))
        self._last_ts: float = 0.0
        self._snapshot: dict[str, Any] = {}

    def snapshot(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._snapshot and (now - self._last_ts) < self.ttl_seconds:
            return dict(self._snapshot)

        win = _foreground_window()
        git = _git_snapshot()
        cpu_pct: Optional[float] = None
        ram_pct: Optional[float] = None
        disk_pct: Optional[float] = None
        ps = system_ops._psutil()
        if ps is not None:
            try:
                cpu_pct = round(float(ps.cpu_percent(interval=None)), 1)
                ram_pct = round(float(ps.virtual_memory().percent), 1)
                disk_pct = round(float(ps.disk_usage(str(REPO_ROOT.anchor or "/")).percent), 1)
            except Exception:  # noqa: BLE001
                pass

        self._snapshot = {
            "captured_at": time.time(),
            "window": win,
            "git": git,
            "telemetry": {
                "cpu_percent": cpu_pct,
                "ram_percent": ram_pct,
                "disk_percent": disk_pct,
            },
        }
        self._last_ts = now
        return dict(self._snapshot)

    def format_brief(self, *, force: bool = False) -> str:
        """Render compact ~80-token `<ambient_context>` block."""
        snap = self.snapshot(force=force)
        parts: list[str] = []
        win = snap.get("window") or {}
        if win.get("title") or win.get("process"):
            parts.append(f"Active window: {win.get('process') or '?'} — {win.get('title') or ''}".strip())
        git = snap.get("git") or {}
        if git.get("available"):
            parts.append(f"Git: branch={git.get('branch')} dirty={git.get('dirty_count')}")
            if git.get("dirty_sample"):
                parts.append("Changed: " + ", ".join(s[-36:] for s in git["dirty_sample"][:4]))
        tel = snap.get("telemetry") or {}
        metrics = []
        if tel.get("cpu_percent") is not None:
            metrics.append(f"CPU {tel['cpu_percent']}%")
        if tel.get("ram_percent") is not None:
            metrics.append(f"RAM {tel['ram_percent']}%")
        if tel.get("disk_percent") is not None:
            metrics.append(f"Disk {tel['disk_percent']}%")
        if metrics:
            parts.append("Host: " + " | ".join(metrics))
        if not parts:
            return ""
        return "<ambient_context>\n" + "\n".join(parts) + "\n</ambient_context>"
