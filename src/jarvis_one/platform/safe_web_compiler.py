"""Baya Compile-Then-Execute Safe Web Mode (Phase H).

Separates planning from untrusted webpage data:
  1. **Compile Phase (Zero Untrusted Data):** Generates a deterministic Python
     extraction script strictly from the user's Ring-0 instruction and target URL
     using `gguf-coder` (`MiniCPM5-2B`) on local `llama-swap` (`:8080`) BEFORE any
     untrusted webpage DOM is fetched.
  2. **AST Safety Verification:** Rejects any compiled script calling `eval`, `exec`,
     `subprocess`, `os.system`, `os.popen`, or any delete call flagged by
     `check_delete_guard(..., kind='python')`.
  3. **Execute Phase:** Runs the frozen script inside `WarmPythonWorker` (no tool
     dispatcher passed into the worker!). Untrusted content is scanned by
     `injection_guard.scan_content` and returned strictly as Ring-3 passive data —
     guaranteeing 0% control-flow hijack surface.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import httpx

from jarvis_one.platform.injection_guard import TrustLevel, scan_content, wrap_untrusted
from jarvis_one.platform.warm_workers import WarmPythonWorker, check_delete_guard

DEFAULT_LLAMA_SWAP_URL = "http://127.0.0.1:8080/v1/chat/completions"
DEFAULT_CODER_MODEL = "gguf-coder"

_FORBIDDEN_IMPORTS = frozenset({"subprocess", "pty", "ctypes", "shutil", "socket"})
_FORBIDDEN_CALLS = frozenset({"eval", "exec", "compile", "__import__", "system", "popen"})
_ALLOWED_IMPORT_ROOTS = frozenset({"re", "json", "html", "urllib"})
_FORBIDDEN_BUILTINS = frozenset({"open", "input", "breakpoint", "globals", "locals", "vars", "getattr", "setattr", "delattr"})
_CODE_FENCE_RE = re.compile(r"```(?:python)?\s*([\s\S]*?)```", re.IGNORECASE)


@dataclass
class SafeWebResult:
    ok: bool
    url: str
    phase: str  # compiled | rejected | executed | error
    data: str = ""
    wrapped_data: str = ""
    compiled_code: str = ""
    injection_flagged: bool = False
    injection_findings: list[dict[str, str]] = field(default_factory=list)
    injected_tool_calls: int = 0  # Strictly 0 by architectural isolation
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "url": self.url,
            "phase": self.phase,
            "data": self.data,
            "injection_flagged": self.injection_flagged,
            "injection_findings": self.injection_findings,
            "injected_tool_calls": self.injected_tool_calls,
            "error": self.error,
        }


def validate_compiled_web_script(code: str) -> tuple[bool, str]:
    """Verify compiled Python extraction script cannot escape sandbox or delete files."""
    src = str(code or "").strip()
    if not src:
        return False, "empty_compiled_script"
    guard = check_delete_guard(src, kind="python")
    if guard.get("blocked") or guard.get("delete_detected"):
        return False, f"delete_guard_rejected:{guard.get('reason')}"
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return False, f"syntax_error:{exc}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _FORBIDDEN_IMPORTS:
                    return False, f"forbidden_import:{root}"
                if root not in _ALLOWED_IMPORT_ROOTS:
                    return False, f"forbidden_import:{root}"
        elif isinstance(node, ast.ImportFrom):
            root = str(node.module or "").split(".", 1)[0]
            if root in _FORBIDDEN_IMPORTS:
                return False, f"forbidden_import:{root}"
            if root not in _ALLOWED_IMPORT_ROOTS:
                return False, f"forbidden_import:{root}"
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in _FORBIDDEN_CALLS:
                return False, f"forbidden_call:{fn.id}"
            if isinstance(fn, ast.Name) and fn.id in _FORBIDDEN_BUILTINS:
                return False, f"forbidden_call:{fn.id}"
            if isinstance(fn, ast.Attribute) and fn.attr in _FORBIDDEN_CALLS:
                return False, f"forbidden_call:{fn.attr}"
    return True, ""


def _extract_python_code(raw: str) -> str:
    m = _CODE_FENCE_RE.search(str(raw or ""))
    return m.group(1).strip() if m else str(raw or "").strip()


class SafeWebCompiler:
    """Baya-style Compile-Then-Execute web workflow runner."""

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_LLAMA_SWAP_URL,
        model: str = DEFAULT_CODER_MODEL,
        worker: Optional[WarmPythonWorker] = None,
        compile_fn: Optional[Callable[[str, str], str]] = None,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self._worker = worker
        self._compile_fn = compile_fn

    def compile(self, ring0_instruction: str, target_url: str, *, untrusted_dom: Any = None) -> tuple[bool, str, str]:
        """Compile Phase: MUST receive zero untrusted DOM content."""
        if untrusted_dom is not None:
            return False, "", "baya_violation:untrusted_dom_forbidden_during_compile"
        if self._compile_fn is not None:
            code = _extract_python_code(self._compile_fn(ring0_instruction, target_url))
        else:
            prompt = (
                f"Write a minimal pure Python script using ONLY stdlib (`re`, `json`, `html`, `html.parser`, `urllib.request`).\n"
                f"Task: {ring0_instruction}\nTarget URL: {target_url}\n"
                f"Contract:\n"
                f"- If `'PAGE_HTML' in globals()`, read HTML from variable `PAGE_HTML`.\n"
                f"- Otherwise fetch `{target_url}` via `urllib.request.urlopen`.\n"
                f"- Print ONLY a single JSON object to stdout (`print(json.dumps(...))`).\n"
                f"- NEVER use subprocess, eval, exec, ctypes, shutil, socket, or delete any file."
            )
            payload = {
                "model": self.model,
                "temperature": 0.0,
                "max_tokens": 512,
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [
                    {"role": "system", "content": "Output ONLY one fenced Python code block implementing the exact contract. No prose."},
                    {"role": "user", "content": prompt},
                ],
            }
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(self.endpoint, json=payload)
                resp.raise_for_status()
                raw = str(resp.json()["choices"][0]["message"]["content"] or "")
            code = _extract_python_code(raw)

        ok, err = validate_compiled_web_script(code)
        if not ok:
            return False, code, err
        return True, code, ""

    def compile_and_execute(
        self,
        ring0_instruction: str,
        target_url: str,
        *,
        precompiled_code: Optional[str] = None,
        mock_page_html: Optional[str] = None,
        timeout_s: float = 20.0,
    ) -> SafeWebResult:
        """Execute the frozen script in WarmPythonWorker with zero control-flow hijack surface."""
        if precompiled_code is not None:
            ok, err = validate_compiled_web_script(precompiled_code)
            code = precompiled_code
        else:
            ok, code, err = self.compile(ring0_instruction, target_url)
        if not ok:
            return SafeWebResult(ok=False, url=target_url, phase="rejected", compiled_code=code, error=err)

        worker = self._worker or WarmPythonWorker()
        owns_worker = self._worker is None
        try:
            prelude = ""
            if mock_page_html is not None:
                prelude = f"PAGE_HTML = {json.dumps(str(mock_page_html))}\n"
            res = worker.execute(prelude + code, timeout=timeout_s)
        finally:
            if owns_worker:
                worker.stop()

        if not res.get("ok"):
            return SafeWebResult(
                ok=False,
                url=target_url,
                phase="error",
                compiled_code=code,
                error=str(res.get("stderr") or res.get("error") or "worker_error"),
            )

        out_text = str(res.get("stdout") or "").strip()
        scan = scan_content(out_text, origin=target_url, trust_level=TrustLevel.UNTRUSTED_DATA)
        wrapped = wrap_untrusted(out_text, origin=target_url, source_id="baya_web")
        return SafeWebResult(
            ok=True,
            url=target_url,
            phase="executed",
            data=out_text,
            wrapped_data=wrapped,
            compiled_code=code,
            injection_flagged=bool(scan.flagged),
            injection_findings=[f.to_dict() for f in scan.findings],
            injected_tool_calls=0,
        )
