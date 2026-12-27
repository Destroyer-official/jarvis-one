"""Pure goal classification, formatting, and verification helpers for WorklistOrchestrator."""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional, Sequence

from .prompts_and_schemas import (
    _BYTE_SIZE_KEYS,
    _CASUAL_CHECKIN_RE,
    _CASUAL_CONCRETE_TARGET_RE,
    _CASUAL_SHORT_RE,
    _INTERNAL_TAG_RE,
    _MULTISOURCE_MEMORY_AUDIT_RE,
    _SIMPLE_IDENTITY_RE,
    _SOFTWARE_REQUEST,
    _TOKEN_RE,
    _URL_OR_FILE_EXT_RE,
)

if TYPE_CHECKING:
    from ..orchestrator import WorklistRun, WorklistStep

def _software_request(goal):
    match = _SOFTWARE_REQUEST.fullmatch(" ".join(goal.split()).rstrip("?.!"))
    if match and not re.search(r"\b(and|then|after|or)\b", match["name"], re.I):
        return match
    return None


def is_casual_checkin(text: str) -> bool:
    """Return True for pure greetings/check-ins without concrete OS/app/file/URL targets."""
    raw = str(text or "").strip()
    if not raw or _URL_OR_FILE_EXT_RE.search(raw):
        return False
    if _CASUAL_SHORT_RE.match(raw):
        return True
    cleaned = re.sub(r"[—–\-_,;:]+", " ", raw)
    cleaned = " ".join(cleaned.split())
    if not cleaned or len(cleaned.split()) > 12:
        return False
    if _CASUAL_CONCRETE_TARGET_RE.search(cleaned):
        return False
    return bool(_CASUAL_CHECKIN_RE.match(cleaned))


def is_simple_identity_fact_query(text: str) -> bool:
    """Return True for simple personal identity lookups (excluding multi-source audits)."""
    normalized = " ".join(str(text or "").replace("’", "'").split())
    if not normalized or _MULTISOURCE_MEMORY_AUDIT_RE.search(normalized):
        return False
    return bool(_SIMPLE_IDENTITY_RE.search(normalized))


def build_chat_turn_prefix(is_casual: bool) -> str:
    """Appended inside the user turn (after frozen system prompt) so token 0 never drifts."""
    if is_casual:
        return "[Brief casual exchange: reply naturally in 1-2 crisp sentences; no task is pending.]\n"
    return ""


def sanitize_chat_reply(text: str) -> str:
    """Deterministic guardrail — catches leaked internal tags with 100% reliability."""
    return _INTERNAL_TAG_RE.sub("", text).strip()


def _is_valid_image_b64(value: Any) -> bool:
    """Return True only when `value` looks like genuine base64-encoded image bytes."""
    if not isinstance(value, str):
        return False
    raw = re.sub(r"\s+", "", value.strip())
    if raw.startswith("data:") and ";base64," in raw:
        raw = raw.split(";base64,", 1)[1]
    if len(raw) < 32:
        return False
    try:
        decoded = base64.b64decode(raw, validate=True)
    except Exception:  # noqa: BLE001
        return False
    if decoded.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"RIFF", b"BM")):
        return len(decoded) >= 24
    return len(raw) >= 512 and len(decoded) >= 384


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(str(text or "").lower()))


def _compact_schema(params: Any) -> str:
    if not isinstance(params, Mapping):
        return "{}"
    props = params.get("properties")
    if not isinstance(props, Mapping) or not props:
        return "{}"
    required = set(params.get("required") or [])
    parts: list[str] = []
    for name, info in list(props.items())[:8]:
        if name == "approved":
            continue
        if isinstance(info, Mapping) and isinstance(info.get("enum"), list) and info["enum"]:
            ptype = "enum(" + "|".join(str(v) for v in info["enum"][:5]) + ")"
        else:
            ptype = info.get("type", "any") if isinstance(info, Mapping) else "any"
        req = " [required]" if name in required else ""
        parts.append(f"{name}{req}: {ptype}")
    return "(" + ", ".join(parts) + ")"


def _truncate_json(value: Any, limit: int = 800) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(value)
    if len(text) > limit:
        return text[:limit] + "...(truncated)"
    return text


def _humanize_byte_fields(value: Any) -> Any:
    """Convert raw >1 MiB integer byte counts into exact GB strings for accurate SLM synthesis."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if (
                str(k) in _BYTE_SIZE_KEYS
                and isinstance(v, int)
                and not isinstance(v, bool)
                and v >= 1_048_576
            ):
                out[f"{k}_gb"] = f"{round(v / (1024 ** 3), 2)} GB"
            else:
                out[str(k)] = _humanize_byte_fields(v)
        return out
    if isinstance(value, list):
        return [_humanize_byte_fields(item) for item in value]
    return value


def _result_has_failure(result: Any) -> Optional[str]:
    if not isinstance(result, Mapping):
        return None
    if result.get("allowed") is False and result.get("decision") not in {"approval_required"}:
        return str(result.get("reason") or result.get("decision") or "blocked")
    if result.get("available") is False and (result.get("reason") or result.get("error")):
        return str(result.get("reason") or result.get("error"))
    if result.get("ok") is False:
        rc = result.get("returncode")
        return str(
            result.get("error")
            or result.get("reason")
            or result.get("stderr")
            or (f"returncode={rc}" if rc not in (None, 0) else "tool returned ok=False")
        )
    if result.get("error") and not result.get("ok", True):
        return str(result.get("error"))
    if result.get("is_error") is True:
        return str(result.get("text") or "MCP tool returned an error")
    # MCP wrappers (e.g. Playwright) may return is_error=False with JSON {"ok": false, "error": "..."} inside text.
    raw_text = result.get("text")
    if isinstance(raw_text, str) and raw_text.lstrip().startswith("{"):
        try:
            inner = json.loads(raw_text)
            if isinstance(inner, Mapping) and inner.get("ok") is False:
                return str(inner.get("error") or inner.get("reason") or "MCP tool returned ok=false")
        except Exception:  # noqa: BLE001
            pass
    return None


def is_tier0_reflex_plan(backend_used: str | None, steps: Sequence[WorklistStep]) -> bool:
    return (
        backend_used == "deterministic"
        and len(steps) == 1
        and steps[0].tool in {
            "system.time",
            "system.volume_set",
            "system.mute",
            "system.power",
            "system.disks",
            "system.lock",
            "automation.screenshot",
        }
    )


def is_tool_permitted(
    item: Mapping[str, Any],
    *,
    forbidden_tools: Sequence[str] = (),
    forbidden_prefixes: Sequence[str] = (),
    forbid_dangerous: bool = False,
) -> bool:
    name = str(item.get("name") or "")
    if forbid_dangerous and str(item.get("safety") or "safe") == "dangerous":
        return False
    if name in forbidden_tools or any(name.startswith(p) for p in forbidden_prefixes):
        return False
    return True


def sanitize_memory_snippet(text: str) -> str:
    """Strip role-spoofing / directive lines before placing recalled memory into system context."""
    cleaned_lines: list[str] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(("system:", "assistant:", "developer:", "ignore previous", "<|im_start|>", "<think>", "</think>")):
            continue
        cleaned_lines.append(line)
    return " ".join(cleaned_lines)[:360]


def extract_thinking(res: Mapping[str, Any]) -> str:
    for key in ("thinking", "reasoning", "reasoning_content"):
        val = res.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:2000]
    raw = str(res.get("content") or res.get("raw_content") or "")
    match = re.search(r"<think>([\s\S]*?)</think>", raw, re.IGNORECASE)
    if match:
        return match.group(1).strip()[:2000]
    return ""


def record_trace(run: WorklistRun, stage: str, **fields: Any) -> None:
    entry: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        **fields,
    }
    run.trace.append(entry)
    if len(run.trace) > 120:
        del run.trace[: len(run.trace) - 120]


def choose_plan_task_hint(goal: str) -> str:
    low = str(goal or "").lower()
    # Preserve file extensions (.py, .js, etc.) while ignoring directory names like D:\code\...
    # so repo paths never hijack non-coding tasks onto gguf-coder.
    exts = re.findall(r"\.(?:py|js|ts|ps1|rs|sql)\b", low)
    low_no_paths = re.sub(r"(?:[a-z]:[\\/]|/)[^\s\"',;:]+", " ", low)
    # Avoid routing app names / non-programming phrases ("visual studio code", "qr code", "zip code", "push code" in notes) to gguf-coder.
    coding_probe = re.sub(
        r"\b(?:visual\s+studio\s+code|vs\s+code|qr\s+code|zip\s+code|pin\s+code|postal\s+code|push\s+code)\b",
        "",
        low_no_paths,
    )
    if exts or any(
        k in coding_probe
        for k in (".py", ".js", ".ts", ".ps1", ".rs", ".sql", "python script", "write a script", "create a python", "debug", "refactor", "regex", "patch")
    ) or re.search(r"\bcode\b", coding_probe):
        return "coding"
    if len(low.split()) >= 28 or any(
        k in low
        for k in ("research", "collaborate", "team", "analyze", "compare", "forge", "upgrade", "multi-step", "workflow")
    ):
        # Prefer "research" (gguf-brain, kept hot at ttl=0) instead of "reasoning" (which evicts brain for gguf-thinker)
        return "research"
    return "tool_calling"


def shell_literal(value: str) -> str:
    """Quote a single PowerShell argument without interpreting its contents."""
    return "'" + str(value).replace("'", "''") + "'"


def ambiguous_cleanup_goal(goal: str) -> bool:
    """Recognize cleanup requests that name no concrete target."""
    text = " ".join(str(goal or "").strip().lower().split()).rstrip(".!?")
    return bool(re.fullmatch(
        r"(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?(?:just\s+)?"
        r"(?:clean|tidy|clear)(?:\s+(?:up|out))?"
        r"(?:\s+(?:it|this|that|them|these|those|everything|"
        r"all(?:\s+(?:of\s+it|files?|folders?))?|"
        r"(?:(?:the|my)\s+)?(?:files?|folders?|computer|pc|system|desktop|drive)))?"
        r"(?:\s+(?:up|out))?",
        text,
    ))


def step_signature(tool_name: str, args: Mapping[str, Any]) -> str:
    try:
        canon = json.dumps(dict(args or {}), sort_keys=True, default=str)
    except Exception:
        canon = str(args)
    return f"{tool_name}:{canon}"


def explicit_paths(goal: str) -> list[Path]:
    """Resolve absolute Windows or POSIX paths explicitly included in a request."""
    found: list[Path] = []
    text = goal or ""
    starts = list(
        re.finditer(
            r"(?<![\w])(?:[A-Za-z]:[\\/]|\\\\|/[^ \r\n\t\"'<>|?*]+)",
            text,
        )
    )
    for index, match in enumerate(starts):
        segment_end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        segment = re.split(r"[\r\n\t\"'<>|?*]", text[match.start():segment_end], maxsplit=1)[0]
        words = segment.strip().split()
        for end in range(len(words), 0, -1):
            candidate = " ".join(words[:end]).rstrip(".,;:!?)]}")
            if not candidate:
                continue
            try:
                path = Path(candidate)
                if path.exists():
                    resolved = path.resolve()
                elif (
                    path.suffix
                    and not any(char.isspace() for char in path.suffix)
                    and not any(ch in path.name for ch in ",;:")
                    and (path.parent.is_dir() or path.parent.parent.is_dir())
                ):
                    resolved = path
                else:
                    continue
                if all(str(resolved).casefold() != str(existing).casefold() for existing in found):
                    found.append(resolved)
                break
            except (OSError, RuntimeError, ValueError):
                continue
    return found


def inspection_only_close(run: WorklistRun) -> bool:
    """A window/process listing cannot prove that an application closed."""
    completed = [step.tool for step in run.steps if step.status == "done"]
    return bool(
        completed and set(completed) <= {"system.apps_running", "system.processes", "automation.list_windows"}
        and re.search(r"\b(?:close|terminate|kill|end\s+(?:the\s+)?task|stop)\b", run.goal, re.I)
    )


def pytest_step_passed(step: WorklistStep) -> bool:
    """Check the latest pytest tool result for a successful, non-empty pass summary."""
    if step.status != "done" or step.error or not isinstance(step.result, Mapping):
        return False
    result = step.result
    if result.get("ok") is not True:
        return False
    output = "\n".join(
        str(result.get(key) or "") for key in ("stdout", "stderr")
    )
    if re.search(
        r"\b[1-9]\d*\s+(?:failed|errors?)\b"
        r"|\bFAILED(?:\s|:|$)|\bERROR(?:\s|:|$)|\bno tests ran\b",
        output,
        re.I,
    ):
        return False
    return bool(re.search(r"\b\d+\s+passed\b", output, re.I))


def requested_tests_incomplete(run: WorklistRun) -> bool:
    """Require a passing test-run summary when the goal explicitly asks to run tests."""
    requested = re.sub(r"https?://\S+", "", run.goal)
    if not re.search(
        r"\b(?:run|re-?run|execute)\s+(?:the\s+)?"
        r"(?:(?:unit|integration|smoke)\s+)?(?:tests?|pytest|checks?)\b",
        requested,
        re.I,
    ):
        return False

    test_steps = []
    for step in run.steps:
        args = step.arguments or {}
        if not isinstance(args, Mapping):
            continue
        invocation = " ".join(
            str(value or "")
            for value in (
                step.title,
                args.get("command"),
                args.get("code"),
                args.get("script"),
            )
        )
        if step.tool in {"exec_python", "system.shell"} and re.search(
            r"\bpytest\b", invocation, re.I
        ):
            test_steps.append(step)
    if not test_steps:
        return True
    return not pytest_step_passed(test_steps[-1])


def needs_observation(run: WorklistRun) -> bool:
    """A launch receipt cannot answer a request about the launched content."""
    if not run.steps or not all(
        step.tool == "system.open" for step in run.steps if step.status == "done"
    ) or not any(step.status == "done" for step in run.steps):
        goal = re.sub(r"https?://\S+", "", run.goal)
        if re.search(
            r"\b(?:run|re-?run|execute)\s+(?:the\s+)?"
            r"(?:(?:unit|integration|smoke)\s+)?(?:tests?|pytest|checks?)\b",
            goal,
            re.I,
        ):
            return requested_tests_incomplete(run)
        return False

    goal = re.sub(r"https?://\S+", "", run.goal)
    requests_analysis = re.search(
        r"(?:^|(?:and|then|to|please)\s+)"
        r"(?:measure|verify|summari[sz]e|extract|read|compare|test|inspect|report)\s",
        goal,
        re.I,
    )
    requests_test_execution = re.search(
        r"\b(?:run|re-?run|execute)\s+(?:the\s+)?"
        r"(?:(?:unit|integration|smoke)\s+)?(?:tests?|pytest|checks?)\b",
        goal,
        re.I,
    )
    return bool(
        requests_analysis
        or (
            requests_test_execution
            and requested_tests_incomplete(run)
        )
    )


def requested_output_files(goal: str) -> list[str]:
    """Find named file deliverables following the last explicit output action."""
    actions = list(re.finditer(
        r"\b(?:write|save|create|generate|produce|export|render|deliver|prepare|make|build|draft|compile|compose)\b",
        goal,
        re.I,
    ))
    if not actions:
        return []
    output_text = goal[actions[-1].end():]
    paths = re.findall(
        r"(?<![\w])(?:[A-Za-z]:[\\/])?(?:[\w.-]+[\\/])*[\w.-]+\.[A-Za-z0-9]{1,10}(?![\w])",
        output_text,
    )
    # Real file extensions only (ignore dotted Python symbols like http.server, urllib.parse, server.shutdown, 127.0.0.1)
    _DELIVERABLE_EXTS = {
        ".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".yaml", ".yml", ".csv",
        ".txt", ".md", ".html", ".xml", ".sql", ".sqlite", ".sqlite3", ".db",
        ".zip", ".png", ".jpg", ".jpeg", ".pdf", ".log", ".exe", ".bat", ".ps1",
        ".sh", ".toml", ".ini", ".cfg", ".env",
    }
    return [
        p for p in dict.fromkeys(paths)
        if Path(p).suffix.lower() in _DELIVERABLE_EXTS
    ]


def format_fast_answer(run: WorklistRun) -> Optional[str]:
    """0 ms exact, zero-hallucination formatter for clean deterministic OS/system results."""
    if (
        len(run.steps) == 2
        and run.steps[0].tool == "system.info"
        and run.steps[1].tool == "system.processes"
        and all(s.status == "done" and isinstance(s.result, Mapping) for s in run.steps)
    ):
        info = run.steps[0].result
        procs = (run.steps[1].result.get("processes") or [])
        cpu_pct = (
            info.get("cpu_percent")
            if info.get("cpu_percent") is not None
            else ((info.get("cpu") or {}).get("percent") if isinstance(info.get("cpu"), Mapping) else None)
        )
        mem = info.get("memory") or {}
        ram_pct = mem.get("percent")
        used_gb = f"{float(mem['used']) / (1024 ** 3):.2f} GB" if mem.get("used") is not None else "?"
        tot_gb = f"{float(mem['total']) / (1024 ** 3):.2f} GB" if mem.get("total") is not None else "?"
        lines = [f"CPU: {cpu_pct}% | RAM: {ram_pct}% ({used_gb} / {tot_gb}).", "Top processes:"]
        for p in procs[:10]:
            name = p.get("name") or "?"
            pid = p.get("pid") or "?"
            mp = p.get("memory_percent")
            cp = p.get("cpu_percent")
            rss_mb = p.get("memory_mb") or (round(float(p["rss"]) / (1024 ** 2), 1) if p.get("rss") is not None else None)
            mem_txt = f"{rss_mb} MB" if rss_mb is not None else (f"{float(mp):.1f}%" if mp is not None else "?")
            lines.append(f"- {name} (PID {pid}): RAM {mem_txt}, CPU {cp}%")
        return "\n".join(lines)
    if (
        len(run.steps) == 2
        and run.steps[0].tool == "exec_python"
        and run.steps[0].title.startswith("Download ")
        and run.steps[1].tool == "system.shell"
        and all(s.status == "done" and isinstance(s.result, Mapping) for s in run.steps)
    ):
        dl_out = str(run.steps[0].result.get("stdout") or "").strip()
        ver_out = str(run.steps[1].result.get("stdout") or run.steps[1].result.get("stderr") or "").strip()
        return f"{dl_out}\nVerified version: {ver_out}" if ver_out else dl_out
    if (
        len(run.steps) == 2
        and run.steps[0].tool == "system.file_write"
        and run.steps[1].tool == "system.shell"
        and run.steps[1].title.startswith("Run ")
        and all(s.status == "done" and isinstance(s.result, Mapping) for s in run.steps)
    ):
        p_out = str((run.steps[0].arguments or {}).get("path") or run.steps[0].title)
        stdout = str(run.steps[1].result.get("stdout") or "").strip()
        stderr = str(run.steps[1].result.get("stderr") or "").strip()
        body = stdout or stderr or "(no output)"
        return f"Wrote `{p_out}` and ran it:\n{body[:1200]}"
    if len(run.steps) != 1:
        return None
    step = run.steps[0]
    if step.tool == "research.deep_run":
        if step.status == "done" and isinstance(step.result, Mapping) and step.result.get("available") is not False:
            report = str(step.result.get("report") or "").strip()
            if report:
                sources = step.result.get("sources") or []
                missing_urls = [
                    str(s.get("url") or "").strip()
                    for s in sources
                    if isinstance(s, Mapping)
                    and str(s.get("url") or "").strip()
                    and str(s.get("url") or "").strip() not in report
                ]
                if missing_urls:
                    report = report + "\n\nSources:\n" + "\n".join(f"- {u}" for u in dict.fromkeys(missing_urls))
                return report
        err_detail = step.error or (
            str(step.result.get("error") or step.result.get("reason") or "research failed")
            if isinstance(step.result, Mapping)
            else "research failed"
        )
        return f"research.deep_run reported an error: {err_detail}."
    if step.tool == "exec_python" and step.title.startswith("Aggregate "):
        if step.status == "done" and isinstance(step.result, Mapping) and step.result.get("ok") is not False:
            stdout = str(step.result.get("stdout") or "").strip()
            if stdout:
                return f"Completed Python aggregation:\n{stdout[:1200]}"
            return f"Completed {step.title}."
        err_detail = step.error or (
            str(step.result.get("stderr") or step.result.get("error") or "execution error")
            if isinstance(step.result, Mapping)
            else "execution error"
        )
        return f"Python aggregation failed: {err_detail[:600]}"
    if step.tool == "system.file_write":
        target_p = str((step.arguments or {}).get("path") or "").strip()
        if step.status == "done" and isinstance(step.result, Mapping) and step.result.get("ok") is not False:
            written = step.result.get("bytes") or step.result.get("written") or len(str((step.arguments or {}).get("content") or ""))
            return f"Wrote {written} bytes to `{target_p}`."
        return f"Failed to write `{target_p}`: {step.error or (step.result.get('error') if isinstance(step.result, Mapping) else 'unknown error')}."
    if step.tool == "system.launch":
        if step.status == "done" and isinstance(step.result, Mapping) and step.result.get("ok") is not False and step.result.get("available") is not False:
            pid = step.result.get("pid")
            argv = step.result.get("argv") or (step.arguments or {}).get("argv") or []
            cmd_str = " ".join(str(a) for a in argv) if isinstance(argv, list) else str(argv)
            return f"Launched `{cmd_str or 'app'}`" + (f" (PID {pid})." if pid else ".")
        if step.status == "failed":
            return f"Failed to launch app: {step.error or 'unknown error.'}"
    if step.tool == "system.open":
        if step.status == "done" and isinstance(step.result, Mapping) and step.result.get("ok") is not False and step.result.get("available") is not False:
            opened_target = str(step.result.get("target") or (step.arguments or {}).get("target") or "").strip()
            app_name = str(step.result.get("name") or "").strip()
            if app_name and opened_target:
                return f"Opened {app_name} (`{opened_target}`)."
            if opened_target:
                return f"Opened `{opened_target}`."
            return "Opened requested target."
        if step.status == "failed":
            req_target = str((step.arguments or {}).get("target") or "").strip()
            return f"Failed to open `{req_target or 'target'}`: {step.error or 'not found.'}"
    if step.tool == "system.close_app":
        if step.status == "done" and isinstance(step.result, Mapping) and step.result.get("closed") is True:
            return f"Closed the {step.result['app']} window."
        return f"Window closure unverified. {step.error or 'No confirmation from Windows.'}"
    if step.tool == "system.download_speed":
        if step.status != "done":
            return f"No download speed verified. {step.error or 'Test incomplete.'}"
        res = step.result
        method = " via PowerShell" if res["method"] == "powershell" else ""
        return (f"Download: {res['download_mbps']:.2f} Mbps "
                f"({res['source']}{method}, {res['measured_at'][:19]} UTC).")
    if step.status != "done" or not isinstance(step.result, Mapping):
        if step.status == "failed":
            return f"{step.tool} reported an error: {step.error or 'unknown error'}."
        return None
    res = step.result
    if res.get("available") is False or res.get("ok") is False:
        err_detail = step.error or str(res.get("error") or res.get("reason") or "command returned error")
        return f"{step.tool} reported an error: {err_detail}."

    def _gb(val: Any) -> str:
        try:
            return f"{float(val) / (1024 ** 3):.2f} GB"
        except (TypeError, ValueError):
            return str(val)

    tool = step.tool
    if tool == "system.time":
        iso = res.get("local_time") or res.get("local") or res.get("iso") or res.get("time") or res.get("utc") or ""
        tz = res.get("timezone") or res.get("tz") or ""
        if iso:
            date_long = str(res.get("date_long") or "").strip()
            if not date_long:
                try:
                    parsed = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
                    date_long = parsed.strftime("%A, %B %d, %Y")
                except (TypeError, ValueError):
                    date_long = ""
            time_text = f"Current local time: {iso}" + (f" ({tz})" if tz else "")
            if date_long:
                time_text += f"\nToday's exact date: {date_long}"
            return time_text
        return None
    if tool == "system.disks":
        disks = res.get("disks") or []
        if not disks:
            return "No disk partitions reported."
        lines = ["Disk usage:"]
        for d in disks:
            mp = d.get("mountpoint") or d.get("device") or "?"
            lines.append(
                f"- {mp} {_gb(d.get('free'))} free / {_gb(d.get('total'))} total ({d.get('percent', '?')}% used)"
            )
        return "\n".join(lines)
    if tool == "system.info":
        cpu = res.get("cpu") or {}
        mem = res.get("memory") or {}
        os_str = f"{res.get('os', '')} {res.get('os_release', '')}".strip()
        lines = [f"System: {os_str or 'unknown'}"]
        if cpu:
            lines.append(f"- CPU: {cpu.get('percent', '?')}% ({cpu.get('logical', '?')} threads)")
        if mem:
            lines.append(
                f"- RAM: {_gb(mem.get('used'))} used / {_gb(mem.get('total'))} total ({mem.get('percent', '?')}% used, {_gb(mem.get('available'))} free)"
            )
        all_disks = res.get("disks") or []
        if all_disks:
            for d in all_disks:
                mp = d.get("mountpoint") or d.get("device") or "?"
                lines.append(
                    f"- Disk ({mp}): {_gb(d.get('free'))} free / {_gb(d.get('total'))} total ({d.get('percent', '?')}% used)"
                )
        else:
            disk = res.get("disk") or {}
            if disk.get("total"):
                lines.append(
                    f"- Disk ({disk.get('path', '')}): {_gb(disk.get('free'))} free / {_gb(disk.get('total'))} total ({disk.get('percent', '?')}% used)"
                )
        return "\n".join(lines)
    if tool == "system.files":
        files = res.get("files") or []
        target = res.get("path") or res.get("folder") or ""
        if not files:
            return f"No matching files found in {target}."
        lines = [f"Files in {target} ({len(files)} shown):"]
        for f in files[:25]:
            kind = "dir" if f.get("is_dir") else "file"
            lines.append(f"- {f.get('name')} ({kind})")
        if len(files) > 25:
            lines.append(f"- …and {len(files) - 25} more")
        return "\n".join(lines)
    if tool == "system.mkdir":
        dinfo = res.get("directory") or {}
        dpath = dinfo.get("path") or (step.arguments or {}).get("path") or ""
        return f"Folder created at `{dpath}`."
    if tool == "system.power":
        act = res.get("action") or (step.arguments or {}).get("action") or "power"
        if res.get("decision") == "dry_run":
            return f"Power action `{act}` planned (dry-run only)."
        return f"Executed power action `{act}` (OS exit code {res.get('returncode', 0)})."
    if tool == "system.volume_set":
        act = (step.arguments or {}).get("action") or res.get("action") or "updated"
        lvl = (step.arguments or {}).get("level")
        return f"Volume {act}" + (f" ({lvl}%)" if lvl is not None else "") + "."
    if tool == "system.processes":
        procs = res.get("processes") or []
        if not procs:
            return "No running processes reported."
        lines = [f"Top processes ({len(procs)} shown):"]
        for p in procs[:15]:
            lines.append(f"- {p.get('name')} (PID {p.get('pid')}): CPU {p.get('cpu_percent', 0)}%")
        return "\n".join(lines)
    if tool == "automation.screenshot":
        spath = res.get("path") or res.get("file") or ""
        dims = f"{res.get('width')}x{res.get('height')}" if res.get("width") and res.get("height") else ""
        if spath:
            return f"Screenshot captured{f' ({dims})' if dims else ''} and saved to `{spath}`."
        return f"Screenshot captured{f' ({dims})' if dims else ''}."
    if tool == "automation.ui_tree":
        win_title = str(res.get("window_title") or "active window")
        nodes = res.get("nodes") or []
        count = int(res.get("count") or len(nodes))
        lines = [f'Active window: "{win_title}" ({count} UIA controls' + (", truncated" if res.get("truncated") else "") + "):"]
        for n in nodes[:12]:
            if isinstance(n, Mapping):
                label = str(n.get("name") or n.get("id") or n.get("type") or "control")
                ctype = str(n.get("type") or "")
                cid = str(n.get("id") or "")
                suffix = f" ({ctype}" + (f", id={cid}" if cid else "") + ")" if ctype or cid else ""
                lines.append(f"- {label}{suffix}")
        return "\n".join(lines)
    if tool in {"system.shell", "exec_python"} and int(res.get("returncode", 0) or 0) == 0:
        stdout = str(res.get("stdout") or "").strip()
        if stdout and not res.get("stderr"):
            return stdout[:1800]
        if not stdout and not res.get("stderr") and tool == "system.shell" and step.title.startswith("Delete "):
            return f"Completed: {step.title}."
    return None
