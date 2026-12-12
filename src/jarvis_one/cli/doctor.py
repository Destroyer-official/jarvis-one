"""
`jarvis doctor` — environment validation.

Checks Python version, installed packages, model directories, config files,
ports, and optional GPU availability. Returns a clear pass/fail report.

Optional checks (llama-cpp, CUDA) do not fail the overall result.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

try:
    from jarvis_one.platform.paths import (
        ARTIFACTS_DIR,
        CONFIG_DIR,
        DATA_DIR,
        MODELS_DIR,
        REPO_ROOT,
    )
except ImportError:  # allow `python src/.../cli/doctor.py`
    REPO_ROOT = Path(__file__).resolve().parents[3]
    CONFIG_DIR = REPO_ROOT / "configs"
    DATA_DIR = REPO_ROOT / "data"
    MODELS_DIR = REPO_ROOT / "models"
    ARTIFACTS_DIR = REPO_ROOT / "artifacts"


def _check_python() -> tuple[str, bool, str]:
    major, minor = sys.version_info[:2]
    ok = (major, minor) >= (3, 10)
    return "Python version", ok, f"Python {sys.version.split()[0]} (need >=3.10, <3.13)"


def _check_package(name: str, optional: bool = False) -> tuple[str, bool, str]:
    spec = importlib.util.find_spec(name)
    ok = spec is not None
    return f"{name}", ok, f"{name}: {'installed' if ok else 'missing'}{' (optional)' if optional else ''}"


def _check_file(path: Path, label: str) -> tuple[str, bool, str]:
    exists = path.exists()
    return label, exists, f"{label}: {'present' if exists else 'missing'} ({path})"


def _check_dir(path: Path, label: str) -> tuple[str, bool, str]:
    exists = path.is_dir()
    return label, exists, f"{label}: {'present' if exists else 'missing'} ({path})"


def _check_port(host: str, port: int) -> tuple[str, bool, str]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        ok = sock.connect_ex((host, port)) != 0  # free = available
    return f"port {port}", ok, f"port {port}: {'free' if ok else 'in use'}"


def run_checks() -> list[tuple[str, bool, str, bool]]:
    """Returns (label, ok, msg, is_optional)."""
    checks: list[tuple[str, bool, str, bool]] = []

    # Required checks
    label, ok, msg = _check_python()
    checks.append((label, ok, msg, False))

    for label_func in [
        lambda: _check_file(CONFIG_DIR / "jarvis.yaml", "jarvis config"),
        lambda: _check_file(CONFIG_DIR / "models.yaml", "models config"),
        lambda: _check_file(CONFIG_DIR / "plugins.yaml", "plugins config"),
        lambda: _check_file(CONFIG_DIR / "logging.yaml", "logging config"),
        lambda: _check_dir(DATA_DIR, "data directory"),
        lambda: _check_dir(MODELS_DIR, "models directory"),
        lambda: _check_dir(ARTIFACTS_DIR, "artifacts directory"),
        lambda: _check_port("127.0.0.1", 8000),
    ]:
        label, ok, msg = label_func()
        checks.append((label, ok, msg, False))

    # Core packages
    for pkg in ["fastapi", "pydantic", "yaml", "rich", "httpx", "pytest"]:
        label, ok, msg = _check_package(pkg)
        checks.append((label, ok, msg, False))

    # Optional packages
    label, ok, msg = _check_package("llama_cpp", optional=True)
    checks.append((label, ok, msg, True))

    # GPU hint (optional)
    try:
        import torch  # type: ignore

        ok = bool(torch.cuda.is_available())
        checks.append(("CUDA GPU", ok, f"torch.cuda.is_available()={ok}", True))
    except Exception:
        checks.append(("CUDA GPU", False, "torch not installed or no CUDA", True))

    return checks


def main() -> int:
    checks = run_checks()
    required_failures = [c for c in checks if not c[1] and not c[3]]
    optional_failures = [c for c in checks if not c[1] and c[3]]

    print("=" * 60)
    print("JARVIS ONE — environment check")
    print("=" * 60)
    for label, ok, msg, optional in checks:
        marker = "PASS" if ok else ("FAIL (optional)" if optional else "FAIL")
        print(f"  [{marker}] {label}: {msg}")
    print("=" * 60)

    if required_failures:
        print(f"\n{len(required_failures)} required check(s) failed — fix these before booting.")
        for label, _, msg, _ in required_failures:
            print(f"  - {label}: {msg}")
        return 1

    if optional_failures:
        print(f"\n{len(optional_failures)} optional check(s) failed (non-fatal):")
        for label, _, msg, _ in optional_failures:
            print(f"  - {label}: {msg}")
        print("\nAll required checks passed. Ready to boot JARVIS ONE.")
        return 0

    print("\nAll checks passed. Ready to boot JARVIS ONE.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
