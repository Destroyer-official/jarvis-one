"""Live Computer Digital Twin (`data/system_manifest.sqlite`, WAL).

Maintains an auto-updating zero-GPU-cost inventory of the local Windows PC:
  - hardware telemetry (OS, CPU, RAM, GPU hint)
  - mounted drives & free/total space
  - local listening TCP ports (highlighting `:8080`, `:8765`, `:18082`, `:8000`)
  - installed apps via 4-source `AppResolver`
  - Git repositories under configured roots (`D:\\code` by default) with branch & dirty count
  - notable Windows services (`Everything`, `llama-swap`, etc.)
"""

from __future__ import annotations

import json
import os
import platform
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from .app_resolver import get_app_resolver
from .paths import DATA_DIR, REPO_ROOT


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _psutil() -> Any:
    try:
        import psutil  # type: ignore[import-not-found]

        return psutil
    except Exception:  # noqa: BLE001
        return None


class SystemManifest:
    """SQLite WAL computer digital twin updated on OS/idle events at zero GPU cost."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        git_roots: Optional[Sequence[Path | str]] = None,
        git_max_repos: int = 25,
        git_max_depth: int = 3,
    ) -> None:
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "system_manifest.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        default_root = Path(r"D:\code") if Path(r"D:\code").is_dir() else REPO_ROOT.parent
        self.git_roots = [Path(r) for r in (git_roots or [default_root])]
        self.git_max_repos = max(1, min(int(git_max_repos), 500))
        self.git_max_depth = max(0, min(int(git_max_depth), 20))
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    section TEXT NOT NULL,
                    key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(section, key)
                );
                CREATE INDEX IF NOT EXISTS idx_manifest_section ON snapshots(section);
                """
            )

    @staticmethod
    def _collect_hardware() -> dict[str, Any]:
        info: dict[str, Any] = {
            "os": platform.platform(),
            "machine": platform.machine(),
            "hostname": platform.node(),
            "python": platform.python_version(),
        }
        ps = _psutil()
        if ps is not None:
            try:
                vm = ps.virtual_memory()
                info.update(
                    {
                        "cpu_cores_logical": ps.cpu_count(logical=True),
                        "cpu_cores_physical": ps.cpu_count(logical=False),
                        "cpu_percent": round(float(ps.cpu_percent(interval=None)), 1),
                        "ram_total_gb": round(vm.total / (1024**3), 2),
                        "ram_free_gb": round(vm.available / (1024**3), 2),
                        "ram_percent": round(float(vm.percent), 1),
                    }
                )
                boot_time = getattr(ps, "boot_time", None)
                if callable(boot_time):
                    boot = float(boot_time())
                    info["uptime_seconds"] = max(0, int(time.time() - boot))
                    info["boot_time"] = datetime.fromtimestamp(boot, tz=timezone.utc).isoformat()
            except Exception:  # noqa: BLE001
                pass
        return info

    @staticmethod
    def _collect_drives() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        ps = _psutil()
        if ps is None:
            return out
        try:
            for part in ps.disk_partitions(all=False):
                try:
                    usage = ps.disk_usage(part.mountpoint)
                    out.append(
                        {
                            "mount": part.mountpoint,
                            "fstype": part.fstype,
                            "total_gb": round(usage.total / (1024**3), 2),
                            "free_gb": round(usage.free / (1024**3), 2),
                            "percent": round(float(usage.percent), 1),
                        }
                    )
                except OSError:
                    continue
        except Exception:  # noqa: BLE001
            pass
        return out

    @staticmethod
    def _collect_listening_ports(priority_ports: Sequence[int] = (8000, 8080, 8765, 18082)) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        ps = _psutil()
        if ps is None:
            return out
        try:
            for conn in ps.net_connections(kind="tcp"):
                if conn.status != "LISTEN" or not conn.laddr:
                    continue
                ip = str(conn.laddr.ip)
                port = int(conn.laddr.port)
                if (ip, port) in seen:
                    continue
                seen.add((ip, port))
                pname = ""
                if conn.pid:
                    try:
                        pname = ps.Process(conn.pid).name()
                    except Exception:  # noqa: BLE001
                        pname = ""
                out.append(
                    {
                        "ip": ip,
                        "port": port,
                        "pid": conn.pid,
                        "process": pname,
                        "priority": port in priority_ports,
                    }
                )
        except Exception:  # noqa: BLE001
            return out
        out.sort(key=lambda r: (0 if r["priority"] else 1, r["port"]))
        return out[:60]

    def _collect_git_repos(
        self,
        *,
        max_repos: Optional[int] = None,
        max_depth: Optional[int] = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        repos: list[dict[str, Any]] = []
        seen: set[str] = set()
        cap = self.git_max_repos if max_repos is None else max(1, min(int(max_repos), 500))
        depth_cap = self.git_max_depth if max_depth is None else max(0, min(int(max_depth), 20))
        page_offset = max(0, int(offset))
        collected_offset = 0
        stopped_by_limit = False

        def _walk(root: Path, depth: int) -> None:
            nonlocal stopped_by_limit, collected_offset
            if len(repos) >= cap or depth > depth_cap or not root.is_dir():
                return
            if (root / ".git").exists():
                key = str(root.resolve())
                if key not in seen:
                    seen.add(key)
                    if collected_offset < page_offset:
                        collected_offset += 1
                        return
                    if len(repos) >= cap:
                        stopped_by_limit = True
                        return
                    branch = ""
                    dirty = 0
                    try:
                        b = subprocess.run(
                            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                            cwd=key,
                            capture_output=True,
                            text=True,
                            timeout=2,
                            check=False,
                        )
                        branch = (b.stdout or "").strip() if b.returncode == 0 else ""
                        s = subprocess.run(
                            ["git", "status", "--porcelain"],
                            cwd=key,
                            capture_output=True,
                            text=True,
                            timeout=2,
                            check=False,
                        )
                        if s.returncode == 0:
                            dirty = len([ln for ln in (s.stdout or "").splitlines() if ln.strip()])
                    except Exception:  # noqa: BLE001
                        pass
                    repos.append({"path": key, "name": root.name, "branch": branch, "dirty_count": dirty})
                return
            try:
                for child in root.iterdir():
                    if not child.is_dir():
                        continue
                    if child.name.startswith(".") or child.name in {"node_modules", "__pycache__", "artifacts", "venv", ".venv"}:
                        continue
                    _walk(child, depth + 1)
            except OSError:
                return

        for root in self.git_roots:
            _walk(root, 0)
        return repos

    @staticmethod
    def _collect_services() -> list[dict[str, Any]]:
        if os.name != "nt":
            return []
        ps = _psutil()
        if ps is None or not hasattr(ps, "win_service_iter"):
            return []
        out: list[dict[str, Any]] = []
        try:
            for svc in ps.win_service_iter():
                try:
                    info = svc.as_dict()
                    name = str(info.get("name") or "")
                    if info.get("status") == "running" and any(
                        k in name.lower() for k in ("everything", "docker", "wsl", "sshd", "postgres", "redis", "jarvis", "llama")
                    ):
                        out.append({"name": name, "display_name": info.get("display_name", ""), "status": info.get("status", "")})
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass
        return out[:30]

    @staticmethod
    def _collect_apps(*, limit: int = 120) -> list[dict[str, Any]]:
        try:
            resolver = get_app_resolver()
            entries = resolver._ensure_index(force=False)
            return [e.to_dict() for e in entries[:limit]]
        except Exception:  # noqa: BLE001
            return []

    def refresh(self, *, include_apps: bool = True, include_git: bool = True) -> dict[str, Any]:
        """Refresh digital twin snapshot in `system_manifest.sqlite` (zero GPU cost)."""
        t0 = time.perf_counter()
        now = _now_iso()
        sections: dict[str, Any] = {
            "hardware": self._collect_hardware(),
            "drives": self._collect_drives(),
            "ports": self._collect_listening_ports(),
            "services": self._collect_services(),
        }
        git_scan_metadata: dict[str, Any] = {}
        if include_git:
            repos = self._collect_git_repos()
            sections["git_repos"] = repos
            git_scan_metadata = {
                "ok": True,
                "root_count": len(self.git_roots),
                "roots": [str(r) for r in self.git_roots],
                "max_repos": self.git_max_repos,
                "max_depth": self.git_max_depth,
                "returned": len(repos),
                "stale": False,
            }
        if include_apps:
            sections["apps"] = self._collect_apps()

        with self._lock, self._connect() as conn:
            for section, payload in sections.items():
                conn.execute(
                    """
                    INSERT INTO snapshots (section, key, payload_json, updated_at)
                    VALUES (?, 'latest', ?, ?)
                    ON CONFLICT(section, key) DO UPDATE SET
                        payload_json=excluded.payload_json,
                        updated_at=excluded.updated_at
                    """,
                    (section, json.dumps(payload, ensure_ascii=False), now),
                )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": True,
            "db_path": str(self.db_path),
            "updated_at": now,
            "elapsed_ms": elapsed_ms,
            "counts": {k: (len(v) if isinstance(v, list) else 1) for k, v in sections.items()},
            "git_scan": git_scan_metadata,
        }

    def snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "db_path": str(self.db_path), "sections": {}}
        with self._connect() as conn:
            for r in conn.execute("SELECT section, payload_json, updated_at FROM snapshots WHERE key = 'latest'").fetchall():
                try:
                    data = json.loads(r["payload_json"])
                except Exception:  # noqa: BLE001
                    data = None
                out["sections"][str(r["section"])] = {"data": data, "updated_at": r["updated_at"]}
        return out

    def format_brief(self) -> str:
        """Compact summary of live host state."""
        snap = self.snapshot().get("sections") or {}
        parts: list[str] = []
        hw = (snap.get("hardware") or {}).get("data") or {}
        if hw:
            parts.append(f"Host: {hw.get('os', '?')} | RAM {hw.get('ram_free_gb', '?')}/{hw.get('ram_total_gb', '?')} GB free")
        ports = (snap.get("ports") or {}).get("data") or []
        prio = [f":{p['port']}({p.get('process') or '?'})" for p in ports if p.get("priority")]
        if prio:
            parts.append("Ports: " + ", ".join(prio))
        repos = (snap.get("git_repos") or {}).get("data") or []
        if repos:
            rtxt = ", ".join(f"{r['name']}@{r['branch']}(dirty={r['dirty_count']})" for r in repos[:5])
            parts.append("Repos: " + rtxt)
        return "\n".join(parts)
