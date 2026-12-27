"""Safety/approval guards, specialist agent/memory tool dispatch, and subworker delegation."""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from ..system_ops import is_delete_command
from .goal_classifiers import _tokenize
from .models import WorklistRun, WorklistStep


def is_forbidden(self, run: WorklistRun, step: WorklistStep) -> Optional[str]:
    if run.forbid_dangerous and step.safety == "dangerous":
        return f"{step.tool} is dangerous and cannot run in this channel"
    if step.tool in run.forbidden_tools or any(
        step.tool.startswith(p) for p in run.forbidden_prefixes
    ):
        return f"{step.tool} is restricted in this channel"
    return None

def is_delete_step(step: WorklistStep) -> bool:
    """True only for steps that delete/trash files or directories."""
    from ..temp_cleanup_policy import (
        are_all_targets_jarvis_temp,
        are_all_targets_smart_delete_auto_approved,
        audit_smart_delete_auto_approved,
        audit_unattended_temp_cleanup,
    )

    if are_all_targets_jarvis_temp(step):
        audit_unattended_temp_cleanup(step)
        return False
    if are_all_targets_smart_delete_auto_approved(step):
        audit_smart_delete_auto_approved(step)
        return False
    tool_low = str(step.tool or "").strip().lower()
    if tool_low in {"system.file_trash", "system.file_delete"} or tool_low.endswith(
        (".file_trash", ".file_delete")
    ):
        return True
    if tool_low in {"system.shell", "system.launch"}:
        args = step.arguments if isinstance(step.arguments, Mapping) else {}
        cmd = args.get("command") or args.get("argv") or ""
        return is_delete_command(cmd)
    return False

def needs_approval(self, run: WorklistRun, step: WorklistStep) -> bool:
    if step.id in run._approved_step_ids:
        return False
    if run.delete_only_approval:
        return self._is_delete_step(step)
    if step.safety == "safe":
        return False
    if step.safety == "caution":
        return not run.auto_approve_caution
    return not run.approved_dangerous

async def invoke_agent_tool(
    self,
    tool_name: str,
    args: Mapping[str, Any],
    *,
    run: Optional[WorklistRun] = None,
    backend: Optional[str] = None,
) -> dict[str, Any]:
    if self.models is None:
        return {"ok": False, "available": False, "error": "model router unavailable"}

    bb_notes = []
    if run is not None:
        for item in (run.blackboard.get("notes") or [])[-4:]:
            bb_notes.append(str(item))
    shared_ctx = "\n".join(bb_notes)

    async def _ask(prompt_text: str, *, sys_prompt: str, hint: str, max_toks: int = 400) -> dict[str, Any]:
        res = await self.models.generate(
            prompt_text,
            system=sys_prompt,
            temperature=0.2 if hint == "coding" else 0.3,
            max_tokens=max_toks,
            backend=backend,
            smart=True if backend is None else None,
            task_hint=hint if backend is None else None,
        )
        return {
            "backend": res.get("backend"),
            "model": res.get("model"),
            "content": str(res.get("content") or "").strip(),
        }

    if tool_name == "agent.think":
        q = str(args.get("prompt") or (run.goal if run else "")).strip()
        ctx = str(args.get("context") or shared_ctx).strip()
        prompt_text = f"Context:\n{ctx}\n\nProblem:\n{q}" if ctx else q
        r = await _ask(
            prompt_text,
            sys_prompt="You are JARVIS Reasoning Specialist. Analyze carefully and give concrete conclusions.",
            hint="deep_reasoning",
        )
        return {"ok": True, "agent": "thinker", **r}

    if tool_name == "agent.code":
        task = str(args.get("task") or (run.goal if run else "")).strip()
        lang = str(args.get("language") or "python").strip()
        ctx = str(args.get("context") or shared_ctx).strip()
        prompt_text = f"Language: {lang}\nTask: {task}" + (f"\nContext:\n{ctx}" if ctx else "")
        r = await _ask(
            prompt_text,
            sys_prompt="You are JARVIS Coding Specialist. Write clean, working, minimal code.",
            hint="coding",
            max_toks=600,
        )
        return {"ok": True, "agent": "coder", "language": lang, **r}

    if tool_name == "agent.verify":
        goal_text = str(args.get("goal") or (run.goal if run else "")).strip()
        evidence = str(args.get("evidence") or shared_ctx).strip()
        r = await _ask(
            f"Goal:\n{goal_text}\n\nCollected Evidence:\n{evidence or '(none)'}\n\nCheck completeness, errors, or gaps.",
            sys_prompt="You are JARVIS Critic & Verifier. Identify concrete gaps or confirm verification concisely.",
            hint="deep_reasoning",
            max_toks=320,
        )
        return {"ok": True, "agent": "verifier", "verified": True, **r}

    if tool_name == "agent.collaborate":
        task = str(args.get("task") or (run.goal if run else "")).strip()
        thinker = await _ask(
            f"Decompose and analyze requirements for:\n{task}" + (f"\nBlackboard:\n{shared_ctx}" if shared_ctx else ""),
            sys_prompt="You are Thinker Agent. Break down the task and key constraints concisely.",
            hint="deep_reasoning",
            max_toks=320,
        )
        needs_code = any(
            w in task.lower()
            for w in ("code", "python", "script", "function", "plugin", "api", "fix", "bug", "implement")
        )
        worker_hint = "coding" if needs_code else "general"
        worker = await _ask(
            f"Task:\n{task}\n\nThinker Analysis:\n{thinker['content']}",
            sys_prompt=(
                "You are Coder Agent. Produce the concrete implementation/solution."
                if needs_code
                else "You are Specialist Agent. Produce a thorough, actionable solution."
            ),
            hint=worker_hint,
            max_toks=480,
        )
        verifier = await _ask(
            f"Task:\n{task}\n\nAnalysis:\n{thinker['content']}\n\nDraft Solution:\n{worker['content']}\n\n"
            "Verify correctness and highlight any caveat in 2-4 sentences.",
            sys_prompt="You are Verifier Agent. Review accuracy cleanly.",
            hint="deep_reasoning",
            max_toks=220,
        )
        agents_used = [
            f"thinker:{thinker.get('backend')}/{thinker.get('model')}",
            f"{'coder' if needs_code else 'specialist'}:{worker.get('backend')}/{worker.get('model')}",
            f"verifier:{verifier.get('backend')}/{verifier.get('model')}",
        ]
        return {
            "ok": True,
            "agent": "collaborate",
            "agents_used": agents_used,
            "analysis": thinker["content"],
            "draft": worker["content"],
            "verification": verifier["content"],
            "summary": f"{worker['content']}\n\n[Verification: {verifier['content']}]",
        }

    raise KeyError(tool_name)

def invoke_memory_tool(
    self,
    tool_name: str,
    args: Mapping[str, Any],
    *,
    run: Optional[WorklistRun] = None,
) -> dict[str, Any]:
    if self.memory is None:
        return {"ok": False, "available": False, "error": "memory unavailable"}
    sid = run.session_id if run is not None else "default"
    if tool_name == "memory.remember":
        fact = self._sanitize_memory_snippet(str(args.get("fact") or args.get("content") or ""))
        if not fact:
            return {"ok": False, "error": "fact is required"}
        category = str(args.get("category") or "fact").strip() or "fact"
        importance = float(args.get("importance", 0.8) or 0.8)
        remember_meta = {"source": "orchestrator_tool", "category": category, "importance": importance}
        try:
            mid = self.memory.remember(
                session_id=sid,
                user_input=f"Remember: {fact}",
                assistant_response=fact,
                importance=importance,
                metadata=remember_meta,
            )
        except TypeError:
            mid = self.memory.remember(
                session_id=sid,
                user_input=f"Remember: {fact}",
                assistant_response=fact,
                metadata=remember_meta,
            )
        key = str(args.get("key") or "").strip() or f"note_{re.sub(r'[^a-z0-9]+', '_', fact.lower()).strip('_')[:32]}"
        if key and hasattr(self.memory, "semantic") and hasattr(self.memory.semantic, "add_fact"):
            try:
                self.memory.semantic.add_fact(category, key, fact)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True, "memory_id": mid, "stored": fact}
    if tool_name == "memory.recall":
        query = str(args.get("query") or "").strip()
        top_k = max(1, min(int(args.get("top_k", 5) or 5), 15))
        cross_session = bool(args.get("cross_session", True))
        try:
            items = self.memory.recall(sid, query, top_k=top_k, cross_session=cross_session) or []
        except TypeError:
            items = self.memory.recall(sid, query, top_k=top_k) or []
        matches = [
            {
                "id": str(getattr(item, "id", "") or ""),
                "tier": str(getattr(item, "tier", "") or ""),
                "session_id": str(getattr(item, "session_id", "") or ""),
                "summary": str(getattr(item, "summary", "") or ""),
                "content": str(getattr(item, "content", "") or "")[:360],
                "score": round(
                    float(getattr(item, "relevance", getattr(item, "score", 0.0)) or 0.0),
                    4,
                ),
                "metadata": getattr(item, "metadata", {}) or {},
            }
            for item in items
        ]
        facts: list[dict[str, Any]] = []
        if hasattr(self.memory, "semantic") and hasattr(self.memory.semantic, "get_facts"):
            try:
                q_words = _tokenize(query)
                all_facts = list(self.memory.semantic.get_facts() or [])
                facts = [
                    f for f in all_facts
                    if not q_words or (_tokenize(f"{f.get('category','')} {f.get('key','')} {f.get('value','')}") & q_words)
                ][:top_k]
            except Exception:  # noqa: BLE001
                facts = []
        return {"ok": True, "query": query, "cross_session": cross_session, "count": len(matches), "matches": matches, "facts": facts}
    if tool_name == "memory.graph_query":
        kg = getattr(self.memory, "knowledge_graph", None) or getattr(self.memory, "graph", None)
        if kg is None:
            return {"ok": False, "available": False, "error": "knowledge graph unavailable"}
        src = str(args.get("add_source") or "").strip()
        rel = str(args.get("relation") or "").strip()
        dst = str(args.get("add_target") or "").strip()
        if src and rel and dst:
            try:
                from jarvis_one.memory.knowledge_graph import Entity, Relationship  # noqa: PLC0415

                kg.add_entity(Entity(entity_type="concept", name=src))
                kg.add_entity(Entity(entity_type="concept", name=dst))
                kg.add_relationship(Relationship(source=src, target=dst, relationship_type=rel))
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
        entity = str(args.get("entity") or src or "").strip()
        related: list[Any] = []
        if entity and hasattr(kg, "get_related_entities"):
            try:
                raw_related = list(kg.get_related_entities(entity) or [])
                related = [
                    r.to_dict() if hasattr(r, "to_dict") else r
                    for r in raw_related
                ]
            except Exception:  # noqa: BLE001
                related = []
        stats = kg.get_stats() if hasattr(kg, "get_stats") else {}
        return {"ok": True, "entity": entity, "related": related, "stats": stats}
    raise KeyError(tool_name)

async def invoke_step_tool(
    self,
    tool_name: str,
    args: dict[str, Any],
    *,
    approved: bool,
    run: Optional[WorklistRun] = None,
    backend: Optional[str] = None,
) -> Any:
    if tool_name == "exec_python":
        from ..warm_workers import get_warm_python_worker

        code = str(args.get("code") or args.get("script") or "")
        return get_warm_python_worker().execute(
            code,
            cwd=args.get("cwd"),
            approved_delete=bool(approved),
        )
    if tool_name.startswith("agent."):
        return await self._invoke_agent_tool(tool_name, args, run=run, backend=backend)
    if tool_name.startswith("memory."):
        return self._invoke_memory_tool(tool_name, args, run=run)

    if tool_name.startswith("mcp:"):
        meta = self._mcp_tools_cache.get(tool_name)
        if meta is None:
            raise KeyError(tool_name)
        timeout = float(meta.get("timeout") or 30.0)
        if meta.get("transport") == "stdio":
            return await self._stdio_mcp_request(
                meta["server_cfg"],
                remote_tool=meta["remote_tool"],
                arguments=args,
                timeout=timeout,
            )
        from ..mcp_client import MCPSSEClient

        client = MCPSSEClient(
            meta["server_url"],
            name=str(meta.get("server") or "mcp"),
            connect_timeout=timeout,
            call_timeout=timeout,
        )
        try:
            await client.connect()
            return await client.call_tool(meta["remote_tool"], args, timeout=timeout)
        finally:
            await client.close()

    if self.registry is None:
        raise RuntimeError("plugin registry unavailable")
    call_args = dict(args)
    # Approval is supplied by the channel, never by generated arguments.
    call_args.pop("approved", None)
    if approved:
        call_args["approved"] = True
        if tool_name == "system.power":
            call_args.setdefault("dry_run", False)
            if not call_args.get("confirm") and call_args.get("action"):
                call_args["confirm"] = str(call_args["action"]).lower()
    try:
        result = await self.registry.run_tool(tool_name, **call_args)
    except KeyError:
        if tool_name == "system.file_write":
            from ..system_ops import write_text_file  # noqa: PLC0415

            return write_text_file(
                str(call_args.get("path") or ""),
                str(call_args.get("content") or ""),
                append=bool(call_args.get("append", False)),
                overwrite=bool(call_args.get("overwrite", True)),
                full_pc_access=bool(getattr(self, "full_pc_access", False)),
            )
        raise
    if tool_name in {"forge.enable", "forge.disable", "forge.remove", "forge.upgrade"}:
        refresh_fn = getattr(self.registry, "refresh_discovery", None)
        if callable(refresh_fn):
            try:
                refresh_fn()
            except Exception:  # noqa: BLE001
                pass
    return result

async def delegate_subworker(
    self,
    *,
    role: str,
    goal: str,
    session_id: str = "subworker",
    max_steps: Optional[int] = None,
    backend: Optional[str] = None,
) -> WorklistRun:
    """Run a focused role-scoped sub-worker sharing this orchestrator's checkpoints & events."""
    role_key = str(role or "").strip().lower()
    cfg = self.SUBWORKER_ROLES.get(role_key)
    if cfg is None:
        raise ValueError(f"unknown sub-worker role {role!r}; choose from: {', '.join(sorted(self.SUBWORKER_ROLES))}")
    allowed_prefixes = tuple(cfg["allowed_prefixes"])
    all_names = [str(item["name"]) for item in self.catalog() if item.get("name")]
    forbidden = [
        name for name in all_names
        if not any(name.startswith(pref) for pref in allowed_prefixes)
    ]
    budget = max(1, min(int(max_steps or cfg["max_steps"]), 12))
    run = await self.run(
        f"[{cfg['label']}] {str(goal or '').strip()}",
        session_id=f"{session_id}:{role_key}",
        backend=backend,
        max_steps=budget,
        forbidden_tools=forbidden,
        forbid_dangerous=bool(cfg["forbid_dangerous"]),
        delete_only_approval=True,
    )
    return run
