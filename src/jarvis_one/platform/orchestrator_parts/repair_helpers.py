"""Pytest coder self-repair and single-step argument/command repair loops."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from .goal_classifiers import _compact_schema
from .models import WorklistRun, WorklistStep
from .prompts_and_schemas import REPAIR_SCHEMA


async def repair_pytest_with_coder(self, run: WorklistRun, pytest_output: str) -> bool:
    """Feed exact pytest failure/traceback back to gguf-coder and rewrite updated files."""
    generate_fn = getattr(self.models, "generate", None)
    if not callable(generate_fn):
        return False
    schema = {
        "type": "object",
        "required": ["files"],
        "properties": {
            "files": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["path", "content"],
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                },
            }
        },
    }
    # Micro-scope current source/test file contents so small 2B/4B coders never debug blind.
    candidate_paths: list[Path] = []
    seen_paths: set[str] = set()
    for step_prev in run.steps:
        if step_prev.tool == "system.file_write":
            raw_p = str(step_prev.arguments.get("path") or "").strip()
            if raw_p and raw_p.lower().endswith(".py"):
                pp = Path(raw_p)
                key = str(pp).lower()
                if key not in seen_paths and pp.is_file():
                    seen_paths.add(key)
                    candidate_paths.append(pp)
    for pp in self._explicit_paths(run.goal):
        if pp.suffix.lower() == ".py" and pp.is_file():
            key = str(pp).lower()
            if key not in seen_paths:
                seen_paths.add(key)
                candidate_paths.append(pp)
    # Protect any files the user explicitly told us NOT to modify/edit.
    protected_names: set[str] = set()
    for m_prot in re.finditer(
        r"(?:do\s+not|don't|never|without)\s+(?:modify|modifying|edit|editing|change|changing|touch|touching)\s+([^\r\n,;]+)",
        str(run.goal or ""),
        flags=re.IGNORECASE,
    ):
        seg = m_prot.group(1)
        for mp in re.findall(r"([A-Za-z0-9_.\-\\/:]+\.(?:py|json|csv|txt|md))", seg):
            protected_names.add(Path(mp).name.lower())
    # Identify the specific failing file(s) from pytest output so we never burn 6 tok/s
    # regenerating passing sibling files or untouched tests.
    tb_text = str(pytest_output or "")
    tb_lower = tb_text.lower()
    target_paths: list[Path] = []
    test_syntax_or_fixture = bool(re.search(
        r"(?:SyntaxError|IndentationError|ModuleNotFoundError|ImportError|fixture\s+['\"][^'\"]+['\"]\s+not\s+found|ERROR\s+collecting)",
        tb_text,
    ))
    tb_hits = [pp for pp in candidate_paths if pp.name.lower() in tb_lower]
    test_hits = [pp for pp in tb_hits if pp.name.lower().startswith("test_") or pp.name.lower().endswith("_test.py")]
    src_hits = [pp for pp in tb_hits if pp not in test_hits and pp.name.lower() not in protected_names]
    non_test_candidates = [
        pp for pp in candidate_paths
        if not (pp.name.lower().startswith("test_") or pp.name.lower().endswith("_test.py"))
        and pp.name.lower() not in protected_names
    ]
    if test_syntax_or_fixture and test_hits:
        target_paths = [pp for pp in test_hits if pp.name.lower() not in protected_names][:1]
    elif src_hits:
        target_paths = src_hits[:1]
    elif test_hits and not non_test_candidates:
        target_paths = [pp for pp in test_hits if pp.name.lower() not in protected_names][:1]
    elif non_test_candidates and re.search(r"(?:AssertionError|assert\b|FAILED)", tb_text):
        target_paths = non_test_candidates[:1]
    else:
        target_paths = [pp for pp in candidate_paths if pp.name.lower() not in protected_names][:3]
    allowed_target_names = {pp.name.lower() for pp in target_paths}
    file_blocks: list[str] = []
    for pp in (target_paths or candidate_paths[:2]):
        try:
            content = pp.read_text(encoding="utf-8", errors="ignore")
            if len(content) > 4500:
                content = content[:4500] + "\n# ... truncated ..."
            file_blocks.append(f"Current file ({pp}):\n```python\n{content}\n```")
        except OSError:
            continue
    current_files_section = ("\n\n".join(file_blocks) + "\n\n") if file_blocks else ""
    # 100% local-first escalation: cap gguf-coder (2B) to at most 1 repair attempt before
    # escalating to already-resident Qwen3.5-4B (gguf-local, ttl: 0). Complex multi-rule specs
    # escalate immediately on attempt 1 so we don't burn 2+ minutes on 2B logic loops.
    goal_text = str(run.goal or "")
    bullet_count = len(re.findall(r"(?m)^\s*(?:[-*]|\d+\.)\s+", goal_text))
    is_complex_spec = bullet_count >= 3 or bool(re.search(
        r"\b(?:rfc|strict|nan|infinity|normalize|urlunparse|interval|gaps?|tokenbucket|capacity|reconcile|migrate|idempotent|wal|max_retries|semver|precedence)\b",
        goal_text,
        re.I,
    ))
    repairs_done = int(run.blackboard.get("coder_pytest_repairs") or 0)
    escalate_4b = (repairs_done >= 2) or (is_complex_spec and repairs_done >= 1)
    repair_backend = "gguf-local" if escalate_4b else "gguf-coder"
    repair_hint = "chat" if escalate_4b else "coding"
    repair_timeout = 105.0 if escalate_4b else 65.0
    repair_max_tokens = 1280 if len(target_paths) == 1 else 1536
    target_note = (
        f"Rewrite ONLY this single failing file (do NOT output or touch any other file): {target_paths[0]}\n"
        if len(target_paths) == 1 else ""
    )
    contract_block = (
        "Edge-case contract (verify every bullet before outputting code):\n"
        "- Initial state / default values match the spec exactly.\n"
        "- Boundary & empty inputs return exact documented shapes/types.\n"
        "- Invalid/rejected inputs (e.g. NaN, Infinity, bad schemes, missing keys) fail cleanly.\n"
        "- Mutated counters/accumulators/balances update properly (never overwrite with 0 or forget decrement).\n"
        "- Tests never use module-level tmp_path or assert CLI output files exist without running the CLI first.\n\n"
        if escalate_4b else ""
    )
    protect_note = (
        f"Do NOT output or modify these protected files: {', '.join(sorted(protected_names))}.\n"
        if protected_names else ""
    )
    prompt = (
        f"Goal: {run.goal}\n\n"
        f"Pytest failed with:\n{pytest_output[:2500]}\n\n"
        f"{current_files_section}"
        f"{contract_block}"
        f"{protect_note}"
        f"{target_note}"
        "Fix the failing file so all pytest tests pass.\n"
        "Carefully check off-by-one indices, string splitting tokens, and boundary cases shown in the traceback.\n"
        "If a test fails on `os.path.exists(...)` for a CLI output file, invoke the script via subprocess.run first (or test with tmp_path) instead of rewriting working calculation logic.\n"
        "Output ONLY ### FILE: <exact_path> fenced python block(s) for ONLY the failing file."
    )
    try:
        res = await asyncio.wait_for(
            generate_fn(
                prompt,
                system="You are a Python debugging specialist. Output ONLY ### FILE: <path> fenced python blocks.",
                temperature=0.0,
                max_tokens=repair_max_tokens,
                backend=repair_backend,
                fallback=True,
                task_hint=repair_hint,
            ),
            timeout=repair_timeout,
        )
        raw_text = str(res.get("content") or "")
        file_pairs = re.findall(
            r"###\s*FILE:\s*([^\r\n`]+)\s*\r?\n```(?:python|py)?\s*\r?\n(.*?)```",
            raw_text,
            flags=re.DOTALL | re.IGNORECASE,
        )
        files = [
            {"path": fp.strip().strip("`'\""), "content": fc.strip() + "\n"}
            for fp, fc in file_pairs
            if fp.strip() and fc.strip()
        ]
        if not files:
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, Mapping) and isinstance(parsed.get("files"), list):
                    files = [
                        {"path": str(f.get("path") or "").strip(), "content": str(f.get("content") or "")}
                        for f in parsed["files"]
                        if isinstance(f, Mapping)
                    ]
            except Exception:  # noqa: BLE001
                files = []
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(files, list) or not files:
        return False
    wrote_any = False
    explicit_map = {p.name: str(p) for p in self._explicit_paths(run.goal)}
    for f in files:
        if not isinstance(f, Mapping):
            continue
        fpath = str(f.get("path") or "").strip()
        if fpath and not Path(fpath).is_absolute() and Path(fpath).name in explicit_map:
            fpath = explicit_map[Path(fpath).name]
        fcontent = str(f.get("content") or "")
        if not fpath or not fcontent:
            continue
        p_check = Path(fpath)
        # Safety invariant: pytest repair may ONLY rewrite .py files outside fixtures/,
        # and when a specific failing file was isolated, never rewrite untouched siblings.
        if (
            p_check.suffix.lower() != ".py"
            or "fixtures" in {part.lower() for part in p_check.parts}
            or p_check.name.lower() in protected_names
            or (len(target_paths) == 1 and p_check.name.lower() not in allowed_target_names)
        ):
            continue
        if fpath and fcontent:
            await self._invoke_step_with_timeout(
                "system.file_write",
                {"path": fpath, "content": fcontent},
                approved=True,
                run=run,
            )
            wrote_any = True
    return wrote_any

async def try_repair_step(
    self,
    run: WorklistRun,
    step: WorklistStep,
    error_text: str,
    *,
    backend: Optional[str],
) -> Optional[tuple[str, dict[str, Any]]]:
    if self.models is None:
        return None
    by_name = {item["name"]: item for item in self.catalog()}
    meta = by_name.get(step.tool)
    schema_hint = _compact_schema(meta.get("parameters")) if meta else "{}"
    found_files = [str(f) for f in (run.blackboard.get("found_files") or [])[-6:]]
    found_hint = ("Discovered files: " + json.dumps(found_files, default=str) + "\n") if found_files else ""
    critic = getattr(self, "critic", None)
    critic_hint = ""
    if critic is not None:
        try:
            diag = critic.diagnose_symbolic(run_id=run.run_id, tool=step.tool, error=error_text, arguments=step.arguments)
            step.diagnosis_id = int(diag.get("id") or 0)
            self._last_critic_diag_id = step.diagnosis_id
            critic_hint = f"Critic diagnosis [{diag['failure_class']}]: {diag['recommendation']}\n"
        except Exception:  # noqa: BLE001
            critic_hint = ""
    if step.tool == "system.open":
        low_err = str(error_text or "").lower()
        if "not found" in low_err:
            critic_hint = (
                (critic_hint or "")
                + "Tip: If launching failed with an .exe or alias name, retry system.open with the plain app display name "
                "or query `Get-StartApps` via system.shell to discover its real AppID.\n"
            )
    try:
        from ..self_evolution import WikiSkillLedger  # noqa: PLC0415

        lessons = WikiSkillLedger().lookup_lessons(f"{step.tool} {error_text}", limit=2)
        if lessons:
            lesson_txt = "; ".join(f"{l['root_cause']} -> {l['fix']}" for l in lessons)
            critic_hint += f"Prior WikiSkill lessons: {lesson_txt[:400]}\n"
    except Exception:  # noqa: BLE001
        pass
    prompt = (
        f"Goal: {run.goal}\n"
        f"Failed step: {step.tool} with arguments {json.dumps(step.arguments, default=str)}\n"
        f"Schema: {schema_hint}\n"
        f"{found_hint}"
        f"{critic_hint}"
        f"Error: {error_text}\n"
        "Should we retry with repaired arguments? Output JSON {retry, tool, arguments}."
    )
    repair_schema = dict(REPAIR_SCHEMA)
    allowed_repair_tools = [n for n in by_name.keys() if n]
    if allowed_repair_tools:
        repair_schema = {
            **REPAIR_SCHEMA,
            "properties": {
                **REPAIR_SCHEMA["properties"],
                "tool": {"type": "string", "enum": allowed_repair_tools},
            },
        }
    try:
        res = await self.models.generate(
            prompt,
            system="Repair failed tool arguments if fixable; otherwise set retry=false.",
            temperature=0.0,
            max_tokens=512,
            backend=backend,
            json_schema=repair_schema,
            smart=True if backend is None else None,
            task_hint="tool_calling",
        )
        parsed = res.get("parsed") or json.loads(str(res.get("content") or "{}"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(parsed, Mapping) or not parsed.get("retry"):
        return None
    new_tool = str(parsed.get("tool") or step.tool).strip().split("(", 1)[0].strip()
    if new_tool not in by_name:
        return None
    new_args = parsed.get("arguments")
    return new_tool, dict(new_args) if isinstance(new_args, Mapping) else {}
