"""Read-only production readiness doctor for JARVIS ONE (L12-01).

Checks loopback services, portable tool binaries, SQLite WAL & integrity,
learned skills XPIA safety, GGUF fleet inventory, and log disk budget.
Writes ``artifacts/eval/doctor_report.json``.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.request
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jarvis_one.platform.injection_guard import scan_skill_for_admission

ROOT = Path(__file__).resolve().parent.parent


def _probe_http(
    url: str,
    timeout: float = 2.0,
    *,
    accept_401: bool = False,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    import urllib.error

    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": True, "status": resp.status}
    except urllib.error.HTTPError as exc:
        if accept_401 and exc.code == 401:
            return {"ok": True, "status": 401, "auth_protected": True, "note": "UP (auth-protected)"}
        if method == "POST" and exc.code in {400, 405, 406}:
            return {"ok": True, "status": exc.code, "note": f"UP (HTTP {exc.code})"}
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def llama_swap_processes() -> list[dict[str, Any]]:
    """Read-only inventory for detecting elevated llama-swap processes."""
    if sys.platform != "win32":
        return []
    try:
        import psutil
    except ImportError:
        return []

    found: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            name = str(proc.info.get("name") or "").strip().lower()
            exe = str(proc.info.get("exe") or "").strip()
            if name != "llama-swap.exe" and not exe.lower().endswith("\\llama-swap.exe"):
                continue
            elevated: bool | None = None
            try:
                import ctypes

                token = ctypes.c_void_p()
                advapi32 = ctypes.windll.advapi32
                kernel32 = ctypes.windll.kernel32
                process_handle = kernel32.OpenProcess(0x1000, False, int(proc.info["pid"]))
                if process_handle:
                    try:
                        if advapi32.OpenProcessToken(process_handle, 0x8, ctypes.byref(token)):
                            elevation = ctypes.c_ulong()
                            size = ctypes.c_ulong(ctypes.sizeof(elevation))
                            if advapi32.GetTokenInformation(
                                token,
                                20,
                                ctypes.byref(elevation),
                                size,
                                ctypes.byref(size),
                            ):
                                elevated = bool(elevation.value)
                    finally:
                        if token:
                            kernel32.CloseHandle(token)
                        kernel32.CloseHandle(process_handle)
            except Exception:  # noqa: BLE001
                elevated = None
            found.append({"pid": int(proc.info["pid"]), "exe": exe, "elevated": elevated})
        except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError):
            continue
    return found


def sqlite_db_paths(data_dir: Path) -> list[Path]:
    """Return persistent SQLite databases regardless of `.db` or `.sqlite` suffix."""
    paths = {*data_dir.rglob("*.sqlite"), *data_dir.rglob("*.db")}
    return sorted(path for path in paths if path.is_file() and not path.is_symlink())


def main() -> int:
    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "services": {
            "llama_swap_8080": _probe_http("http://127.0.0.1:8080/health"),
            "gateway_8000": _probe_http("http://127.0.0.1:8000/api/health"),
            "whatsapp_18082": _probe_http("http://127.0.0.1:18082/status", accept_401=True),
            "mcp_8765_optional": _probe_http(
                "http://127.0.0.1:8765/mcp",
                timeout=1.5,
                method="POST",
                body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            ),
        },
        "portable_tools": {
            name: (ROOT / rel).is_file()
            for name, rel in (
                ("pwsh", "artifacts/tools/pwsh/pwsh.exe"),
                ("es", "artifacts/tools/es/es.exe"),
                ("codebase_memory_mcp", "artifacts/tools/codebase-memory-mcp/codebase-memory-mcp.exe"),
                ("llama_server", "artifacts/tools/llama-swap/llama-server.exe"),
                ("llama_swap", "artifacts/tools/llama-swap/llama-swap.exe"),
            )
        },
        "llama_swap_processes": llama_swap_processes(),
        "sqlite_dbs": [],
        "skills_security": [],
        "gguf_count": len(list((ROOT / "models").rglob("*.gguf"))) if (ROOT / "models").is_dir() else 0,
        "logs_mb": round(sum(f.stat().st_size for f in (ROOT / "data/logs").glob("*") if f.is_file()) / (1024 * 1024), 2) if (ROOT / "data/logs").is_dir() else 0.0,
    }

    bad_dbs = 0
    for db in sqlite_db_paths(ROOT / "data"):
        if db.name.endswith(("-wal", "-shm", "-journal")):
            continue
        try:
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            chk = conn.execute("PRAGMA quick_check").fetchone()[0]
            conn.close()
            ok = chk == "ok" and mode.lower() == "wal"
            if not ok:
                bad_dbs += 1
            report["sqlite_dbs"].append({"path": str(db.relative_to(ROOT)), "mode": mode, "quick_check": chk, "ok": ok})
        except Exception as exc:  # noqa: BLE001
            bad_dbs += 1
            report["sqlite_dbs"].append({"path": str(db.relative_to(ROOT)), "ok": False, "error": str(exc)})

    flagged_skills = 0
    skills_dir = ROOT / "skills/learned"
    if skills_dir.is_dir():
        for md in sorted(skills_dir.rglob("SKILL.md")):
            ok, scan = scan_skill_for_admission(md.read_text(encoding="utf-8", errors="replace"), origin=md.parent.name)
            if not ok:
                flagged_skills += 1
            report["skills_security"].append({"skill": md.parent.name, "ok": ok, "risk_score": scan.risk_score})

    out = ROOT / "artifacts/eval/doctor_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("JARVIS ONE Production Doctor")
    print(f"  services: { {k: ('UP' if v['ok'] else v.get('error', 'DOWN')) for k, v in report['services'].items()} }")
    print(f"  portable_tools: {report['portable_tools']}")
    elevated = [p for p in report["llama_swap_processes"] if p.get("elevated") is True]
    print(f"  llama_swap_processes: {report['llama_swap_processes']}")
    if elevated:
        print("  elevation_gate: FAIL (llama-swap must run as the standard user)")
    print(f"  sqlite_dbs: {len(report['sqlite_dbs'])} checked, {bad_dbs} non-WAL/failed")
    print(f"  learned_skills: {len(report['skills_security'])} active, {flagged_skills} flagged")
    print(f"  gguf_models: {report['gguf_count']} | logs_mb: {report['logs_mb']}")
    print(f"  saved: {out}")
    return 0 if (
        bad_dbs == 0
        and flagged_skills == 0
        and not elevated
        and all(report["portable_tools"].values())
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
