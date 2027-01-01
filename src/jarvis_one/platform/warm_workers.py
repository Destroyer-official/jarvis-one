"""Persistent warm Python & PowerShell execution workers with delete-only safety guard.

Keeps one warm Python worker subprocess and one persistent PowerShell runspace
alive so repeated CodeAct / tool steps execute in ~20–50 ms without paying
interpreter cold-start penalties on every call.

Safety policy:
  * Hard catastrophic blocklist (`rm -rf /`, `Format-Volume`, `diskpart clean`, etc.)
  * Single delete-only confirmation detector intercepting BOTH shell delete tokens
    (`del`, `rm`, `rmdir`, `Remove-Item`, etc.) AND Python AST delete calls
    (`os.remove`, `os.unlink`, `os.rmdir`, `shutil.rmtree`, `Path.unlink`, `Path.rmdir`).
"""

from __future__ import annotations

import ast
import atexit
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Optional

_CATASTROPHIC_RE = re.compile(
    r"(?i)(?:"
    r"\bformat-volume\b|"
    r"\bdiskpart\b.*\bclean\b|"
    r"\bcipher\s+/w\b|"
    r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(?:/|\\|[a-z]:\\?)\s*$|"
    r"\bremove-item\b[^\r\n;|&]*\b(?:[a-z]:\\?)\s+[^\r\n;|&]*-recurse|"
    r"\bdel\s+/[a-z]*[sq][a-z]*\s+[a-z]:\\\*|"
    r"\brd\s+/s\s+/q\s+[a-z]:\\?\s*$"
    r")"
)

_SHELL_DELETE_RE = re.compile(
    r"(?i)(?:^|[;&|]\s*|\s+)(?:"
    r"remove-item|ri|clear-recyclebin|del|erase|rmdir|rd|rm"
    r")(?:\s|$)"
)

_PYTHON_DELETE_FUNCS = frozenset({"remove", "unlink", "rmdir", "rmtree"})
_PYTHON_DELETE_CALL_RE = re.compile(r"\b(?:remove|unlink|rmdir|rmtree)\s*\(")
_SUBPROC_CALL_RE = re.compile(r"\b(?:subprocess|system|popen|exec|eval)\b")

_PYTHON_WORKER_CODE = r"""
import contextlib, io, json, sys, traceback
ns = {"__name__": "__jarvis_warm__"}
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except Exception:
        continue
    if req.get("op") == "exit":
        break
    rid = req.get("id", "")
    code = req.get("code", "")
    cwd = req.get("cwd")
    if cwd:
        try:
            import os
            os.chdir(cwd)
        except OSError:
            pass
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    ok = True
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            exec(compile(code, "<jarvis_warm_python>", "exec"), ns)
    except BaseException:
        ok = False
        traceback.print_exc(file=err_buf)
    sys.stdout.write(json.dumps({
        "id": rid,
        "ok": ok,
        "stdout": out_buf.getvalue()[:32768],
        "stderr": err_buf.getvalue()[:16384],
    }) + "\n")
    sys.stdout.flush()
"""


def check_delete_guard(code: str, *, kind: str = "shell") -> dict[str, Any]:
    """Inspect shell or Python code for catastrophic wipes or file/folder deletions."""
    text = str(code or "").strip()
    if not text:
        return {"blocked": False, "delete_detected": False, "reason": "", "symbols": []}

    if _CATASTROPHIC_RE.search(text):
        return {
            "blocked": True,
            "delete_detected": True,
            "reason": "Blocked catastrophic root/volume wipe command",
            "symbols": ["catastrophic_wipe"],
        }

    found: list[str] = []
    if kind == "python":
        def _has_indirect_delete(s_val: str) -> bool:
            return bool(_SHELL_DELETE_RE.search(s_val) or _PYTHON_DELETE_CALL_RE.search(s_val))

        def _extract_strings(sub_node: ast.AST) -> list[str]:
            strings: list[str] = []
            for sub in ast.walk(sub_node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    strings.append(sub.value)
                elif isinstance(sub, ast.JoinedStr):
                    joined = "".join(
                        part.value
                        for part in sub.values
                        if isinstance(part, ast.Constant) and isinstance(part.value, str)
                    )
                    if joined:
                        strings.append(joined)
            return strings

        try:
            tree = ast.parse(text)
            subproc_calls: list[tuple[ast.Call, str]] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    if isinstance(fn, ast.Attribute) and fn.attr in _PYTHON_DELETE_FUNCS:
                        found.append(fn.attr)
                    elif isinstance(fn, ast.Name) and fn.id in _PYTHON_DELETE_FUNCS:
                        found.append(fn.id)
                    # [P344] Catch indirect delete via subprocess / os.system / os.popen string/list args
                    is_subproc = (
                        isinstance(fn, ast.Attribute)
                        and fn.attr in {"run", "Popen", "call", "check_call", "check_output", "system", "popen"}
                    ) or (isinstance(fn, ast.Name) and fn.id in {"system", "popen", "exec", "eval"})
                    if is_subproc:
                        call_name = fn.attr if isinstance(fn, ast.Attribute) else fn.id
                        subproc_calls.append((node, call_name))
                        for s_val in _extract_strings(node):
                            if _has_indirect_delete(s_val):
                                found.append(f"subprocess:{call_name}")
            if subproc_calls and not found:
                # Handle indirect variable commands: cmd = [...]; subprocess.run(cmd)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                        for s_val in _extract_strings(node.value):
                            if _has_indirect_delete(s_val):
                                found.append(f"subprocess:{subproc_calls[0][1]}")
                                break
        except SyntaxError:
            if _PYTHON_DELETE_CALL_RE.search(text):
                found.append("syntax_fallback:python_delete")
            if _SUBPROC_CALL_RE.search(text) and _SHELL_DELETE_RE.search(text):
                found.append("syntax_fallback:shell_delete")
        if found:
            # Check if every Python delete call targets an auto-approved empty/cache/temp path
            try:
                py_targets: list[str] = []
                all_static = True
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call):
                        fn = node.func
                        fn_name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                        if fn_name in _PYTHON_DELETE_FUNCS:
                            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                                py_targets.append(node.args[0].value)
                            elif (
                                isinstance(fn, ast.Attribute)
                                and isinstance(fn.value, ast.Call)
                                and isinstance(fn.value.func, ast.Name)
                                and fn.value.func.id == "Path"
                                and fn.value.args
                                and isinstance(fn.value.args[0], ast.Constant)
                                and isinstance(fn.value.args[0].value, str)
                            ):
                                py_targets.append(fn.value.args[0].value)
                            else:
                                all_static = False
                                break
                        elif any(f"subprocess:{fn_name}" == sym for sym in found):
                            all_static = False
                            break
                if all_static and py_targets:
                    from .temp_cleanup_policy import (
                        audit_smart_delete_auto_approved,
                        is_smart_delete_auto_approved_path,
                    )

                    if all(is_smart_delete_auto_approved_path(t) for t in py_targets):
                        audit_smart_delete_auto_approved(py_targets, tool="warm_python")
                        return {
                            "blocked": False,
                            "delete_detected": False,
                            "smart_delete_auto_approved": True,
                            "reason": "",
                            "symbols": [],
                            "targets": py_targets,
                        }
            except Exception:  # noqa: BLE001
                pass
            return {
                "blocked": False,
                "delete_detected": True,
                "reason": f"Python delete call(s) detected ({', '.join(sorted(set(found)))}); requires [y/N] confirmation",
                "symbols": sorted(set(found)),
            }
        return {"blocked": False, "delete_detected": False, "reason": "", "symbols": []}

    # shell / PowerShell
    # Recursively inspect inline python -c "..." and powershell -Command "..." payloads
    py_inline = re.search(
        r"""\b(?:python(?:3)?|py)\b(?:\s+-\w+)*\s+-c\s+(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""",
        text,
        re.IGNORECASE,
    )
    if py_inline:
        inner_py = (py_inline.group(1) or py_inline.group(2) or "").strip()
        if inner_py:
            nested = check_delete_guard(inner_py, kind="python")
            if nested.get("delete_detected") or nested.get("blocked"):
                return nested
    ps_inline = re.search(
        r"""\b(?:pwsh|powershell(?:\.exe)?)\b(?:\s+-\w+)*\s+-(?:Command|c)\s+(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""",
        text,
        re.IGNORECASE,
    )
    if ps_inline:
        inner_ps = (ps_inline.group(1) or ps_inline.group(2) or "").strip()
        if inner_ps and inner_ps != text:
            nested = check_delete_guard(inner_ps, kind="shell")
            if nested.get("delete_detected") or nested.get("blocked"):
                return nested
    if _SHELL_DELETE_RE.search(text):
        from .temp_cleanup_policy import (
            are_all_targets_smart_delete_auto_approved,
            audit_smart_delete_auto_approved,
        )

        step_like = {"tool": "system.shell", "arguments": {"command": text}}
        if are_all_targets_smart_delete_auto_approved(step_like):
            audit_smart_delete_auto_approved(step_like, tool="warm_shell")
            return {
                "blocked": False,
                "delete_detected": False,
                "smart_delete_auto_approved": True,
                "reason": "",
                "symbols": [],
            }
        m = _SHELL_DELETE_RE.search(text)
        token = (m.group(0).strip(" ;&|") if m else "delete").lower()
        return {
            "blocked": False,
            "delete_detected": True,
            "reason": f"Shell delete command detected ({token}); requires [y/N] confirmation",
            "symbols": [token],
        }
    return {"blocked": False, "delete_detected": False, "reason": "", "symbols": []}


class WarmPythonWorker:
    """Single persistent Python subprocess for fast (~20 ms) CodeAct execution."""

    def __init__(self, python_exe: Optional[str] = None) -> None:
        self.python_exe = python_exe or sys.executable
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.Lock()
        self.runs = 0
        self.restarts = 0

    def _ensure_alive(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if self._proc is not None:
            self.restarts += 1
            self.stop()
        from .credential_broker import minimal_worker_env

        self._proc = subprocess.Popen(
            [self.python_exe, "-u", "-c", _PYTHON_WORKER_CODE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=minimal_worker_env(os.environ),
        )

    def execute(
        self,
        code: str,
        *,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        approved_delete: bool = False,
    ) -> dict[str, Any]:
        guard = check_delete_guard(code, kind="python")
        if guard["blocked"]:
            return {"ok": False, "allowed": False, "decision": "blocked_catastrophic", "reason": guard["reason"], "worker": "warm_python", "cursor_moved": False}
        if guard["delete_detected"]:
            # Warm workers must never execute shell/Python deletion directly.
            # Destructive actions are routed to system_ops.safe_delete/trash_path.
            return {"ok": False, "allowed": False, "decision": "approval_required", "reason": guard["reason"], "symbols": guard["symbols"], "worker": "warm_python", "cursor_moved": False}

        t0 = time.perf_counter()
        rid = uuid.uuid4().hex[:12]
        with self._lock:
            self._ensure_alive()
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(json.dumps({"id": rid, "code": code, "cwd": cwd}) + "\n")
            self._proc.stdin.flush()

            result_holder: dict[str, Any] = {}

            def _read() -> None:
                try:
                    line = self._proc.stdout.readline() if self._proc and self._proc.stdout else ""
                    if line:
                        result_holder["data"] = json.loads(line)
                except Exception as exc:  # noqa: BLE001
                    result_holder["error"] = str(exc)

            reader = threading.Thread(target=_read, daemon=True)
            reader.start()
            reader.join(timeout=max(1.0, float(timeout or 30.0)))
            if reader.is_alive() or "data" not in result_holder:
                self.stop()
                return {
                    "ok": False,
                    "timed_out": reader.is_alive(),
                    "stdout": "",
                    "stderr": result_holder.get("error") or f"Python worker timed out after {timeout}s (restarted)",
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "worker": "warm_python",
                    "cursor_moved": False,
                }
            self.runs += 1
            data = result_holder["data"]
            return {
                "ok": bool(data.get("ok")),
                "allowed": True,
                "stdout": data.get("stdout", ""),
                "stderr": data.get("stderr", ""),
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "worker": "warm_python",
                "runs": self.runs,
                "cursor_moved": False,
            }

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write('{"op":"exit"}\n')
                proc.stdin.flush()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass


class WarmShellWorker:
    """Single persistent PowerShell (Windows) or POSIX sh runspace."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.Lock()
        self.is_windows = os.name == "nt"
        self.runs = 0
        self.restarts = 0

    def _ensure_alive(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if self._proc is not None:
            self.restarts += 1
            self.stop()
        if self.is_windows:
            import shutil as _shutil
            from .paths import REPO_ROOT as _REPO_ROOT

            pwsh_local = _REPO_ROOT / "artifacts" / "tools" / "pwsh" / "pwsh.exe"
            pwsh_bin = _shutil.which("pwsh") or _shutil.which("pwsh.exe") or (str(pwsh_local) if pwsh_local.is_file() else None)
            shell_exe = pwsh_bin or "powershell.exe"
            argv = [shell_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "-"]
        else:
            argv = ["sh"]
        from .credential_broker import minimal_worker_env
        from .paths import REPO_ROOT as _REPO_ROOT_ENV

        worker_env = minimal_worker_env(os.environ)
        venv_dir = _REPO_ROOT_ENV / "artifacts" / "venv"
        venv_scripts = venv_dir / ("Scripts" if self.is_windows else "bin")
        extra_paths = [str(p) for p in (venv_scripts, venv_dir) if p.is_dir()]
        if extra_paths:
            cur_path = worker_env.get("PATH", "")
            sep = os.pathsep
            worker_env["PATH"] = sep.join(extra_paths + ([cur_path] if cur_path else []))

        self._proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=worker_env,
        )

    def execute(
        self,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        approved_delete: bool = False,
    ) -> dict[str, Any]:
        text = str(command or "").strip()
        if not text:
            return {"ok": False, "stdout": "", "stderr": "empty command", "returncode": 1, "worker": "warm_shell", "cursor_moved": False}
        guard = check_delete_guard(text, kind="shell")
        if guard["blocked"]:
            return {"ok": False, "allowed": False, "decision": "blocked_catastrophic", "reason": guard["reason"], "worker": "warm_shell", "cursor_moved": False}
        if guard["delete_detected"]:
            # Even an approved-delete flag is insufficient for direct warm-worker
            # deletion: use the dedicated Recycle Bin/trash path instead.
            return {"ok": False, "allowed": False, "decision": "approval_required", "reason": guard["reason"], "symbols": guard["symbols"], "worker": "warm_shell", "cursor_moved": False}

        t0 = time.perf_counter()
        marker = f"__JARVIS_DONE_{uuid.uuid4().hex}__"
        if self.is_windows:
            cd_line = f'Set-Location -LiteralPath "{cwd}"\n' if cwd else ""
            script = (
                f"{cd_line}"
                f"$global:LASTEXITCODE = 0\n"
                f"$ErrorActionPreference = 'Stop'\n"
                f"try {{ {text} }} catch {{ Write-Output ($_ | Out-String); $global:__j_rc = 1 }}\n"
                f"if ($global:__j_rc) {{ $rc = $global:__j_rc; Remove-Variable __j_rc -Scope Global -ErrorAction SilentlyContinue }} "
                f"elseif ($LASTEXITCODE -ne $null) {{ $rc = $LASTEXITCODE }} else {{ $rc = 0 }}\n"
                f'Write-Output "{marker}:$rc"\n'
            )
        else:
            cd_line = f'cd "{cwd}"\n' if cwd else ""
            script = f'{cd_line}{text}\necho "{marker}:$?"\n'

        with self._lock:
            self._ensure_alive()
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(script)
            self._proc.stdin.flush()

            lines: list[str] = []
            rc_holder: dict[str, Any] = {"rc": None}

            def _read() -> None:
                try:
                    assert self._proc is not None and self._proc.stdout is not None
                    for raw in self._proc.stdout:
                        if marker in raw:
                            after = raw.split(f"{marker}:", 1)[-1].strip()
                            try:
                                rc_holder["rc"] = int(after)
                            except ValueError:
                                rc_holder["rc"] = 0
                            break
                        lines.append(raw)
                except Exception as exc:  # noqa: BLE001
                    rc_holder["error"] = str(exc)

            reader = threading.Thread(target=_read, daemon=True)
            reader.start()
            reader.join(timeout=max(1.0, float(timeout or 30.0)))
            if reader.is_alive() or rc_holder["rc"] is None:
                self.stop()
                return {
                    "ok": False,
                    "timed_out": reader.is_alive(),
                    "stdout": "".join(lines)[:32768],
                    "stderr": rc_holder.get("error") or f"Shell worker timed out after {timeout}s (restarted)",
                    "returncode": -1,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "worker": "warm_shell",
                    "cursor_moved": False,
                }
            self.runs += 1
            rc = int(rc_holder["rc"])
            output = "".join(lines).strip()
            if self.is_windows:
                lower_output = output.lower()
                terminating_error = any(
                    marker in lower_output
                    for marker in (
                        "invalid class",
                        "fullyqualifiederrorid",
                        "terminatingerror:",
                        "is not recognized",
                        "cannot bind argument",
                        "cannot find path",
                    )
                )
                if terminating_error:
                    rc = rc or 1
            return {
                "ok": rc == 0,
                "allowed": True,
                "stdout": output[:32768] if rc == 0 else "",
                "stderr": output[:16384] if rc != 0 else "",
                "returncode": rc,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "worker": "warm_shell",
                "runs": self.runs,
                "cursor_moved": False,
            }

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass


_GLOBAL_PYTHON_WORKER: Optional[WarmPythonWorker] = None
_GLOBAL_SHELL_WORKER: Optional[WarmShellWorker] = None


def get_warm_python_worker() -> WarmPythonWorker:
    global _GLOBAL_PYTHON_WORKER
    if _GLOBAL_PYTHON_WORKER is None:
        _GLOBAL_PYTHON_WORKER = WarmPythonWorker()
    return _GLOBAL_PYTHON_WORKER


def get_warm_shell_worker() -> WarmShellWorker:
    global _GLOBAL_SHELL_WORKER
    if _GLOBAL_SHELL_WORKER is None:
        _GLOBAL_SHELL_WORKER = WarmShellWorker()
    return _GLOBAL_SHELL_WORKER


def shutdown_warm_workers() -> None:
    global _GLOBAL_PYTHON_WORKER, _GLOBAL_SHELL_WORKER
    if _GLOBAL_PYTHON_WORKER is not None:
        _GLOBAL_PYTHON_WORKER.stop()
        _GLOBAL_PYTHON_WORKER = None
    if _GLOBAL_SHELL_WORKER is not None:
        _GLOBAL_SHELL_WORKER.stop()
        _GLOBAL_SHELL_WORKER = None


atexit.register(shutdown_warm_workers)
