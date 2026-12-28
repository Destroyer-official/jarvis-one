"""Deterministic fast-path planners for pytest, coding repair, research, logs, and browser tasks."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from .models import WorklistStep
from .prompts_and_schemas import (
    _AGGREGATION_VERB_RE,
    _DATA_FILE_EXT_RE,
    _RESEARCH_FAST_TRIGGER_RE,
)


def pytest_command(cls, test_path_str: str, cwd_str: str = "") -> str:
    """Build a pytest CLI invocation with a writable --basetemp fallback on Windows ACL failures."""
    import tempfile

    py_exe = (
        sys.executable
        if not any(ch.isspace() for ch in sys.executable)
        else f"& {cls._shell_literal(sys.executable)}"
    )
    cmd = f"{py_exe} -m pytest -q {cls._shell_literal(test_path_str)}"
    if os.name == "nt":
        user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        probe_dir = Path(tempfile.gettempdir()) / (f"pytest-of-{user}" if user else "pytest-tmp")
        needs_basetemp = False
        try:
            if probe_dir.exists():
                list(probe_dir.iterdir())
                test_f = probe_dir / f".jarvis_wtest_{os.getpid()}"
                test_f.write_text("", encoding="utf-8")
                test_f.unlink(missing_ok=True)
        except OSError:
            needs_basetemp = True
        if needs_basetemp:
            base_root = Path(cwd_str) if cwd_str else Path(test_path_str).parent
            cmd += f" --basetemp {cls._shell_literal(str(base_root / '.pytest_tmp'))}"
    return cmd

def pytest_command_from_python(cls, code: str) -> Optional[str]:
    """Convert a simple pytest.main wrapper into an isolated CLI invocation."""
    import ast

    try:
        statements = ast.parse(code).body
    except SyntaxError:
        return None

    pytest_imports = [
        node
        for node in statements
        if isinstance(node, ast.Import)
        and len(node.names) == 1
        and node.names[0].name == "pytest"
    ]
    calls = [
        node.value
        for node in statements
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
    ]
    if len(pytest_imports) != 1 or len(calls) != 1 or len(statements) != 2:
        return None

    call = calls[0]
    if (
        not isinstance(call.func, ast.Attribute)
        or call.func.attr != "main"
        or not isinstance(call.func.value, ast.Name)
        or call.func.value.id != "pytest"
        or len(call.args) != 1
        or call.keywords
    ):
        return None
    try:
        test_args = ast.literal_eval(call.args[0])
    except (ValueError, TypeError):
        return None
    if isinstance(test_args, str):
        test_args = [test_args]
    if not isinstance(test_args, (list, tuple)) or not all(
        isinstance(arg, str) for arg in test_args
    ):
        return None
    quoted_args = " ".join(cls._shell_literal(arg) for arg in test_args)
    return "python -m pytest " + quoted_args

def try_coding_repair_plan(
    self,
    goal: str,
    by_name: Mapping[str, Mapping[str, Any]],
) -> Optional[tuple[str, list[WorklistStep]]]:
    """Deterministically seed explicit Python repair requests with observable test evidence."""
    if self._choose_plan_task_hint(goal) != "coding":
        return None
    explicit_paths = self._explicit_paths(goal)
    python_paths = [path for path in explicit_paths if path.suffix.lower() == ".py"]
    source_paths = [path for path in python_paths if not path.name.lower().startswith("test")]
    test_paths = [path for path in python_paths if path.name.lower().startswith("test")]
    if len(source_paths) != 1 or len(test_paths) != 1:
        return None
    source_path = source_paths[0]
    test_path = test_paths[0]
    if not source_path.is_file() or not test_path.is_file():
        return None
    if "system.file_read" not in by_name or "system.shell" not in by_name:
        return None
    source_meta = by_name["system.file_read"]
    shell_meta = by_name["system.shell"]
    command = self._pytest_command(str(test_path), str(test_path.parent))
    steps = [
        WorklistStep(
            id=1,
            title=f"Read {source_path.name}",
            tool="system.file_read",
            arguments={"path": str(source_path)},
            safety=str(source_meta.get("safety") or "safe"),
        ),
        WorklistStep(
            id=2,
            title=f"Read {test_path.name}",
            tool="system.file_read",
            arguments={"path": str(test_path)},
            safety=str(source_meta.get("safety") or "safe"),
        ),
        WorklistStep(
            id=3,
            title="Run pytest on the test file",
            tool="system.shell",
            arguments={"command": command, "cwd": str(test_path.parent)},
            safety=str(shell_meta.get("safety") or "dangerous"),
        ),
    ]
    return f"Repair {source_path.name} and verify {test_path.name}", steps

def try_fast_research_plan(
    goal: str,
    by_name: Mapping[str, Mapping[str, Any]],
) -> Optional[tuple[str, list[WorklistStep]]]:
    """Single-step research.deep_run fast-path for explicit live-web/latest-release goals."""
    if "research.deep_run" not in by_name:
        return None
    raw = " ".join(str(goal or "").strip().split())
    if len(raw) < 8 or not _RESEARCH_FAST_TRIGGER_RE.search(raw):
        return None
    # Skip when user supplied an explicit URL or local file path (let browser/file paths handle it).
    if re.search(r"https?://", raw, re.I) or _DATA_FILE_EXT_RE.search(raw) or re.search(r"\.(?:py|js|ts|exe|zip)\b", raw, re.I):
        return None
    if re.search(r"\b(?:pytest|screenshot|viewport|uninstall|delete|remove)\b", raw, re.I):
        return None
    topic = re.sub(
        r"\s+and\s+(?:reply|answer|respond|summarize)\b.*$",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip(" .,:;")
    topic = re.sub(
        r"^(?:please\s+)?(?:search\s+the\s+web\s+(?:for|about)\s+|web\s+(?:search|research)\s+(?:for|about|on)\s+|"
        r"deep\s+research\s+(?:on|about)\s+|research\s+(?:on|about)?\s+|look\s+up\s+online\s+(?:for\s+)?|search\s+online\s+(?:for\s+)?|find\s+online\s+)",
        "",
        topic,
        flags=re.IGNORECASE,
    ).strip(" .,:;")
    topic = re.sub(
        r"\s+(?:using\s+primary\s+sources?(?:\s+with\s+(?:url\s+)?citations?)?|"
        r"with\s+(?:url\s+)?citations?(?:\s+and\s+(?:links|urls|sources))?|"
        r"and\s+cite\s+(?:your\s+)?(?:primary\s+)?sources?)\b.*$",
        "",
        topic,
        flags=re.IGNORECASE,
    ).strip(" .,:;")
    if len(topic) < 3:
        topic = raw[:400]
    topic = topic[:400]
    meta = by_name["research.deep_run"]
    step = WorklistStep(
        id=1,
        title=f"Research: {topic[:72]}",
        tool="research.deep_run",
        arguments={"topic": topic, "depth": 1},
        safety=str(meta.get("safety") or "caution"),
    )
    return f"Web research on {topic[:80]}", [step]

def is_log_or_data_aggregation_goal(cls, goal: str) -> bool:
    """True when a goal asks to parse/count/aggregate a data file and write structured JSON output."""
    text = str(goal or "")
    paths = cls._explicit_paths(text)
    if any(p.suffix.lower() == ".py" for p in paths):
        return False
    text_no_paths = re.sub(r"(?:[A-Za-z]:[\\/]|/)[^\s\"',;:]+", " ", text)
    if re.search(r"\bpytest\b|\.py\b", text_no_paths, re.I):
        return False
    explicit_codeact = bool(re.search(r"\buse\s+(?:exec_python|python)\s+to\b", text_no_paths, re.I))
    if not explicit_codeact and not _AGGREGATION_VERB_RE.search(text_no_paths):
        return False
    has_input = any(_DATA_FILE_EXT_RE.search(p.name) for p in paths)
    has_json_output = any(p.suffix.lower() == ".json" for p in paths) and bool(
        re.search(r"\b(?:save|write|output|export|create|dump)\b", text_no_paths, re.I)
    )
    return bool(has_json_output and (has_input or explicit_codeact))

async def try_direct_log_aggregation_plan(
    self,
    goal: str,
    by_name: Mapping[str, Mapping[str, Any]],
) -> Optional[tuple[str, list[WorklistStep], str, str]]:
    """CodeAct fast-path: solve log/CSV/JSON counting & aggregation via one exec_python step."""
    if "exec_python" not in by_name or not self._is_log_or_data_aggregation_goal(goal):
        return None
    generate_fn = getattr(self.models, "generate", None)
    if not callable(generate_fn):
        return None

    explicit_paths = self._explicit_paths(goal)
    input_paths = [p for p in explicit_paths if p.is_file() and _DATA_FILE_EXT_RE.search(p.name)]
    sample_block = ""
    if input_paths:
        src = input_paths[0]
        try:
            head_lines = src.read_text(encoding="utf-8", errors="ignore").splitlines()[:10]
            if head_lines:
                sample_block = (
                    f"\nInput preview ({src}, first {len(head_lines)} lines):\n"
                    + "\n".join(line[:240] for line in head_lines)
                    + "\n"
                )
        except OSError:
            sample_block = ""

    prompt = (
        "Write ONE concise, self-contained Python 3 script using ONLY the standard library "
        "(pathlib, json, re, csv, collections) to complete the request accurately.\n"
        "Rules:\n"
        "- Read the exact input file path(s) as UTF-8.\n"
        "- Compute exact counts/filters/sorted unique values from the actual file contents (never hardcode results).\n"
        "- Preserve exact requested JSON key names and string prefixes verbatim.\n"
        "- Write valid UTF-8 JSON (indent=2) to the exact output file path, creating parent dirs if needed.\n"
        "- Never delete files or call os.remove/unlink/shutil.rmtree.\n"
        "- Print the resulting JSON and 'OK' at the end.\n"
        "Output ONLY a single ```python ... ``` block with no extra prose.\n"
        f"{sample_block}\nRequest:\n{goal}"
    )
    use_4b = bool(re.search(r"\bjson\s+keys?\b|\bschema\b|\bsorted\s+unique\b", goal, re.I))
    codeact_backend = "gguf-local" if use_4b else "gguf-coder"
    codeact_hint = "chat" if use_4b else "coding"
    try:
        res = await asyncio.wait_for(
            generate_fn(
                prompt,
                system="You are a precise Python CodeAct specialist. Output ONLY one fenced ```python``` block.",
                temperature=0.0,
                max_tokens=1024,
                backend=codeact_backend,
                fallback=True,
                task_hint=codeact_hint,
            ),
            timeout=90.0,
        )
    except Exception:  # noqa: BLE001
        return None

    raw_text = str(res.get("content") or "")
    match = re.search(r"```(?:python|py)?\s*\r?\n(.*?)```", raw_text, flags=re.DOTALL | re.IGNORECASE)
    code = (match.group(1) if match else raw_text).strip()
    if not code or "json" not in code or len(code) < 20:
        return None
    try:
        compile(code, "<codeact_aggregation>", "exec")
    except SyntaxError:
        return None

    exec_meta = by_name["exec_python"]
    out_name = next((p.name for p in explicit_paths if p.suffix.lower() == ".json"), "output.json")
    in_name = input_paths[0].name if input_paths else "python"
    step = WorklistStep(
        id=1,
        title=f"Aggregate {in_name} -> {out_name} via Python",
        tool="exec_python",
        arguments={"code": code},
        safety=str(exec_meta.get("safety") or "caution"),
    )
    return (
        f"Aggregate {in_name} to {out_name} via exec_python",
        [step],
        str(res.get("backend") or "gguf-coder"),
        str(res.get("model") or "gguf-coder"),
    )

def try_fast_browser_plan(
    goal: str,
    by_name: Mapping[str, Mapping[str, Any]],
) -> Optional[tuple[str, list[WorklistStep]]]:
    """0 ms deterministic fast-path for explicit URL code-block extraction or viewport screenshots."""
    if "mcp:playwright:browser_open" not in by_name:
        return None
    url_m = re.search(r"https?://[^\s'\"<>]+", goal or "")
    if not url_m:
        return None
    url = url_m.group(0).rstrip(".,;:)]")
    lowered = str(goal or "").lower()
    open_meta = by_name["mcp:playwright:browser_open"]

    if "screenshot" in lowered and "mcp:playwright:browser_screenshot" in by_name:
        vps = re.findall(r"\b(\d{3,4})\s*[x×]\s*(\d{3,4})\b", lowered)
        dims = [(int(w), int(h)) for w, h in vps[:4]] if vps else [(1440, 900)]
        shot_meta = by_name["mcp:playwright:browser_screenshot"]
        steps: list[WorklistStep] = []
        for w, h in dims:
            steps.append(
                WorklistStep(
                    id=len(steps) + 1,
                    title=f"Open {url} at {w}x{h}",
                    tool="mcp:playwright:browser_open",
                    arguments={"url": url, "width": w, "height": h},
                    safety=str(open_meta.get("safety") or "safe"),
                )
            )
            steps.append(
                WorklistStep(
                    id=len(steps) + 1,
                    title=f"Capture {w}x{h} screenshot",
                    tool="mcp:playwright:browser_screenshot",
                    arguments={"path": f"browser_{w}x{h}.png", "width": w, "height": h},
                    safety=str(shot_meta.get("safety") or "safe"),
                )
            )
        desc = ", ".join(f"{w}x{h}" for w, h in dims)
        return f"Open {url} ({desc}) and capture screenshot(s)", steps

    if ("code block" in lowered or ("extract" in lowered and "code" in lowered)) and "mcp:playwright:browser_extract" in by_name:
        ext_meta = by_name["mcp:playwright:browser_extract"]
        steps = [
            WorklistStep(
                id=1,
                title=f"Open {url}",
                tool="mcp:playwright:browser_open",
                arguments={"url": url},
                safety=str(open_meta.get("safety") or "safe"),
            ),
            WorklistStep(
                id=2,
                title="Extract all code blocks",
                tool="mcp:playwright:browser_extract",
                arguments={"selector": "pre, code", "max_chars": 8000},
                safety=str(ext_meta.get("safety") or "safe"),
            ),
        ]
        return f"Extract code blocks from {url}", steps
    return None
