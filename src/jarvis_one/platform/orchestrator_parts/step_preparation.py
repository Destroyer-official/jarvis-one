"""Step argument resolution, execution window compaction, and coding/output verification checks."""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from .goal_classifiers import _is_valid_image_b64, _truncate_json
from .models import WorklistRun, WorklistStep
from .prompts_and_schemas import _IMAGE_TOOL_NAMES


def prepare_step_args(self, run: WorklistRun, step: WorklistStep) -> None:
    """Normalize schema-mangled arg keys and auto-wire images or discovered file paths."""
    raw_args = dict(step.arguments or {})
    cleaned_args: dict[str, Any] = {}
    for k, v in raw_args.items():
        clean_k = str(k).strip().rstrip(",")
        if ":" in clean_k:
            clean_k = clean_k.split(":", 1)[0].strip()
        clean_k = clean_k.removesuffix("[required]").strip().rstrip("*").strip()
        if clean_k and clean_k not in cleaned_args:
            cleaned_args[clean_k] = v
    if cleaned_args != raw_args:
        step.arguments = cleaned_args

    if step.tool == "exec_python":
        args = dict(step.arguments or {})
        code = str(args.get("code") or args.get("script") or "").strip()
        pytest_command = None
        if re.match(r"(?i)^(?:python(?:\.exe)?|py(?:\.exe)?)\s+-m\s+pytest\b", code):
            pytest_command = code
        else:
            pytest_command = self._pytest_command_from_python(code)
        shell_meta = next(
            (item for item in self.catalog() if item["name"] == "system.shell"),
            None,
        ) if pytest_command else None
        if pytest_command and shell_meta is not None:
            shell_args: dict[str, Any] = {"command": pytest_command}
            if args.get("cwd"):
                shell_args["cwd"] = args["cwd"]
            step.tool = "system.shell"
            step.arguments = shell_args
            step.safety = str(shell_meta.get("safety") or "dangerous")

    explicit_paths = self._explicit_paths(run.goal)
    if step.tool in {"system.files", "system.files_search"}:
        requested_directories = {
            path if path.is_dir() else path.parent
            for path in explicit_paths
            if path.is_dir() or path.parent.is_dir()
        }
        if len(requested_directories) == 1:
            args = dict(step.arguments or {})
            target_directory = str(next(iter(requested_directories)))
            args["folder"] = target_directory
            if "path" in args:
                args["path"] = target_directory
            step.arguments = args

    if step.tool in {"system.file_read", "system.file_write", "system.file_patch"}:
        args = dict(step.arguments or {})
        raw_path = str(args.get("path") or "").strip()
        current_name = Path(raw_path).name.casefold() if raw_path else ""
        matching_files = [
            path
            for path in explicit_paths
            if path.suffix
            and (not current_name or path.name.casefold() == current_name)
        ]
        if len(matching_files) == 1:
            args["path"] = str(matching_files[0])
            step.arguments = args

    if step.tool == "system.open":
        args_d = dict(step.arguments or {})
        if not str(args_d.get("target") or "").strip():
            for alias in ("url", "app", "path", "executable", "name", "file"):
                val = str(args_d.get(alias) or "").strip()
                if val:
                    args_d["target"] = val
                    step.arguments = args_d
                    break

    # Guard: if a small LLM emits system.mkdir on a file path also targeted by system.file_write, mkdir its parent dir instead.
    if step.tool == "system.mkdir":
        import os as _os

        raw_dir = str((step.arguments or {}).get("path") or "").strip()
        if raw_dir:
            norm_dir = _os.path.normcase(_os.path.normpath(raw_dir))
            for later in run.steps:
                if later.id <= step.id or later.tool != "system.file_write":
                    continue
                fw_path = str((later.arguments or {}).get("path") or "").strip()
                if fw_path and _os.path.normcase(_os.path.normpath(fw_path)) == norm_dir:
                    parent_dir = str(Path(raw_dir).parent)
                    if parent_dir and parent_dir != raw_dir:
                        args = dict(step.arguments or {})
                        args["path"] = parent_dir
                        step.arguments = args
                    break

    if step.tool in _IMAGE_TOOL_NAMES:
        args = dict(step.arguments or {})
        raw_b64 = args.get("image_b64")
        if _is_valid_image_b64(raw_b64):
            return
        if "image_b64" in args:
            args.pop("image_b64", None)
            step.arguments = args
        for prev in reversed(run.steps):
            if prev.id >= step.id or prev.status != "done" or not isinstance(prev.result, Mapping):
                continue
            prev_b64 = prev.result.get("image_b64")
            if _is_valid_image_b64(prev_b64):
                args["image_b64"] = prev_b64
                step.arguments = args
                return
            prev_path = prev.result.get("path")
            if isinstance(prev_path, str) and prev_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                p = Path(prev_path)
                if p.is_file():
                    try:
                        args["image_b64"] = base64.b64encode(p.read_bytes()).decode("ascii")
                        step.arguments = args
                        return
                    except OSError:
                        pass
        return

    if step.tool in {"system.file_read", "whatsapp.send"}:
        args = dict(step.arguments or {})
        raw_path = args.get("path")
        if isinstance(raw_path, list):
            raw_path = next((str(x).strip() for x in raw_path if isinstance(x, str) and x.strip()), "")
            if raw_path:
                args["path"] = raw_path
                step.arguments = args
        found_files = list(run.blackboard.get("found_files") or [])
        if not found_files:
            return
        cur_path = str(args.get("path") or "").strip()
        if step.tool == "system.file_read":
            if not cur_path or (not Path(cur_path).exists() and found_files):
                cur_name = Path(cur_path).name.lower() if cur_path else ""
                for candidate in reversed(found_files):
                    cand_name = Path(candidate).name.lower()
                    if (
                        not cur_path
                        or cand_name == cur_name
                        or (("*" in cur_name or "?" in cur_name) and fnmatch.fnmatch(cand_name, cur_name))
                    ):
                        args["path"] = candidate
                        step.arguments = args
                        return
                if "*" in cur_path or "?" in cur_path or len(found_files) == 1:
                    args["path"] = found_files[-1]
                    step.arguments = args
                    return
        elif step.tool == "whatsapp.send" and cur_path and not Path(cur_path).is_file():
            for candidate in reversed(found_files):
                if Path(cur_path).name.lower() == Path(candidate).name.lower():
                    args["path"] = candidate
                    step.arguments = args
                    return

def compact_execution_window(self, run: WorklistRun) -> str:
    """Keep long 50..250 step runs within small-LLM context using milestone compaction."""
    steps = run.steps
    window = 8
    lines: list[str] = []
    if len(steps) > window:
        older = steps[:-window]
        digest_items = [
            f"#{s.id} {s.tool}({'ok' if s.status == 'done' else s.status})"
            for s in older[-24:]
        ]
        digest_str = "; ".join(digest_items)
        if len(older) > 24:
            digest_str = f"[{len(older) - 24} earlier steps] " + digest_str
        lines.append(f"Compact History (steps 1..{len(steps) - window}): {digest_str}")
    for s in steps[-window:]:
        lines.append(
            f"{s.id}. {s.tool} [{s.status}]: "
            f"{_truncate_json(s.result if s.error is None else {'error': s.error}, 360)}"
        )
    return "\n".join(lines)

def unverified_action_only_observation(self, run: WorklistRun) -> bool:
    """Do not complete an action plan when its only successful steps inspect files."""
    if run.intent != "action":
        return False
    extraction = run.intent_shadow.get("extraction")
    goals = extraction.get("goals") if isinstance(extraction, Mapping) else None
    modes = {
        str(goal.get("mode") or "")
        for goal in (goals or [])
        if isinstance(goal, Mapping)
    }
    if not modes or modes <= {"observe", "explain"}:
        return False

    completed = [step for step in run.steps if step.status == "done"]
    if not completed:
        return False
    context_tools = {"system.files", "system.files_search", "system.file_read"}
    if any(step.tool not in context_tools for step in completed):
        return False
    dynamic = getattr(self, "dynamic", None)
    for step in completed:
        capability = dynamic.registry.get(step.tool) if dynamic is not None else None
        effect = getattr(getattr(capability, "spec", None), "effect_class", None)
        if capability is not None and getattr(effect, "value", effect) != "observe":
            return False
    return True

def missing_coding_verification(self, run: WorklistRun) -> bool:
    """Require a source edit and a passing test rerun for coding repair/pytest requests."""
    if run.intent != "action" or self._choose_plan_task_hint(run.goal) != "coding":
        return False
    goal_no_paths = re.sub(r"(?:[A-Za-z]:[\\/]|/)[^\s\"',;:]+", " ", run.goal or "")
    if not re.search(
        r"\b(?:pytest|repair|fix\s+(?:the\s+|all\s+)?(?:bug|error|fail\w*|test\w*)|failing\s+test\w*|unit\s+test\w*)\b",
        goal_no_paths,
        re.I,
    ):
        return False
    source_paths = [
        path.resolve()
        for path in self._explicit_paths(run.goal)
        if path.suffix.lower() in {".py", ".js", ".ts", ".rs", ".ps1", ".sql"}
    ]
    if not source_paths:
        return False

    edit_done = any(
        step.status == "done"
        and step.tool in {"system.file_write", "system.file_patch"}
        and isinstance(step.result, Mapping)
        and step.result.get("ok") is True
        for step in run.steps
    ) or (int(run.blackboard.get("coder_pytest_repairs") or 0) > 0)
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
        if step.tool in {"system.shell", "exec_python"} and re.search(
            r"\bpytest\b", invocation, re.I
        ):
            test_steps.append(step)
    rerun_passed = bool(
        test_steps and self._pytest_step_passed(test_steps[-1])
    )
    return not edit_done or not rerun_passed

def verified_coding_answer(self, run: WorklistRun) -> str:
    """Summarize only the source edit and passing-test evidence present in the run."""
    if run.intent != "action" or self._choose_plan_task_hint(run.goal) != "coding":
        return ""
    edit = next(
        (
            step for step in run.steps
            if step.status == "done"
            and step.tool in {"system.file_write", "system.file_patch"}
            and isinstance(step.result, Mapping)
            and step.result.get("ok") is True
        ),
        None,
    )
    if edit is None:
        return ""
    test = next(
        (
            step for step in reversed(run.steps)
            if step.tool in {"system.shell", "exec_python"}
            and self._pytest_step_passed(step)
        ),
        None,
    )
    if test is None:
        return ""
    result = test.result if isinstance(test.result, Mapping) else {}
    output = "\n".join(
        str(result.get(key) or "")
        for key in ("stdout", "stderr", "output")
    )
    passed = re.search(r"\b([1-9][0-9]*)\s+passed\b", output, re.I)
    path = str(edit.result.get("path") or (edit.arguments or {}).get("path") or "").strip()
    if not passed or not path:
        return ""
    return f"Updated `{Path(path).name}` and verified the test run: {passed.group(1)} passed."

def missing_requested_output_files(cls, run: WorklistRun) -> list[str]:
    """Require observable, non-empty file-operation evidence for named deliverables."""
    requested = cls._requested_output_files(run.goal)
    if not requested:
        return []

    missing: list[str] = []
    for expected in requested:
        expected_norm = expected.replace("\\", "/").casefold().rstrip("/")
        expected_name = expected_norm.rsplit("/", 1)[-1]
        verified = False
        for step in run.steps:
            if step.status != "done" or step.error:
                continue
            args = step.arguments or {}
            if not isinstance(step.result, Mapping) or step.result.get("ok") is not True:
                continue
            result = step.result
            if step.tool in {"system.file_write", "system.file_patch"}:
                path_keys = ("path",)
            elif step.tool in {"system.file_copy", "system.file_move"}:
                path_keys = ("dst",)
            elif step.tool == "exec_python":
                code_txt = str(args.get("code") or "")
                code_low = code_txt.replace("\\\\", "/").replace("\\", "/").casefold()
                if expected_name not in code_low:
                    continue
                candidates = [Path(expected)]
                if not Path(expected).is_absolute() and os.name != "nt":
                    candidates.append(Path("/" + expected.lstrip("/")))
                for exp_p in cls._explicit_paths(run.goal):
                    cleaned_p = Path(str(exp_p).rstrip(",.;:)'\""))
                    if cleaned_p.is_dir():
                        candidates.append(cleaned_p / expected_name)
                    if str(cleaned_p).replace("\\", "/").casefold().rstrip("/") in {
                        expected_norm,
                        "/" + expected_norm.lstrip("/"),
                    }:
                        candidates.append(cleaned_p)
                for cand_path in candidates:
                    try:
                        if cand_path.is_file() and cand_path.stat().st_size > 0:
                            if cand_path.suffix.lower() == ".json":
                                json.loads(cand_path.read_text(encoding="utf-8"))
                            verified = True
                            break
                    except (OSError, UnicodeError, ValueError):
                        pass
                if verified:
                    break
                continue
            else:
                continue

            actual = str(result.get("path") or next(
                (args.get(key) for key in path_keys if args.get(key)), ""
            )).strip()
            if not actual:
                continue
            actual_norm = actual.replace("\\", "/").casefold().rstrip("/")
            if actual_norm.rsplit("/", 1)[-1] != expected_name:
                continue
            if ("/" in expected_norm or ":" in expected_norm) and actual_norm != expected_norm:
                continue
            try:
                path = Path(actual)
                if path.is_file() and path.stat().st_size > 0:
                    if step.tool == "system.file_write":
                        content = args.get("content")
                        if not isinstance(content, str) or not content.strip():
                            continue
                        written = path.read_text(
                            encoding=str(args.get("encoding") or "utf-8"),
                        )
                        if args.get("append"):
                            if not written.endswith(content):
                                continue
                        elif written != content:
                            continue
                    verified = True
                    break
            except (OSError, UnicodeError, LookupError):
                continue
        if not verified:
            missing.append(expected)
    return missing
