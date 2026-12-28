"""Response synthesis, blackboard updates, step precondition/outcome verification, and shadow logging."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from ..model_router import ModelRouterError
from .goal_classifiers import (
    _humanize_byte_fields,
    _result_has_failure,
    _truncate_json,
    build_chat_turn_prefix,
    is_casual_checkin,
    is_simple_identity_fact_query,
    sanitize_chat_reply,
)
from .models import WorklistRun, WorklistStep
from .prompts_and_schemas import (
    JARVIS_CHAT_SYSTEM_PROMPT,
    _ACTION_HINT_RE,
    _BILINGUAL_EXPLAIN_RE,
    _CODING_CHAT_RE,
    _IMAGE_TOOL_NAMES,
    _RESULT_FOLLOWUP,
)

logger = logging.getLogger("jarvis_one.platform.orchestrator")


def previous_result(self, run: WorklistRun) -> Optional[str]:
    """Only repeat a result when the latest conversation turn agrees with the session record."""
    if not run.history or not _RESULT_FOLLOWUP.fullmatch(run.goal.strip()):
        return None
    last = run.history[-1]
    if last.get("role") != "assistant":
        return None
    previous = last.get("content", "").split("\n\nSteps:\n", 1)[0].strip()
    for prior in reversed(self._runs.values()):
        if prior.session_id != run.session_id or prior.run_id == run.run_id:
            continue
        if not prior.steps and _RESULT_FOLLOWUP.fullmatch(prior.goal.strip()):
            continue
        if not prior.steps or prior.status not in {"completed", "failed"}:
            break
        if not previous or previous != prior.final_answer.strip():
            break
        if re.search(r"\b(speed|fast)\b", run.goal, re.I) and not any(
            step.tool == "system.download_speed" for step in prior.steps
        ):
            return None
        return previous
    return None

_FILE_SEARCH_FAST_TOOLS = frozenset({
    "es.exe",
    "search.files",
    "pc_search",
    "system.files_search",
    "brain_pc_search",
})


def _is_package_tool(tool: str) -> bool:
    return tool in {
        "system.apps_installed",
        "system.packages_list",
        "system.package_resolve",
        "system.package_uninstall",
    } or tool.startswith("package.")


def _is_file_search_tool(tool: str) -> bool:
    return (
        tool in _FILE_SEARCH_FAST_TOOLS
        or tool.endswith(":brain_pc_search")
        or tool.endswith(":pc_search")
        or tool.endswith(":es.exe")
    )


def _format_package_fast_return(tool: str, args: Mapping[str, Any], res: Mapping[str, Any]) -> Optional[str]:
    """Format package_manager / system.apps_installed payloads without inventing missing fields."""
    query = str(res.get("query") or args.get("query") or "").strip()
    sources_failed = [str(s) for s in (res.get("sources_failed") or []) if str(s).strip()]

    # Inventory / list / search payloads
    items_raw = None
    for key in ("apps", "packages", "items", "results"):
        if isinstance(res.get(key), list):
            items_raw = res[key]
            break
    if items_raw is not None and tool in {
        "system.apps_installed",
        "system.packages_list",
        "package.list",
        "package.inventory",
        "package.search",
    }:
        incomplete = res.get("complete") is False or bool(sources_failed)
        if not items_raw:
            base = f"No installed matches found for '{query}'." if query else "No installed packages reported."
            if incomplete:
                detail = f"failed sources: {', '.join(sources_failed)}" if sources_failed else "inventory incomplete"
                base = base.rstrip(".") + f" ({detail})."
            return base
        total_raw = res.get("total_count")
        if total_raw is None:
            total_raw = res.get("count")
        shown = len(items_raw)
        header_parts = [f"{shown} shown"]
        if isinstance(total_raw, int) and not isinstance(total_raw, bool) and total_raw != shown:
            header_parts.append(f"of {total_raw}")
        if query:
            header_parts.append(f"query='{query}'")
        source_label = str(res.get("source") or "").strip()
        if source_label:
            header_parts.append(f"source={source_label}")
        if incomplete:
            header_parts.append("incomplete")
        lines = [f"Installed packages ({', '.join(header_parts)}):"]
        for row in items_raw[:20]:
            if not isinstance(row, Mapping):
                continue
            name = str(row.get("name") or row.get("id") or row.get("winget_id") or "").strip()
            if not name:
                continue
            extras: list[str] = []
            ver = str(row.get("version") or "").strip()
            if ver:
                extras.append(f"v{ver}" if not ver.lower().startswith("v") else ver)
            pkg_id = str(row.get("winget_id") or row.get("id") or "").strip()
            if pkg_id and pkg_id != name:
                extras.append(pkg_id)
            prov = str(row.get("source") or row.get("provider") or "").strip()
            if prov:
                extras.append(prov)
            lines.append(f"- {name}" + (f" ({', '.join(extras)})" if extras else ""))
        if shown > 20:
            lines.append(f"- ...and {shown - 20} more")
        if sources_failed:
            lines.append(f"Note: failed sources: {', '.join(sources_failed)}.")
        return "\n".join(lines) if len(lines) > 1 else None

    # Resolve / preview payloads
    if tool in {"system.package_resolve", "package.resolve", "package.preview_uninstall"}:
        status_val = str(res.get("status") or "").strip()
        if not status_val:
            return None
        pkg = res.get("exact_match") if isinstance(res.get("exact_match"), Mapping) else (
            res.get("package") if isinstance(res.get("package"), Mapping) else None
        )
        lines: list[str] = []
        if pkg is not None:
            name = str(pkg.get("name") or pkg.get("id") or query or "").strip()
            ver = str(pkg.get("version") or "").strip()
            pkg_id = str(pkg.get("winget_id") or pkg.get("id") or "").strip()
            meta = ", ".join(p for p in (f"v{ver}" if ver and not ver.lower().startswith("v") else ver, pkg_id if pkg_id != name else "") if p)
            label = f"{name} ({meta})" if meta else name
            lines.append(f"Package resolve [{status_val}]: {label}.")
        else:
            q_label = f" for '{query}'" if query else ""
            reason = str(res.get("reason") or "").strip()
            lines.append(f"Package resolve [{status_val}]{q_label}" + (f": {reason}." if reason else "."))
        method = str(res.get("removal_method") or "").strip()
        if method:
            lines.append(f"- Removal method: {method}")
        blocked_reason = str(res.get("blocked_reason") or "").strip()
        if blocked_reason:
            lines.append(f"- Blocked reason: {blocked_reason}")
        candidates = res.get("candidates")
        if pkg is None and isinstance(candidates, list) and candidates:
            lines.append(f"- Candidates ({len(candidates)}):")
            for cand in candidates[:10]:
                if isinstance(cand, Mapping):
                    cname = str(cand.get("name") or cand.get("id") or "").strip()
                    cver = str(cand.get("version") or "").strip()
                    if cname:
                        lines.append(f"  - {cname}" + (f" ({cver})" if cver else ""))
        if sources_failed:
            lines.append(f"- Failed sources: {', '.join(sources_failed)}")
        return "\n".join(lines)

    # Uninstall payloads (only fast-return on confirmed ok=True)
    if tool in {"system.package_uninstall", "package.uninstall"} and res.get("ok") is True:
        pkg = res.get("package") if isinstance(res.get("package"), Mapping) else {}
        name = str(pkg.get("name") or pkg.get("id") or query or "").strip()
        status_val = str(res.get("status") or ("removed" if res.get("removed") else "completed")).strip()
        method = str(res.get("removal_method") or "").strip()
        parts = [f"Package '{name or 'target'}' status: {status_val}"]
        if method:
            parts.append(f"via {method}")
        if res.get("pending_restart") is True:
            parts.append("(restart pending)")
        return " ".join(parts) + "."

    return None


def _format_file_search_fast_return(args: Mapping[str, Any], res: Mapping[str, Any]) -> Optional[str]:
    """Format es.exe / search.files / pc_search / system.files_search payloads truthfully."""
    files_raw = res.get("files") if isinstance(res.get("files"), list) else None
    if files_raw is None:
        for alt_key in ("results", "matches"):
            if isinstance(res.get(alt_key), list):
                files_raw = res[alt_key]
                break
    symbols_raw = res.get("symbols") if isinstance(res.get("symbols"), list) else None
    if files_raw is None and symbols_raw is None:
        return None
    files = list(files_raw or [])
    symbols = list(symbols_raw or [])
    query = str(res.get("query") or args.get("query") or "").strip()
    folder = str(res.get("folder") or res.get("path") or args.get("folder") or "").strip()
    engine = str(res.get("file_engine") or res.get("engine") or "").strip()

    if not files and not symbols:
        msg = "No matching files found"
        if query:
            msg += f" for '{query}'"
        if folder:
            msg += f" in {folder}"
        if engine:
            msg += f" (engine: {engine})"
        return msg + "."

    lines: list[str] = []
    if files:
        header = f"Search matches ({len(files)} file{'s' if len(files) != 1 else ''}"
        if query:
            header += f" for '{query}'"
        if folder:
            header += f" in {folder}"
        if engine:
            header += f", engine={engine}"
        header += "):"
        lines.append(header)
        for row in files[:20]:
            if isinstance(row, Mapping):
                label = str(row.get("path") or row.get("name") or "").strip()
                if not label:
                    continue
                size_val = row.get("size")
                if isinstance(size_val, int) and not isinstance(size_val, bool):
                    lines.append(f"- {label} ({size_val} B)")
                else:
                    lines.append(f"- {label}")
            elif isinstance(row, str) and row.strip():
                lines.append(f"- {row.strip()}")
        if len(files) > 20:
            lines.append(f"- ...and {len(files) - 20} more")
    if symbols:
        lines.append(f"Symbol matches ({len(symbols)}):")
        for sym in symbols[:10]:
            if not isinstance(sym, Mapping):
                continue
            qname = str(sym.get("qualname") or sym.get("name") or "").strip()
            if not qname:
                continue
            loc_parts = []
            spath = str(sym.get("path") or "").strip()
            sline = sym.get("start_line")
            if spath:
                loc_parts.append(Path(spath).name)
            if isinstance(sline, int) and not isinstance(sline, bool):
                loc_parts.append(f"L{sline}")
            lines.append(f"- {qname}" + (f" ({':'.join(loc_parts)})" if loc_parts else ""))
    return "\n".join(lines) if lines else None


def _format_heartbeat_fast_return(res: Mapping[str, Any]) -> Optional[str]:
    """Format heartbeat.tick payloads without fabricating missing metrics."""
    snap = res.get("snapshot") if isinstance(res.get("snapshot"), Mapping) else res
    parts: list[str] = []
    ram_pct = snap.get("ram_percent")
    if isinstance(ram_pct, (int, float)) and not isinstance(ram_pct, bool):
        parts.append(f"RAM: {float(ram_pct):.1f}%")
    downloads = snap.get("downloads_files")
    if isinstance(downloads, int) and not isinstance(downloads, bool):
        parts.append(f"Downloads: {downloads} files")
    git_dirty = snap.get("git_dirty_files")
    if isinstance(git_dirty, int) and not isinstance(git_dirty, bool):
        parts.append(f"Git dirty: {git_dirty}")
    disks = snap.get("disks") if isinstance(snap.get("disks"), list) else []
    disk_lines: list[str] = []
    for d in disks:
        if not isinstance(d, Mapping):
            continue
        mp = str(d.get("mountpoint") or d.get("device") or "").strip()
        if not mp:
            continue
        d_bits: list[str] = []
        if isinstance(d.get("percent"), (int, float)) and not isinstance(d.get("percent"), bool):
            d_bits.append(f"{float(d['percent']):.1f}% used")
        if isinstance(d.get("free_gb"), (int, float)) and not isinstance(d.get("free_gb"), bool):
            d_bits.append(f"{d['free_gb']} GB free")
        disk_lines.append(f"- Disk {mp}: {', '.join(d_bits)}" if d_bits else f"- Disk {mp}")
    alerts = res.get("alerts") if isinstance(res.get("alerts"), list) else None
    checked_at = str(snap.get("checked_at") or "").strip()

    if not parts and not disk_lines and alerts is None and not checked_at:
        return None

    header = "Heartbeat" + (f" ({checked_at})" if checked_at else "")
    header += (": " + " | ".join(parts)) if parts else "."
    lines = [header, *disk_lines]
    if alerts is not None:
        if alerts:
            lines.append(f"Alerts ({len(alerts)}):")
            for al in alerts[:5]:
                if isinstance(al, Mapping):
                    sev = str(al.get("severity") or "").strip()
                    msg = str(al.get("message") or al.get("kind") or "").strip()
                    if msg:
                        lines.append(f"- [{sev}] {msg}" if sev else f"- {msg}")
                elif str(al).strip():
                    lines.append(f"- {str(al).strip()}")
        else:
            lines.append("Alerts: 0")
    return "\n".join(lines)


def single_tool_fast_return(run: WorklistRun) -> Optional[str]:
    """Deterministic 0-LLM formatter for verified single-tool results.

    Returns ``None`` on errors, multi-step runs, missing payloads, or tools
    outside the deterministic fast-return allowlist so normal synthesis runs.
    """
    if len(run.steps) != 1:
        return None
    step = run.steps[0]
    if step.status != "done" or step.error is not None:
        return None
    if not isinstance(step.result, Mapping):
        return None
    res = step.result
    if res.get("ok") is False or res.get("available") is False:
        return None
    if _result_has_failure(res) is not None:
        return None

    tool = str(step.tool or "").strip()
    args = step.arguments if isinstance(step.arguments, Mapping) else {}

    if _is_package_tool(tool):
        return _format_package_fast_return(tool, args, res)

    if _is_file_search_tool(tool):
        return _format_file_search_fast_return(args, res)

    if tool == "system.file_edit":
        if res.get("ok") is not True or res.get("rolled_back") is True:
            return None
        target = str(res.get("path") or args.get("path") or "").strip()
        if not target:
            return None
        details: list[str] = []
        repl = res.get("replacements")
        if isinstance(repl, int) and not isinstance(repl, bool):
            details.append(f"{repl} replacement{'s' if repl != 1 else ''}")
        post_sha = str(res.get("post_sha256") or "").strip()
        if post_sha:
            details.append(f"sha256 {post_sha[:12]}")
        return f"Edited `{target}`" + (f" ({', '.join(details)})." if details else ".")

    if tool == "heartbeat.tick":
        return _format_heartbeat_fast_return(res)

    return None


async def synthesize(
    self,
    run: WorklistRun,
    *,
    backend: Optional[str],
) -> str:
    if run.degraded_reason and not run.steps:
        return (
            "[No local model backend is available]\n"
            f"{run.degraded_reason}\n\n"
            "Your request was recorded."
        )
    # Fast zero-hallucination formatting for single-step OS/system results (<1 ms vs 5-23s LLM call)
    fast_answer = self._format_fast_answer(run)
    if fast_answer is not None:
        return fast_answer
    single_fast = single_tool_fast_return(run)
    if single_fast is not None:
        return single_fast

    if run.intent == "chat" and not run.steps:
        previous = self._previous_result(run)
        if previous:
            return previous
        direct_reply = str((run.blackboard or {}).get("direct_reply") or "").strip()
        if direct_reply:
            return direct_reply

    if self.models is None:
        summary = str(run.goal_summary or "").strip()
        if summary and summary != run.goal.strip():
            return summary
        if run.steps:
            return "Done."
        return "[No local model backend is available]\nYour request was recorded."

    if run.intent == "chat" and not run.steps:
        is_casual = is_casual_checkin(run.goal)
        is_simple_identity = not is_casual and is_simple_identity_fact_query(run.goal)
        lower_g = run.goal.lower()
        _needs_memory_re = re.compile(
            r"\b(?:my|i|me|mine|remember|recall|earlier|yesterday|last|brief|forget|know\s+about|working|previous|name|who\s+am)\b",
            re.I,
        )
        needs_memory = not is_casual and (
            is_simple_identity
            or bool(_needs_memory_re.search(lower_g))
            or len(run.goal.split()) > 12
        )
        core_ctx = self._core_context_block(run.session_id) if needs_memory else ""
        if is_simple_identity and core_ctx:
            core_ctx = core_ctx[:600]
        tail_ctx = (
            self._last_run_summary_block(run.session_id, exclude_run_id=run.run_id)
            if (needs_memory and not is_simple_identity)
            else ""
        )
        # Casual turns ("thx bro", "nice", "yo") only keep brief casual exchanges (< 60 chars, single-line)
        # and exclude refusals / substantive Q&A turns so 1.7B never parrots a prior technical topic.
        _refuse_pat = re.compile(r"don't have the ability|cannot|can't|unable to|no tool access", re.I)
        history_msgs = [
            m for m in run.history[-4:]
            if len(m["content"]) < 60
            and "\n" not in m["content"]
            and not _ACTION_HINT_RE.search(m["content"])
            and not _refuse_pat.search(m["content"])
            and "Steps:" not in m["content"]
        ] if is_casual else (
            [] if is_simple_identity else self._recent_history_messages(
                run.session_id, limit=4 if needs_memory else 2, explicit_history=run.history or None
            )
        )
        memory_context = (
            await asyncio.to_thread(self._recall_context, run.session_id, run.goal)
            if (needs_memory and not (is_simple_identity and core_ctx))
            else ""
        )
        # Token-0 static prefix stays 100% byte-identical for -cram / --ctx-checkpoints!
        system = JARVIS_CHAT_SYSTEM_PROMPT
        normalized_goal = (
            re.sub(r"^\s*(?:hw?el{1,2}o+|hllo+)\b", "hello", run.goal, flags=re.I)
            if is_casual
            else run.goal
        )
        user_content = build_chat_turn_prefix(is_casual) + normalized_goal
        if not is_casual and backend is None and _BILINGUAL_EXPLAIN_RE.search(run.goal):
            if re.search(r"[\u0900-\u097f]", run.goal):
                lang_hint = "[Reply in Hindi (Devanagari script).]\n"
            elif re.search(r"[\u0980-\u09ff]", run.goal):
                lang_hint = "[Reply in Bengali script.]\n"
            else:
                lang_hint = "[Reply in natural Hinglish (Hindi words in Roman letters mixed with simple English).]\n"
            user_content = lang_hint + user_content
        if not is_casual:
            extra_blocks = [b for b in (core_ctx, memory_context, tail_ctx) if b]
            if extra_blocks:
                user_content = "\n\n".join(extra_blocks) + f"\n\nUser: {normalized_goal}"
        chat_messages = [*history_msgs, {"role": "user", "content": user_content}]
        chat_hint: Optional[str] = None
        is_short_chat = False
        if backend is None:
            is_bilingual = bool(_BILINGUAL_EXPLAIN_RE.search(run.goal))
            is_coding_chat = (
                not is_simple_identity
                and not is_bilingual
                and bool(_CODING_CHAT_RE.search(lower_g))
            )
            is_long_chat = not is_casual and not is_simple_identity and len(run.goal.split()) > 24
            is_short_chat = not is_casual and not is_coding_chat and not is_long_chat
            # Route casual, simple identity lookups, bilingual/Hinglish & short/medium chat (<= 24 words)
            # to gguf-lfm ("simple"/"bilingual") for 1-4s replies; use gguf-local only for longer chat.
            chat_hint = (
                "simple" if (is_casual or is_simple_identity or (is_short_chat and not is_bilingual))
                else ("bilingual" if is_bilingual else ("coding" if is_coding_chat else "tool_calling"))
            )
        try:
            chat_fn = getattr(self.models, "chat", None)
            generate_fn = getattr(self.models, "generate", None)
            if callable(chat_fn):
                res = await chat_fn(
                    chat_messages,
                    system=system,
                    temperature=0.72 if is_casual else 0.6,
                    max_tokens=80 if is_casual else (200 if is_short_chat else 512),
                    backend=backend,
                    smart=True if backend is None else None,
                    task_hint=chat_hint,
                )
            elif callable(generate_fn):
                res = await generate_fn(
                    run.goal,
                    system=system,
                    temperature=0.72 if is_casual else 0.6,
                    max_tokens=200 if is_short_chat else 512,
                    backend=backend,
                    smart=True if backend is None else None,
                    task_hint=chat_hint,
                )
            else:
                run.available = False
                run.degraded_reason = "No local model backend is available"
                summary = str(run.goal_summary or "").strip()
                if summary and summary != run.goal.strip():
                    return summary
                return "[No local model backend is available]\nYour request was recorded."
            run.backend_used = res.get("backend") or run.backend_used
            run.model_used = res.get("model") or run.model_used
            answer = sanitize_chat_reply(str(res.get("content") or ""))
            if is_casual and (
                not answer
                or re.search(r"\b(?:next step|proceed with|ready to respond|task completed)\b", answer, re.I)
            ):
                return "Here and ready whenever you are."
            return answer
        except ModelRouterError as exc:
            run.available = False
            run.degraded_reason = str(exc)
            return f"[No local model backend is available]\n{exc}"

    def _fmt_step_payload(step_obj: WorklistStep) -> str:
        raw = step_obj.result if step_obj.error is None else {"error": step_obj.error}
        if isinstance(raw, Mapping):
            cleaned = _humanize_byte_fields(raw)
        else:
            cleaned = raw
        return _truncate_json(cleaned, 800 if len(run.steps) > 12 else 1200)

    if len(run.steps) > 12:
        head_done = sum(1 for s in run.steps[:-10] if s.status == "done")
        head_fail = sum(1 for s in run.steps[:-10] if s.status == "failed")
        step_lines = [
            f"[Earlier Steps 1..{len(run.steps) - 10}: {head_done} done, {head_fail} failed]",
            *[
                f"Step {s.id} ({s.title} via {s.tool}) [{s.status}]: {_fmt_step_payload(s)}"
                for s in run.steps[-10:]
            ],
        ]
    else:
        step_lines = [
            f"Step {s.id} ({s.title} via {s.tool}) [{s.status}]: {_fmt_step_payload(s)}"
            for s in run.steps
        ]
    synth_prompt = (
        f"Request: {run.goal}\n"
        "Tool results:\n" + "\n".join(step_lines) + "\n\n"
        "Write ONLY the direct reply for the user in 1-4 concise sentences using concrete numbers, "
        "paths, and names from Tool results (never repeat these instructions). Only mention errors if a step failed."
    )
    generate_fn = getattr(self.models, "generate", None)
    if not callable(generate_fn):
        return "\n".join(step_lines)
    try:
        active_backend = backend
        simple_sys = len(run.steps) <= 3 and all(
            s.tool.startswith("system.") or s.tool.startswith("mcp:playwright:")
            for s in run.steps
        )
        synth_hint = "summary" if (active_backend is None and (simple_sys or len(run.steps) <= 3)) else ("tool_calling" if active_backend is None else None)
        res = await generate_fn(
            synth_prompt,
            system=(
                "You are JARVIS ONE. Reply directly and concisely to the user with the verified results "
                "(exact OS, GB, %, file names, paths). Never echo prompt headers or add 'Errors or Disabled Items: None' / 'Next Steps:'. "
                "Never claim an action succeeded if its status is failed or blocked."
            ),
            temperature=0.3,
            max_tokens=240,
            backend=active_backend,
            smart=True if active_backend is None else None,
            task_hint=synth_hint,
        )
        if run.backend_used != "deterministic":
            run.backend_used = res.get("backend") or run.backend_used
            run.model_used = res.get("model") or run.model_used
        return str(res.get("content") or "")
    except ModelRouterError:
        return "\n".join(step_lines)

def record_blackboard(self, run: WorklistRun, step: WorklistStep) -> None:
    """Persist shared observations/artifacts or failed approaches from a step on the blackboard."""
    if step.status == "failed":
        failed = run.blackboard.setdefault("failed_approaches", [])
        sig = self._step_signature(step.tool, step.arguments)
        failed.append({"sig": sig, "tool": step.tool, "error": str(step.error or "")[:200]})
        if len(failed) > 20:
            del failed[:-20]
        return
    if step.status != "done":
        return
    res = step.result
    artifacts = run.blackboard.setdefault("artifacts", [])
    notes = run.blackboard.setdefault("notes", [])
    agents_used = run.blackboard.setdefault("agents_used", [])
    found_files = run.blackboard.setdefault("found_files", [])
    summary = _truncate_json(res, 280)
    notes.append(f"[{step.tool}] {summary}")
    if len(notes) > 16:
        del notes[:-16]
    if isinstance(res, Mapping):
        if isinstance(res.get("path"), str):
            artifacts.append({"step": step.id, "tool": step.tool, "path": res["path"]})
            if Path(res["path"]).is_file() or res.get("name"):
                if res["path"] not in found_files:
                    found_files.append(res["path"])
        for entry in res.get("files") or []:
            if isinstance(entry, Mapping) and not entry.get("is_dir") and isinstance(entry.get("path"), str):
                if entry["path"] not in found_files:
                    found_files.append(entry["path"])
        if len(found_files) > 20:
            del found_files[:-20]
        for a in res.get("agents_used") or []:
            if str(a) not in agents_used:
                agents_used.append(str(a))
        if res.get("agent") and res.get("backend"):
            tag = f"{res['agent']}:{res.get('backend')}/{res.get('model')}"
            if tag not in agents_used:
                agents_used.append(tag)
        # Blueprint hook: auto-attach structural AST symbol matches when searching files/code
        if step.tool in {"system.files_search", "system.files"}:
            q_str = str((step.arguments or {}).get("query") or "").strip()
            cg = getattr(self, "code_graph", None)
            if q_str and cg is not None and hasattr(cg, "search_graph"):
                try:
                    hits = cg.search_graph(q_str, limit=5)
                    if hits:
                        sym_buf = run.blackboard.setdefault("symbol_matches", [])
                        for h in hits:
                            entry_txt = f"{h['qualname']} ({Path(h['path']).name}:{h['start_line']}-{h['end_line']})"
                            if entry_txt not in sym_buf:
                                sym_buf.append(entry_txt)
                        if len(sym_buf) > 20:
                            del sym_buf[:-20]
                        notes.append(f"[code_graph] {'; '.join(sym_buf[-5:])}")
                except Exception:  # noqa: BLE001
                    pass

def verify_step_preconditions(
    self,
    step: WorklistStep,
    by_name: Mapping[str, Mapping[str, Any]],
) -> Optional[str]:
    """Deterministic precondition check before executing a tool or subprocess."""
    if not step.tool or (by_name and step.tool not in by_name):
        return f"precondition failed: unknown tool {step.tool!r}"
    spec = by_name.get(step.tool) or {}
    params = spec.get("parameters") or {}
    required = list(params.get("required") or [])
    args = step.arguments or {}
    if step.tool in _IMAGE_TOOL_NAMES:
        required = [r for r in required if r not in {"image_b64", "path", "image_path"}]
    if step.tool == "system.shell":
        if not args.get("argv") and not args.get("command"):
            return "precondition failed: system.shell requires 'command' or 'argv'"
        return None
    missing = [k for k in required if args.get(k) in (None, "")]
    if missing:
        return f"precondition failed: {step.tool} missing required argument(s): {', '.join(missing)}"
    return None

def verify_step_outcome(self, step: WorklistStep, result: Any) -> Optional[str]:
    """Deterministic post-action verification (never trust silent empty writes)."""
    failure = _result_has_failure(result)
    if failure:
        return failure
    if step.tool == "system.close_app" and (
        not isinstance(result, Mapping) or result.get("closed") is not True or not result.get("app")
    ):
        return "No confirmed window closure"
    if step.tool == "system.download_speed":
        if (not isinstance(result, Mapping) or result.get("ok") is not True
                or type(result.get("download_mbps")) not in (int, float)
                or not 0 < result["download_mbps"] < float("inf")
                or result.get("method") != step.arguments.get("method", "auto")
                or not all(isinstance(result.get(k), str) and result[k] for k in ("source", "measured_at"))):
            return "No valid download measurement returned"
    if not isinstance(result, Mapping):
        return None
    if step.tool == "system.file_write":
        raw_path = str(result.get("path") or (step.arguments or {}).get("path") or "").strip()
        if raw_path and result.get("ok") is not False:
            try:
                p = Path(raw_path)
                if p.is_absolute():
                    if p.is_dir():
                        return f"post-check failed: write target is a directory, not a file ({raw_path})"
                    if not p.is_file():
                        return f"post-check failed: written file not found on disk ({raw_path})"
                    if p.suffix.lower() == ".json":
                        try:
                            with p.open("r", encoding="utf-8-sig") as file:
                                json.load(file)
                        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                            return f"post-check failed: written JSON is unreadable or invalid ({raw_path}): {exc}"
            except OSError as exc:
                return f"post-check failed: could not inspect write target ({raw_path}): {exc}"
    if step.tool == "system.mkdir":
        raw_path = str(result.get("path") or (step.arguments or {}).get("path") or "").strip()
        if raw_path and result.get("ok") is not False:
            try:
                p = Path(raw_path)
                if p.is_absolute() and not p.is_dir():
                    return f"post-check failed: directory not created on disk ({raw_path})"
            except OSError:
                pass
    if step.tool == "system.shell":
        rc = result.get("returncode")
        if rc not in (None, 0):
            return f"post-check failed: shell exited with code {rc}"
    return None

def record_shadow_comparison(self, run: WorklistRun) -> None:
    """Cross-check the legacy completion verdict against evidence-based rules.

    Read-only: appends nothing to the run, emits no event and returns no
    value that the caller can act on. Disagreements are logged and counted
    in ``self._shadow_stats`` so the new verifier can be evaluated before
    it is trusted to change a channel response.
    """
    try:
        from ..goal_shadow import compare_run
    except Exception:  # noqa: BLE001 - shadow must never break a run
        return
    try:
        comparison = compare_run(run)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Shadow goal comparison failed for %s: %s", run.run_id, exc)
        return
    self._last_shadow_comparison = comparison
    stats = getattr(self, "_shadow_stats", None)
    if stats is None:
        stats = self._shadow_stats = {}
    stats[comparison.kind] = stats.get(comparison.kind, 0) + 1
    if comparison.is_disagreement:
        logger.warning(
            "Shadow goal verification %s for run %s (legacy=%s, shadow=%s): %s",
            comparison.kind,
            run.run_id,
            comparison.legacy_status,
            comparison.shadow_status,
            comparison.explanation,
        )
