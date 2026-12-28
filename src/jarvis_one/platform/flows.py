"""CrewAI-style deterministic zero-LLM Flows parsed from configs/HEARTBEAT.md.

Flows execute in < 500 ms with 0 LLM calls and escalate to UnifiedAgent ONLY
when an anomaly or decision is triggered.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx

from .paths import CONFIG_DIR, REPO_ROOT
from .plugin_forge import scan_code_safety

_FLOW_LINE_RE = re.compile(r"^\s*-\s+\*\*flow:([a-z0-9_]+)\*\*\s*\|(.*)$", re.IGNORECASE)
_KV_RE = re.compile(r"([a-z0-9_]+):\s*`([^`]*)`", re.IGNORECASE)


@dataclass
class FlowSpec:
    name: str
    schedule: str = "*/5 * * * *"
    check: str = "resources"
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class FlowResult:
    name: str
    ok: bool
    anomaly: bool = False
    detail: str = ""
    duration_ms: float = 0.0
    llm_calls: int = 0
    escalated: bool = False
    escalation_response: Optional[str] = None
    data: dict[str, Any] = field(default_factory=dict)


def parse_heartbeat_flows(heartbeat_path: Optional[Path] = None) -> list[FlowSpec]:
    """Parse deterministic flow definitions from configs/HEARTBEAT.md."""
    path = heartbeat_path or (CONFIG_DIR / "HEARTBEAT.md")
    if not path.is_file():
        return []
    flows: list[FlowSpec] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _FLOW_LINE_RE.match(line)
        if not m:
            continue
        name = m.group(1).strip()
        rest = m.group(2)
        kv = {k.strip().lower(): v.strip() for k, v in _KV_RE.findall(rest)}
        flows.append(
            FlowSpec(
                name=name,
                schedule=kv.get("schedule", "*/5 * * * *"),
                check=kv.get("check", "resources"),
                params=kv,
            )
        )
    return flows


class FlowRunner:
    """Executes deterministic zero-LLM Flows and escalates only on anomaly."""

    def __init__(
        self,
        *,
        heartbeat_path: Optional[Path] = None,
        repo_root: Optional[Path] = None,
        escalate_fn: Optional[Callable[[str], Awaitable[Any]]] = None,
    ) -> None:
        self.heartbeat_path = heartbeat_path or (CONFIG_DIR / "HEARTBEAT.md")
        self.repo_root = Path(repo_root) if repo_root else REPO_ROOT
        self.escalate_fn = escalate_fn

    def list_flows(self) -> list[FlowSpec]:
        return parse_heartbeat_flows(self.heartbeat_path)

    async def run_flow(self, name: str, *, escalate: bool = False) -> FlowResult:
        t0 = time.perf_counter()
        flows = {f.name: f for f in self.list_flows()}
        spec = flows.get(name)
        if spec is None:
            return FlowResult(
                name=name,
                ok=False,
                anomaly=True,
                detail=f"unknown flow: {name}",
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                llm_calls=0,
            )

        anomaly = False
        detail = "ok"
        data: dict[str, Any] = {}

        if spec.check == "resources":
            ram_max = float(spec.params.get("ram_max_pct", "90") or 90)
            disk_min = float(spec.params.get("disk_min_free_gb", "5") or 5)
            ram_pct = 0.0
            try:
                import psutil

                ram_pct = float(psutil.virtual_memory().percent)
            except Exception:
                ram_pct = 0.0
            du = shutil.disk_usage(self.repo_root)
            free_gb = round(du.free / (1024**3), 2)
            data = {"ram_pct": ram_pct, "disk_free_gb": free_gb}
            if (ram_pct and ram_pct > ram_max) or free_gb < disk_min:
                anomaly = True
                detail = f"resource threshold exceeded: ram={ram_pct}% (max {ram_max}%), free={free_gb}GB (min {disk_min}GB)"
            else:
                detail = f"ram={ram_pct}%, disk_free={free_gb}GB"

        elif spec.check == "services":
            targets = [u.strip() for u in spec.params.get("targets", "").split(",") if u.strip()]
            statuses: dict[str, int] = {}
            async with httpx.AsyncClient(timeout=2.0) as client:
                for url in targets:
                    try:
                        r = await client.get(url)
                        statuses[url] = r.status_code
                        if r.status_code >= 500:
                            anomaly = True
                    except Exception:
                        statuses[url] = 0
                        anomaly = True
            data = {"statuses": statuses}
            detail = f"services={statuses}"

        elif spec.check == "git_status":
            proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            conflicts = [ln for ln in lines if ln.startswith(("UU", "AA", "DD"))]
            data = {"changed_count": len(lines), "conflicts": len(conflicts)}
            if conflicts:
                anomaly = True
                detail = f"git conflicts detected: {len(conflicts)}"
            else:
                detail = f"git changed_count={len(lines)}, conflicts=0"

        elif spec.check == "skills_sha256":
            sdir = self.repo_root / spec.params.get("dir", "skills/learned")
            checked = 0
            bad: list[str] = []
            if sdir.is_dir():
                for d in sdir.iterdir():
                    mp = d / "manifest.json"
                    sp = d / "skill.py"
                    if not (d.is_dir() and mp.is_file() and sp.is_file()):
                        continue
                    checked += 1
                    try:
                        meta = json.loads(mp.read_text(encoding="utf-8"))
                        code = sp.read_text(encoding="utf-8")
                        digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
                        if meta.get("sha256") != digest or not scan_code_safety(code)["ok"]:
                            bad.append(d.name)
                    except Exception:
                        bad.append(d.name)
            data = {"checked": checked, "invalid": bad}
            if bad:
                anomaly = True
                detail = f"invalid skill signatures: {bad}"
            else:
                detail = f"skills_checked={checked}, invalid=0"

        escalated = False
        esc_resp = None
        if anomaly and escalate and self.escalate_fn is not None:
            escalated = True
            res = await self.escalate_fn(f"Flow {spec.name} detected anomaly: {detail}")
            esc_resp = getattr(res, "response", str(res))

        return FlowResult(
            name=spec.name,
            ok=not anomaly,
            anomaly=anomaly,
            detail=detail,
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            llm_calls=1 if escalated else 0,
            escalated=escalated,
            escalation_response=esc_resp,
            data=data,
        )
