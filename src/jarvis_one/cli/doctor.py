"""
`jarvis doctor` — environment validation.

Required checks cover the kernel + gateway. Optional checks cover feature
profiles (voice, vision, research, security, automation) and hardware. Optional
failures never block boot: the corresponding plugin degrades gracefully.
"""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import tempfile
import urllib.request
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
    ok = (3, 10) <= (major, minor) < (3, 16)
    return "Python version", ok, f"Python {sys.version.split()[0]} (need >=3.10, <3.16)"


def _check_package(name: str, optional: bool = False, label: str | None = None) -> tuple[str, bool, str]:
    spec = importlib.util.find_spec(name)
    ok = spec is not None
    display = label or name
    return display, ok, f"{name}: {'installed' if ok else 'missing'}{' (optional)' if optional else ''}"


def _check_file(path: Path, label: str, optional: bool = False) -> tuple[str, bool, str]:
    exists = path.exists()
    return label, exists, f"{label}: {'present' if exists else 'missing'} ({path})"


def _check_dir(path: Path, label: str, optional: bool = False) -> tuple[str, bool, str]:
    exists = path.is_dir()
    return label, exists, f"{label}: {'present' if exists else 'missing'} ({path})"


def _check_port(host: str, port: int) -> tuple[str, bool, str]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        free = sock.connect_ex((host, port)) != 0  # free = available
    if free:
        return f"port {port}", True, f"port {port}: free"
    # In use: acceptable when a healthy JARVIS gateway already owns it
    # (e.g. the Windows Service / `jarvis up` is running).
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=1.5) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
        if response.status == 200 and payload.get("ok") is True:
            return f"port {port}", True, f"port {port}: in use by a running JARVIS gateway"
    except Exception:  # noqa: BLE001 - not our gateway; fall through to failure
        pass
    return f"port {port}", False, f"port {port}: in use"


def _check_writable(directory: Path) -> tuple[str, bool, str]:
    if not directory.is_dir():
        return "data writable", False, f"{directory} does not exist"
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".doctor-", delete=True):
            pass
        return "data writable", True, f"{directory} is writable"
    except OSError as exc:
        return "data writable", False, f"{directory} is not writable: {exc}"


def _check_ollama(host: str = "http://127.0.0.1:11434") -> tuple[str, bool, str]:
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=1.5) as response:
            ok = response.status == 200
        return "Ollama service", ok, f"{host}: {'reachable' if ok else 'unhealthy'}"
    except Exception as exc:  # noqa: BLE001
        return "Ollama service", False, f"{host}: not reachable ({type(exc).__name__})"


def _check_platform() -> tuple[str, bool, str]:
    import platform

    name = platform.system()
    ok = name in {"Windows", "Linux", "Darwin"}
    return "OS platform", ok, f"{name} {platform.release()} ({platform.machine()})"


def _check_clipboard() -> tuple[str, bool, str]:
    import shutil
    import sys

    if sys.platform == "win32":
        ok = importlib.util.find_spec("win32clipboard") is not None
        return "clipboard", ok, f"win32clipboard: {'available' if ok else 'missing'}"
    if sys.platform == "darwin":
        ok = shutil.which("pbpaste") is not None
        return "clipboard", ok, f"pbpaste: {'available' if ok else 'missing'}"
    tool = next((t for t in ("wl-paste", "xclip", "xsel") if shutil.which(t)), None)
    return "clipboard", tool is not None, f"{tool or 'wl-paste/xclip/xsel'}: {'available' if tool else 'missing'}"


def run_checks() -> list[tuple[str, bool, str, bool]]:
    """Returns (label, ok, msg, is_optional)."""
    checks: list[tuple[str, bool, str, bool]] = []

    label, ok, msg = _check_python()
    checks.append((label, ok, msg, False))

    for label_func in [
        lambda: _check_file(CONFIG_DIR / "jarvis.yaml", "jarvis config"),
        lambda: _check_file(CONFIG_DIR / "models.yaml", "models config"),
        lambda: _check_file(CONFIG_DIR / "plugins.yaml", "plugins config"),
        lambda: _check_file(CONFIG_DIR / "logging.yaml", "logging config"),
        lambda: _check_file(CONFIG_DIR / "security_scope.yaml", "security scope"),
        lambda: _check_dir(DATA_DIR, "data directory"),
        lambda: _check_dir(MODELS_DIR, "models directory"),
        lambda: _check_dir(ARTIFACTS_DIR, "artifacts directory"),
        lambda: _check_writable(DATA_DIR),
        lambda: _check_port("127.0.0.1", 8000),
    ]:
        label, ok, msg = label_func()
        checks.append((label, ok, msg, False))

    for pkg in ["fastapi", "uvicorn", "pydantic", "yaml", "rich", "httpx", "pytest", "sqlite_vec"]:
        label, ok, msg = _check_package(pkg)
        checks.append((label, ok, msg, False))

    # Feature profiles — all optional.
    profiles = [
        ("voice", ["faster_whisper", "kokoro_onnx", "soundfile", "numpy"]),
        ("vision", ["ultralytics", "cv2", "torch"]),
        ("research", ["pypdf"]),
        ("legacy-memory", ["chromadb"]),
        ("security", ["mcp"]),
        ("automation", ["pyautogui", "mss", "PIL"]),
        (
            "system",
            ["psutil", "send2trash", "watchdog"]
            + (["win32clipboard", "pycaw"] if sys.platform == "win32" else []),
        ),
        ("models", ["llama_cpp"]),
    ]
    for profile, packages in profiles:
        for package in packages:
            label, ok, msg = _check_package(package, optional=True, label=f"{profile}: {package}")
            checks.append((label, ok, msg, True))

    label, ok, msg = _check_platform()
    checks.append((label, ok, msg, True))

    label, ok, msg = _check_clipboard()
    checks.append((label, ok, msg, True))

    label, ok, msg = _check_ollama()
    checks.append((label, ok, msg, True))

    weights = MODELS_DIR / "vision" / "yolo26n.pt"
    if not weights.is_file():
        weights = MODELS_DIR / "vision" / "yolov8n.pt"
    label, ok, msg = _check_file(weights, "vision weights", optional=True)
    checks.append((label, ok, msg, True))

    # GPU hints (optional)
    try:
        from jarvis_one.platform.chat_backends import _gpu_offload_supported

        gguf_gpu = bool(_gpu_offload_supported())
        checks.append(
            (
                "GGUF GPU offload",
                gguf_gpu,
                "llama.cpp GPU offload enabled (Vulkan/CUDA/Metal)" if gguf_gpu else "llama.cpp running CPU-only",
                True,
            )
        )
    except Exception:
        checks.append(("GGUF GPU offload", False, "llama_cpp runtime unavailable", True))

    try:
        import torch  # type: ignore

        cuda = bool(torch.cuda.is_available())
        checks.append(("CUDA GPU", cuda, f"torch.cuda.is_available()={cuda}", True))
    except Exception:
        checks.append(("CUDA GPU", False, "torch not installed or no CUDA", True))

    return checks


def summary(checks: list[tuple[str, bool, str, bool]]) -> dict[str, object]:
    required = [c for c in checks if not c[1] and not c[3]]
    optional = [c for c in checks if not c[1] and c[3]]
    return {
        "ok": not required,
        "required_failures": [c[0] for c in required],
        "optional_failures": [c[0] for c in optional],
        "checks": len(checks),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="jarvis doctor", description="JARVIS ONE environment check")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    checks = run_checks()
    result = summary(checks)

    if args.json:
        print(
            json.dumps(
                [
                    {"label": label, "ok": ok, "message": msg, "optional": optional}
                    for label, ok, msg, optional in checks
                ],
                indent=2,
            )
        )
        return 0 if result["ok"] else 1

    print("=" * 64)
    print("JARVIS ONE — environment check")
    print("=" * 64)
    for label, ok, msg, optional in checks:
        marker = "PASS" if ok else ("FAIL (optional)" if optional else "FAIL")
        print(f"  [{marker}] {label}: {msg}")
    print("=" * 64)

    if not result["ok"]:
        print(f"\n{len(result['required_failures'])} required check(s) failed — fix before booting.")
        for label in result["required_failures"]:
            print(f"  - {label}")
        return 1

    if result["optional_failures"]:
        print(f"\n{len(result['optional_failures'])} optional check(s) unavailable (non-fatal):")
        for label in result["optional_failures"]:
            print(f"  - {label}")
    print("\nAll required checks passed. Ready to boot JARVIS ONE.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
