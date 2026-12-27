"""Session history loading, external contact isolation, context recall, and run memorization."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence

from .goal_classifiers import _tokenize
from .models import WorklistRun
from .prompts_and_schemas import _CASUAL_SHORT_RE

logger = logging.getLogger("jarvis_one.platform.orchestrator")


def recent_history_messages(
    self, session_id: str, limit: int = 6, explicit_history: Optional[Sequence[Mapping[str, Any]]] = None
) -> list[dict[str, str]]:
    _refuse_pat = re.compile(r"don't have the ability|cannot|can't|unable to|no tool access", re.I)
    if explicit_history:
        out: list[dict[str, str]] = []
        for item in list(explicit_history)[-limit * 2 :]:
            if isinstance(item, Mapping):
                role = str(item.get("role") or "user").lower()
                content = str(item.get("content") or "").strip()
                if role == "assistant" and _refuse_pat.search(content):
                    continue
                if role in {"user", "assistant"} and content:
                    out.append({"role": role, "content": content[:800]})
        return out
    if self.memory is None or not hasattr(self.memory, "recent_turns"):
        return []
    try:
        turns = self.memory.recent_turns(session_id, limit=limit)
    except Exception:  # noqa: BLE001
        return []
    messages: list[dict[str, str]] = []
    for t in turns or []:
        u = str(t.get("user_input") or "").strip()
        a = str(t.get("assistant_response") or "").strip()
        low_a = a.lower()
        if (
            low_a.startswith("step 1: greeting via ")
            or low_a == "[pending user confirmation]"
            or _refuse_pat.search(a)
        ):
            continue
        # Strip noisy raw tool step dumps & JSON blocks from older turns so 4B stays sharp.
        if "\nSteps:\n" in a:
            a = a.split("\nSteps:\n", 1)[0].strip()
        if a.startswith("JARVIS ONE:") and len(a) > 260:
            a = a[:260].rsplit(" ", 1)[0].strip() + "…"
        if u:
            messages.append({"role": "user", "content": u[:600]})
        if a:
            messages.append({"role": "assistant", "content": a[:600]})
    return messages[-6:]

def is_external_whatsapp_session(self, session_id: str) -> bool:
    """True only for external non-owner WhatsApp sessions (preserves owner full-PC context)."""
    sid = str(session_id or "")
    if not sid.startswith("whatsapp:"):
        return False
    wa_cfg = (self.settings or {}).get("whatsapp") or {}
    return not bool(wa_cfg.get("owner_full_control", False))

def core_context_block(self, session_id: str) -> str:
    """Semi-static <=250-token Core Profile (normalized Ring-0 facts/triples + <working_brief> + ACTIVE OVERRIDES)."""
    if self._is_external_whatsapp_session(session_id) or self._is_external_contact_session(session_id):
        return ""
    lines: list[str] = []
    if self.memory is not None:
        sem = getattr(self.memory, "semantic", None)
        if sem is not None and hasattr(sem, "get_facts"):
            try:
                facts = list(sem.get_facts() or [])
                core = [
                    f for f in facts
                    if str(f.get("category") or "").lower() in {"personal", "user", "identity", "preference"}
                ]
                if core:
                    lines.append("Core User Facts:")
                    for f in core[:10]:
                        k_label = str(f.get("key") or "").replace("_", " ").strip().title()
                        v_txt = str(f.get("value") or "").strip()[:120]
                        if k_label and v_txt:
                            lines.append(f"- [memory_tier=core] {k_label}: {v_txt}")
            except Exception:  # noqa: BLE001
                pass
    bio = getattr(self, "biomimetic", None) or (getattr(self.memory, "biomimetic", None) if self.memory is not None else None)
    if bio is not None:
        if hasattr(bio, "query_triples"):
            try:
                triples = bio.query_triples(wings=["global_user"], max_trust_ring=0, limit=6)
                if triples:
                    lines.append("Core Triples:")
                    for tr in triples[:6]:
                        lines.append(
                            f"- [memory_tier=ring0_triple] "
                            f"({tr['subject']}, {tr['predicate']}, {tr['object']})"
                        )
            except Exception:  # noqa: BLE001
                pass
        if hasattr(bio, "active_overrides"):
            try:
                overrides = bio.active_overrides(wing="global_user", limit=6)
                if overrides:
                    lines.append("ACTIVE OVERRIDES (never act on superseded values):")
                    for ov in overrides[:6]:
                        kind = str(ov.get("kind") or "")
                        ts = str(ov.get("timestamp") or "")[:19]
                        if "superseded" in kind:
                            lines.append(f"- [SUPERSEDED {ts}] {ov.get('label')}: old={ov.get('old_value') or ov.get('value')}")
                        else:
                            lines.append(f"- [ACTIVE UNTIL {str(ov.get('valid_until') or '')[:19]}] {ov.get('label')}={ov.get('value')}")
            except Exception:  # noqa: BLE001
                pass
    sc = getattr(self, "sleep_compute", None)
    if sc is not None:
        try:
            latest = sc.get_latest()
            if latest.get("available") and latest.get("brief"):
                lines.append("[memory_tier=working_brief] " + str(latest["brief"])[:400])
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(lines)[:1100]

def last_run_summary_block(self, session_id: str, *, exclude_run_id: str = "") -> str:
    """Dynamic tail block: last 1 run outcome + active foreground window (keeps prefix cached)."""
    parts: list[str] = []
    try:
        prior = [
            r for r in self.list_runs(limit=10)
            if r.get("run_id") != exclude_run_id and r.get("session_id") == session_id
        ]
        if prior:
            last = prior[0]
            steps_l = list(last.get("steps") or [])
            tools = ", ".join(dict.fromkeys(str(s.get("tool") or "") for s in steps_l if s.get("tool")))[:120]
            errs = list(last.get("errors") or [])
            err_txt = f" | Error: {str(errs[0])[:160]}" if errs else ""
            parts.append(
                f"Last Run Summary: goal=\"{str(last.get('goal') or '')[:100]}\" | "
                f"status={last.get('status')} | tools=[{tools or 'none'}]{err_txt}"
            )
    except Exception:  # noqa: BLE001
        pass
    amb = getattr(self, "ambient", None)
    if amb is not None and not self._is_external_whatsapp_session(session_id):
        try:
            snap = amb.snapshot(force=False)
            win = str((snap.get("window") or {}).get("title") or "").strip()[:80]
            if win:
                parts.append(f"Active Window: {win}")
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(parts)

def is_external_contact_session(self, session_id: str) -> bool:
    """Fail-closed check: external WhatsApp contact sessions never read private global_user facts.

    Allows the owner's own allowlisted 1:1 WhatsApp DM (matching `whatsapp.allow_from`
    hashed session ID when `whatsapp.owner_full_control` is true) plus any explicitly
    listed `allow_private_recall_sessions` / `owner_sessions`.
    """
    import hashlib

    sid = str(session_id or "").strip().lower()
    if not sid.startswith("whatsapp:"):
        return False
    settings_d = self.settings if isinstance(self.settings, dict) else {}
    wa_bridge_cfg = settings_d.get("whatsapp_bridge") if isinstance(settings_d.get("whatsapp_bridge"), dict) else {}
    wa_cfg = settings_d.get("whatsapp") if isinstance(settings_d.get("whatsapp"), dict) else {}
    allowlist = {
        str(x).strip().lower()
        for x in (
            list(wa_bridge_cfg.get("allow_private_recall_sessions") or [])
            + list(wa_bridge_cfg.get("owner_sessions") or [])
            + list(wa_cfg.get("allow_private_recall_sessions") or [])
            + list(wa_cfg.get("owner_sessions") or [])
        )
        if str(x).strip()
    }
    if wa_cfg.get("owner_full_control", False):
        for phone in (wa_cfg.get("allow_from") or []):
            digits = re.sub(r"\D", "", str(phone or ""))
            if digits:
                h12 = hashlib.sha256(digits.encode("utf-8")).hexdigest()[:12]
                allowlist.add(f"whatsapp:{h12}")
    return sid not in allowlist

def recall_context(self, session_id: str, goal: str) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    items: list[Any] = []
    is_external = self._is_external_contact_session(session_id)
    allowed_wings = [f"contact:{session_id}", "external_knowledge"] if is_external else None
    goal_lower = str(goal or "").lower()
    asks_channel_comparison = (
        not is_external
        and "whatsapp" in goal_lower
        and re.search(r"\bhud\b", goal_lower) is not None
        and re.search(r"\b(vs|versus|compare|comparison|difference)\b", goal_lower) is not None
    )
    if asks_channel_comparison and self.memory is not None:
        channel_reader = getattr(self.memory, "recent_turns_by_source", None)
        if callable(channel_reader):
            try:
                channel_turns = channel_reader(
                    {
                        "WhatsApp": ("whatsapp",),
                        "HUD chat": ("gateway_chat", "gateway_stream"),
                    },
                    limit_per_source=2,
                )
                channel_lines: list[str] = ["[Channel history; cite each source separately]"]
                for label in ("WhatsApp", "HUD chat"):
                    turns = list(channel_turns.get(label) or [])
                    channel_lines.append(f"{label}:")
                    if not turns:
                        channel_lines.append("- No persisted turns with this channel's source metadata were found.")
                        continue
                    for turn in turns:
                        user_text = self._sanitize_memory_snippet(turn.get("user_input", ""))
                        reply_text = self._sanitize_memory_snippet(turn.get("assistant_response", ""))
                        channel_lines.append(
                            f"- [source={turn.get('source', 'unknown')}] "
                            f"user: {user_text or '(empty)'}; assistant: {reply_text or '(empty)'}"
                        )
                lines.append("\n".join(channel_lines)[:1800])
            except Exception as exc:  # noqa: BLE001
                logger.debug("Channel comparison memory lookup failed: %s", exc)
    if self.memory is not None:
        try:
            items = list(
                self.memory.recall(session_id, goal, top_k=4, cross_session=(not is_external)) or []
            )
        except TypeError:
            try:
                items = list(self.memory.recall(session_id, goal, top_k=4) or [])
            except Exception:  # noqa: BLE001
                items = []
        except Exception:  # noqa: BLE001
            items = []

    suppressed: set[str] = set()
    bio_ref = getattr(self, "biomimetic", None)
    if bio_ref is not None and hasattr(bio_ref, "suppressed_contents"):
        try:
            suppressed = set(bio_ref.suppressed_contents() or set())
        except Exception:  # noqa: BLE001
            suppressed = set()

    for item in items[:4]:
        if is_external and str(getattr(item, "tier", "")) in {"semantic", "core"}:
            meta = getattr(item, "metadata", None) or {}
            if str(meta.get("wing") or "global_user") == "global_user":
                continue
        raw_text = getattr(item, "content", None) or getattr(item, "summary", None) or ""
        snippet = self._sanitize_memory_snippet(str(raw_text))
        if not snippet or snippet in seen:
            continue
        if suppressed and snippet.strip().lower() in suppressed:
            continue
        seen.add(snippet)
        meta = getattr(item, "metadata", None) or {}
        source = str(meta.get("source") or "").strip()
        tier = str(getattr(item, "tier", "") or "")
        provenance = f" [memory_tier={tier}"
        if source:
            provenance += f"; channel={source}"
        provenance += "]"
        lines.append(f"- {snippet}{provenance}")

    q_words = _tokenize(goal)
    sem = getattr(self.memory, "semantic", None) if (self.memory is not None and not is_external) else None
    if sem is not None and hasattr(sem, "get_facts"):
        try:
            for fact in list(sem.get_facts() or []):
                cat = str(fact.get("category") or "")
                key_raw = str(fact.get("key") or "")
                val_raw = str(fact.get("value") or "")
                ftext = f"{key_raw}: {val_raw}"
                match_text = f"{cat} {key_raw} {key_raw.replace('_', ' ')} {val_raw}"
                is_core_identity = cat.lower() in {"personal", "user", "identity"} and bool(
                    re.search(r"\b(name|who|me|my|i)\b", goal.lower())
                )
                if q_words and not is_core_identity and not (_tokenize(match_text) & q_words):
                    continue
                snippet = self._sanitize_memory_snippet(ftext)
                if snippet and snippet not in seen:
                    seen.add(snippet)
                    lines.append(f"- [fact] {snippet}")
                if len(lines) >= 6:
                    break
        except Exception:  # noqa: BLE001
            pass

    kg = (
        (getattr(self.memory, "knowledge_graph", None) or getattr(self.memory, "graph", None))
        if not is_external
        else None
    )
    if kg is not None and hasattr(kg, "search_entities"):
        try:
            for node in list(kg.search_entities(query=goal, limit=3) or []):
                n_name = str(getattr(node, "name", "") or "").strip()
                if not n_name:
                    continue
                rels = kg.get_related_entities(n_name, max_depth=1) if hasattr(kg, "get_related_entities") else []
                rel_names = [str(getattr(r, "name", "") or "") for r in (rels or [])[:3] if getattr(r, "name", None)]
                g_text = f"[graph] {n_name}" + (f" -> {', '.join(rel_names)}" if rel_names else "")
                snippet = self._sanitize_memory_snippet(g_text)
                if snippet and snippet not in seen:
                    seen.add(snippet)
                    lines.append(f"- {snippet}")
        except Exception:  # noqa: BLE001
            pass
    if (not is_external) and hasattr(self.memory, "get_learned_hints"):
        try:
            for hint in list(self.memory.get_learned_hints(limit=3) or []):
                snippet = self._sanitize_memory_snippet(f"[hint] {hint}")
                if snippet and snippet not in seen:
                    seen.add(snippet)
                    lines.append(f"- {snippet}")
        except Exception:  # noqa: BLE001
            pass

    # Sleep-Time Compute <working_brief> (owner/internal sessions only — never leak to external WA contacts)
    sc = getattr(self, "sleep_compute", None) if not is_external else None
    if sc is not None:
        try:
            latest = sc.get_latest()
            if latest.get("available") and latest.get("brief"):
                lines.insert(0, "[memory_tier=working_brief] " + str(latest["brief"])[:600])
            if hasattr(sc, "get_recent"):
                recent = sc.get_recent(limit=5, since_hours=24)
                formatted_updates: list[str] = []
                for row in recent[:5]:
                    brief = str(row.get("brief") or "").strip()
                    if not brief:
                        continue
                    bid = row.get("id")
                    created_at = str(row.get("created_at") or "").strip()
                    mode = str(row.get("source_mode") or "").strip()
                    if bid is not None and created_at:
                        prefix = f"[id={bid} | created_at={created_at}] "
                    else:
                        meta_parts = [
                            p
                            for p in (
                                f"id={bid}" if bid is not None else "",
                                f"{created_at}" if created_at else "",
                                f"mode={mode}" if mode else "",
                            )
                            if p
                        ]
                        prefix = f"[{' | '.join(meta_parts)}] " if meta_parts else ""
                    formatted_updates.append(f"- {prefix}{brief[:320]}")
                if formatted_updates:
                    lines.insert(
                        1,
                        "RECENT WORKING-BRIEF UPDATES (LAST 24H)\n"
                        "[memory_tier=working_brief_recent_24h]\n"
                        + "\n".join(formatted_updates),
                    )
        except Exception:  # noqa: BLE001
            pass

    # Biomimetic 4-network graph recall scored with promoted HarnessEvolver weights
    bio = getattr(self, "biomimetic", None)
    harness = getattr(self, "harness", None)
    if bio is not None:
        try:
            active_w = harness.active_config() if harness is not None else None
            bio_hits = bio.recall(
                goal,
                networks=["world", "opinion", "observation"] if not is_external else ["observation", "experience"],
                top_k=3,
                session_id=session_id,
                cross_session=(not is_external),
                wings=allowed_wings,
                weights=active_w,
            )
            self._last_recalled_bio_ids = [int(h["id"]) for h in bio_hits if float(h.get("score") or 0.0) >= 0.12]
            for h in bio_hits:
                if float(h.get("score") or 0.0) < 0.12:
                    continue
                tag = f"bio:{h.get('network', 'world')}"
                snippet = self._sanitize_memory_snippet(f"[{tag}] {h.get('content', '')}")
                if snippet and snippet not in seen:
                    seen.add(snippet)
                    lines.append(f"- {snippet}")
        except Exception:  # noqa: BLE001
            pass

    # Zero-LLM Ambient Context injected ONLY on deictic prompts ("fix this", "on my screen", etc.)
    amb = getattr(self, "ambient", None)
    if amb is not None:
        try:
            from ..ambient_context import is_deictic_prompt

            if is_deictic_prompt(goal):
                brief = amb.format_brief()
                if brief:
                    lines.append(brief[:400])
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(lines[:8])

def remember_run(self, run: WorklistRun) -> None:
    if self.memory is None:
        return
    # Keep transient readings in session history without embedding stale values.
    skip_vectors = (
        run.backend_used == "deterministic"
        and len(run.steps) == 1
        and run.steps[0].tool in {
            "system.time", "system.volume_set", "system.power", "system.disks",
            "system.info", "system.processes", "automation.screenshot", "system.download_speed",
            "system.apps_installed",
        }
    ) or (not run.steps and (bool(_CASUAL_SHORT_RE.match(run.goal)) or self._previous_result(run) is not None))
    try:
        self.memory.remember(
            session_id=run.session_id,
            user_input=run.goal,
            assistant_response=run.final_answer or run.goal_summary,
            metadata={
                "source": "orchestrator",
                "skip_vector_index": skip_vectors,
                "run_id": run.run_id,
                "intent": run.intent,
                "status": run.status,
                "steps": len(run.steps),
                "sent_at": run.sent_at,
                "replied_at": run.replied_at or datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("orchestrator memory.remember failed: %s", exc)
