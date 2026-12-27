"""Rolling adaptive follow-up planning after step execution and verification gaps."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Mapping, Optional

from .goal_classifiers import _compact_schema, _software_request
from .models import WorklistRun, WorklistStep
from .prompts_and_schemas import (
    CODE_REPAIR_SCHEMA,
    FOLLOWUP_SCHEMA,
    _ADAPTIVE_GOAL_RE,
    _FOLLOWUP_ACTION_RE,
    _READONLY_INSPECT_TOOLS,
)

logger = logging.getLogger("jarvis_one.platform.orchestrator")


async def maybe_plan_followup(
    self,
    run: WorklistRun,
    *,
    backend: Optional[str],
) -> list[WorklistStep]:
    """Adaptive ReAct + Strategy-Pivot follow-up step: continues rolling batches until done."""
    if _software_request(run.goal):
        return []
    if (
        len(run.steps) == 1
        and run.steps[0].status == "done"
        and isinstance(run.steps[0].result, Mapping)
        and run.steps[0].result.get("ok") is not False
        and run.steps[0].result.get("available") is not False
        and not self._missing_requested_output_files(run)
        and not re.search(
            r"\b(?:and\s+then|then\s+|after\s+that|followed\s+by|"
            r"and\s+(?:describe|explain|read|ocr|analyze|summarize|click|type|send|save|copy|move|run|verify))\b",
            run.goal,
            re.I,
        )
    ):
        s0 = run.steps[0]
        if s0.tool in {
            "system.info",
            "system.disks",
            "system.time",
            "system.processes",
            "system.files",
            "system.open",
            "system.launch",
            "system.file_write",
            "system.mkdir",
            "system.power",
            "system.volume_set",
            "automation.screenshot",
            "automation.ui_tree",
        }:
            return []
        if (
            s0.tool in {"system.shell", "exec_python"}
            and int(s0.result.get("returncode", 0) or 0) == 0
            and (str(s0.result.get("stdout") or "").strip() or s0.title.startswith("Delete "))
            and not re.search(r"\bpytest\b", run.goal, re.I)
        ):
            return []
    if run.backend_used == "deterministic" and (
        (len(run.steps) == 1 and run.steps[0].tool in {"system.download_speed", "system.close_app", "system.defender_status", "research.deep_run"})
        or (run.model_used in {"browser-fast-path", "research-fast-path"} and all(s.status == "done" for s in run.steps))
    ):
        return []
    if (
        len(run.steps) == 1
        and run.steps[0].tool == "exec_python"
        and run.steps[0].title.startswith("Aggregate ")
        and run.steps[0].status == "done"
        and isinstance(run.steps[0].result, Mapping)
        and run.steps[0].result.get("ok") is not False
        and all(
            p.is_file() and p.stat().st_size > 0
            for p in self._explicit_paths(run.goal)
            if p.suffix.lower() == ".json"
        )
    ):
        return []
    if self.models is None or (
        run.intent != "action" and not self._requested_output_files(run.goal)
    ):
        return []
    if run._replans_used >= run.max_replans or len(run.steps) >= run.max_steps_limit:
        return []
    if self._choose_plan_task_hint(run.goal) == "coding":
        explicit_paths = self._explicit_paths(run.goal)
        source_candidates = [
            path for path in explicit_paths
            if path.suffix.lower() == ".py"
            and not path.name.lower().startswith("test")
        ]
        test_candidates = [
            path for path in explicit_paths
            if path.suffix.lower() == ".py"
            and path.name.lower().startswith("test")
        ]
        pytest_steps = [
            step for step in run.steps
            if step.status in {"done", "failed"}
            and step.tool in {"exec_python", "system.shell"}
        ]
        pytest_output = ""
        latest_test_output = ""
        if pytest_steps:
            step = pytest_steps[-1]
            result = step.result if isinstance(step.result, Mapping) else {}
            latest_test_output = "\n".join(
                str(result.get(key) or "")
                for key in ("stdout", "stderr", "output")
            )
        if latest_test_output and re.search(
            r"\b(?:[1-9][0-9]*\s+passed)\b", latest_test_output, re.I
        ) and not re.search(r"\bfailed\b|\bFAILURES?\b", latest_test_output, re.I):
            return []
        if re.search(r"\bfailed\b|\bFAILURES?\b", latest_test_output, re.I):
            pytest_output = latest_test_output[-12000:]
        if len(source_candidates) == 1 and pytest_output:
            source_path = source_candidates[0]
            test_path = test_candidates[0] if len(test_candidates) == 1 else source_path.with_name(
                "test_" + source_path.name
            )
            try:
                source_text = source_path.read_text(encoding="utf-8")
                test_text = test_path.read_text(encoding="utf-8") if test_path.is_file() else ""
            except (OSError, UnicodeDecodeError):
                source_text = ""
                test_text = ""
            if source_text:
                repair_prompt = (
                    "Repair all observed failing tests in this Python source file. "
                    "Preserve behavior outside the failing cases and do not hardcode test inputs or expected outputs.\n"
                    f"Source path: {source_path}\n"
                    "Source:\n```python\n" + source_text[-24000:] + "\n```\n"
                    + (("Tests:\n```python\n" + test_text[-12000:] + "\n```\n") if test_text else "")
                    + "pytest output:\n" + pytest_output
                    + "\nReturn the complete corrected file as JSON with keys path and content. "
                    "The content must be valid source code without an explanation or markdown fences."
                )
                try:
                    res = await asyncio.wait_for(
                        self.models.generate(
                            repair_prompt,
                            system=(
                                "You are JARVIS ONE's coding repair specialist. Correct every failure supported "
                                "by the tests and captured output. Do not remove tests, change assertions, or "
                                "fabricate a passing result."
                            ),
                            temperature=0.0,
                            max_tokens=6144,
                            backend=backend or "gguf-coder",
                            json_schema=CODE_REPAIR_SCHEMA,
                            smart=True if backend is None else None,
                            task_hint="coding",
                        ),
                        timeout=180.0,
                    )
                    parsed = res.get("parsed")
                    if parsed is None:
                        parsed = json.loads(str(res.get("content") or "{}"))
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "Coding repair generation failed for run %s",
                        run.run_id,
                        exc_info=True,
                    )
                    parsed = None
                if isinstance(parsed, Mapping):
                    repaired_path = str(parsed.get("path") or "").strip()
                    repaired_content = parsed.get("content")
                    if repaired_content is not None:
                        try:
                            if Path(repaired_path).resolve() != source_path.resolve():
                                repaired_path = str(source_path)
                        except (OSError, RuntimeError, ValueError):
                            repaired_path = str(source_path)
                        if isinstance(repaired_content, str) and repaired_content.strip():
                            duplicate_repair = any(
                                step.tool == "system.file_write"
                                and str((step.arguments or {}).get("path") or "").strip()
                                == repaired_path
                                and str((step.arguments or {}).get("content") or "")
                                == repaired_content
                                for step in run.steps
                            )
                            if duplicate_repair:
                                return []
                            shell_meta = next(
                                (
                                    item
                                    for item in self.catalog()
                                    if item["name"] == "system.shell"
                                ),
                                None,
                            )
                            if shell_meta is None:
                                return []
                            rerun_command = self._pytest_command(str(test_path.resolve()), str(test_path.parent))
                            run._replans_used += 1
                            return [
                                WorklistStep(
                                    id=max((step.id for step in run.steps), default=0) + 1,
                                    title=f"Write the corrected {source_path.name}",
                                    tool="system.file_write",
                                    arguments={
                                        "path": repaired_path,
                                        "content": repaired_content,
                                        "overwrite": True,
                                    },
                                    safety="caution",
                                ),
                                WorklistStep(
                                    id=max((step.id for step in run.steps), default=0) + 2,
                                    title="Rerun the pytest suite",
                                    tool="system.shell",
                                    arguments={"command": rerun_command, "cwd": str(test_path.parent)},
                                    safety=str(shell_meta.get("safety") or "dangerous"),
                                ),
                            ]
    has_failure = any(s.status == "failed" for s in run.steps)
    last_failed = bool(run.steps and run.steps[-1].status == "failed")
    if (
        not has_failure
        and run.steps
        and all(s.status == "done" and s.tool in _READONLY_INSPECT_TOOLS for s in run.steps)
        and not _FOLLOWUP_ACTION_RE.search(run.goal)
    ):
        return []
    needs_observation = self._needs_observation(run)
    missing_outputs = self._missing_requested_output_files(run)
    if (
        not has_failure
        and not needs_observation
        and not missing_outputs
        and not _ADAPTIVE_GOAL_RE.search(run.goal)
    ):
        return []
    # Prevent runaway replan loops when all planned steps already succeeded (incl. write + readback)
    if (
        not has_failure
        and not needs_observation
        and not missing_outputs
        and run.steps
        and all(s.status == "done" for s in run.steps)
        and (
            (
                all(s.tool in _READONLY_INSPECT_TOOLS for s in run.steps)
                and run._replans_used >= 1
            )
            or (
                len(run.steps) >= 3
                and any(s.tool in {"system.file_read", "exec_python"} for s in run.steps[1:])
                and any(s.tool in {"system.file_write", "exec_python"} for s in run.steps)
                and not re.search(r"\b(?:delete|remove|uninstall|trash|whatsapp|send|zip|archive)\b", run.goal, re.I)
            )
        )
    ):
        return []

    remaining = max(1, run.max_steps_limit - len(run.steps))
    menu = self.select_tool_menu(
        run.goal,
        forbidden_tools=run.forbidden_tools,
        forbidden_prefixes=run.forbidden_prefixes,
        forbid_dangerous=run.forbid_dangerous,
    )
    by_name = {item["name"]: item for item in self.catalog()}
    tool_lines = [
        f"- {t['name']} [{t['safety']}]: {t['description']} args={_compact_schema(t.get('parameters'))}"
        for t in menu
    ]
    bb_notes = [str(n) for n in (run.blackboard.get("notes") or [])[-6:]]
    found_files = [str(f) for f in (run.blackboard.get("found_files") or [])[-6:]]
    failed_list = list(run.blackboard.get("failed_approaches") or [])
    failed_sigs = {str(f.get("sig") or "") for f in failed_list}
    done_readonly_sigs = {
        self._step_signature(s.tool, s.arguments)
        for s in run.steps
        if s.status == "done" and s.tool in _READONLY_INSPECT_TOOLS
    }
    failed_text = "\n".join(
        f"- {f.get('tool')}: {f.get('error')}" for f in failed_list[-5:]
    )

    prompt_parts = [
        f"User Goal: {run.goal} (Steps executed: {len(run.steps)}/{run.max_steps_limit})",
        "Execution Progress:\n" + self._compact_execution_window(run),
    ]
    if needs_observation:
        prompt_parts.append("Launch succeeded but the requested observation is missing. "
                            "Choose an inspection or measurement tool. Do not launch again.")
    if missing_outputs:
        prompt_parts.append(
            "Required output files are still missing or unverified:\n"
            + "\n".join(f"- {path}" for path in missing_outputs)
            + "\nCreate and verify every listed output before declaring completion."
        )
    if found_files:
        prompt_parts.append("Discovered File Paths:\n" + "\n".join(found_files))
    if bb_notes:
        prompt_parts.append("Shared Blackboard Notes:\n" + "\n".join(bb_notes))
    if last_failed and failed_text:
        prompt_parts.append(
            "Failed Approaches (DO NOT repeat exact broken calls — pivot to an alternate tool/folder/shell approach, or use forge.create -> forge.enable if a new tool is needed):\n"
            + failed_text
        )
    prompt_parts.append("Available Tools:\n" + ("\n".join(tool_lines) or "(none)"))
    prompt_parts.append(
        f"Emit up to {min(remaining, 6)} concrete next steps to advance/finish the goal (or pivot if a step failed), "
        "or set done=true with empty next_steps if the goal is already complete. Output JSON {done, next_steps}."
    )
    prompt = "\n\n".join(prompt_parts)
    run._replans_used += 1
    generate_fn = getattr(self.models, "generate", None)
    if not callable(generate_fn):
        return []
    try:
        res = await asyncio.wait_for(
            generate_fn(
                prompt,
                system=(
                "You are JARVIS ONE's adaptive long-horizon planner & recovery engine. Output valid JSON {done, next_steps}. "
                "Set done=true ONLY when EVERY requirement and step in User Goal already has verified executed tool evidence in Execution Progress; "
                "if any requested output (directory, JSON/script file, zip archive, zip listing) is still missing, emit concrete next_steps to finish it; "
                "if the previous approach failed, pick a DIFFERENT approach (e.g. search broader folder, system.file_read, "
                "whatsapp.send with resolved path, system.shell fallback, automation.*, or forge.create -> forge.enable, or forge.upgrade to improve existing custom plugins). "
                "Omit image_b64 when referencing an earlier screenshot (auto-attached). "
                "Never repeat the exact same failing call."
            ),
            temperature=0.0,
            max_tokens=384,
            backend=backend,
            json_schema=FOLLOWUP_SCHEMA,
            smart=True if backend is None else None,
                task_hint=self._choose_plan_task_hint(run.goal) if has_failure else "tool_calling",
            ),
            timeout=180.0,
        )
        parsed = res.get("parsed") or json.loads(str(res.get("content") or "{}"))
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(parsed, Mapping) or parsed.get("done", True):
        return []
    raw_steps = parsed.get("next_steps") if isinstance(parsed.get("next_steps"), list) else []
    added: list[WorklistStep] = []
    next_id = (max((s.id for s in run.steps), default=0)) + 1
    for raw in raw_steps[:remaining]:
        if not isinstance(raw, Mapping):
            continue
        tool_name = str(raw.get("tool") or "").strip().split("(", 1)[0].strip()
        if needs_observation and tool_name == "system.open":
            continue
        if tool_name not in by_name:
            continue
        meta = by_name[tool_name]
        args = raw.get("arguments")
        clean_args = dict(args) if isinstance(args, Mapping) else {}
        if tool_name == "system.shell" and not clean_args.get("command") and not clean_args.get("argv"):
            continue
        sig = self._step_signature(tool_name, clean_args)
        # Loop breaker: refuse exact repeat of a failed call OR already-succeeded read-only inspect call
        if sig in failed_sigs or sig in done_readonly_sigs:
            continue
        added.append(
            WorklistStep(
                id=next_id,
                title=str(raw.get("title") or tool_name),
                tool=tool_name,
                arguments=clean_args,
                safety=str(meta.get("safety") or "safe"),
            )
        )
        next_id += 1
    return added
