"""Read-only production readiness doctor for JARVIS ONE (L12-01).

Checks loopback services, portable tool binaries, SQLite WAL & integrity,
learned skills XPIA safety, GGUF fleet inventory, and log disk budget.
Writes ``artifacts/eval/doctor_report.json``.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jarvis_one.platform.injection_guard import scan_skill_for_admission

ROOT = Path(__file__).resolve().parent.parent


def _probe_http(url: str, timeout: float = 2.0) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return {"ok": True, "status": resp.status}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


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
            "whatsapp_18082": _probe_http("http://127.0.0.1:18082/status"),
            "mcp_8765_optional": _probe_http("http://127.0.0.1:8765/health"),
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
    print(f"  sqlite_dbs: {len(report['sqlite_dbs'])} checked, {bad_dbs} non-WAL/failed")
    print(f"  learned_skills: {len(report['skills_security'])} active, {flagged_skills} flagged")
    print(f"  gguf_models: {report['gguf_count']} | logs_mb: {report['logs_mb']}")
    print(f"  saved: {out}")
    return 0 if (bad_dbs == 0 and flagged_skills == 0 and all(report["portable_tools"].values())) else 1


if __name__ == "__main__":
    raise SystemExit(main())
