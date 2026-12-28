"""
Autonomous work-list orchestrator for JARVIS ONE.

Turns any natural-language user prompt into either:
  * a direct conversational answer (`intent="chat"`), or
  * an ordered work list of concrete steps (`intent="action"`) executed one by
    one across discovered plugin tools, external MCP servers (`configs/mcp_servers.yaml`),
    and self-creation (`plugin_forge`) when enabled.

Designed for small local LLMs (1.5B–4B GGUF / Ollama):
  * Pre-filters the 130+ tool catalog down to the top-K relevant tools so small
    models see a compact, focused menu instead of drowning in schemas.
  * Uses JSON-Schema constrained output (`json_schema`) for reliable planning
    and argument repair.
  * Respects every safety/approval boundary: `safe` tools run automatically,
    while `caution` and `dangerous` tools pause cleanly for explicit approval
    (or follow caller-supplied policy) and never bypass plugin guards.
"""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import logging
import os
import re
import sqlite3
import sys
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from .dynamic.contracts import (
    CONTRACT_VERSION,
    EntityRef,
    GoalMode,
    GoalSpec,
    Outcome,
    OutcomeState,
    RunContext,
    migrate_legacy_run_dict,
)
from .dynamic.evidence import format_outcome_response
from .dynamic.runtime import (
    apply_workspace_correction,
    goal_summary_for_trace,
    is_correction_turn,
    parse_goal_dicts,
    resolve_goal_references,
)
from .dynamic.trace import MILESTONE_STAGES, TraceMismatchError
from .events import EventBus
from .model_router import ModelRouterError
from .paths import CONFIG_DIR, DATA_DIR
from .system_ops import is_delete_command, snapshot_for_undo, undo_run_edits

from .orchestrator_parts.coding_lints import (
    ast_lint_generated_python,
)
from .orchestrator_parts.goal_classifiers import (
    _software_request,
    is_casual_checkin,
    is_simple_identity_fact_query,
    build_chat_turn_prefix,
    sanitize_chat_reply,
    _is_valid_image_b64,
    _tokenize,
    _compact_schema,
    _truncate_json,
    _humanize_byte_fields,
    _result_has_failure,
    is_tier0_reflex_plan,
    is_tool_permitted,
    sanitize_memory_snippet,
    extract_thinking,
    record_trace,
    choose_plan_task_hint,
    shell_literal,
    ambiguous_cleanup_goal,
    step_signature,
    explicit_paths,
    inspection_only_close,
    pytest_step_passed,
    requested_tests_incomplete,
    needs_observation,
    requested_output_files,
    format_fast_answer,
)
from .orchestrator_parts.prompts_and_schemas import (
    _TOKEN_RE,
    PLAN_SCHEMA,
    ACTION_PLAN_SCHEMA,
    _RESULT_FOLLOWUP,
    _DOWNLOAD_REQUEST,
    _ACTION_HINT_RE,
    _PINNED_UNIVERSAL_TOOLS,
    _UNIVERSAL_EXEC_CATALOG,
    _PERSONAL_MEMORY_RE,
    _RECENT_FAILURE_FOLLOWUP_RE,
    _CLOSE_APP,
    _CLOSE_FOLLOWUP,
    _SOFTWARE_REQUEST,
    _CASUAL_SHORT_RE,
    _CASUAL_CHECKIN_RE,
    _CASUAL_CONCRETE_TARGET_RE,
    _SIMPLE_IDENTITY_RE,
    _MULTISOURCE_MEMORY_AUDIT_RE,
    _BILINGUAL_EXPLAIN_RE,
    _CODING_CHAT_RE,
    _RESEARCH_FAST_TRIGGER_RE,
    _AGGREGATION_VERB_RE,
    _DATA_FILE_EXT_RE,
    _PURE_CHAT_START_RE,
    JARVIS_CHAT_SYSTEM_PROMPT,
    _INTERNAL_TAG_RE,
    _URL_OR_FILE_EXT_RE,
    REPAIR_SCHEMA,
    FOLLOWUP_SCHEMA,
    CODE_REPAIR_SCHEMA,
    _ADAPTIVE_GOAL_RE,
    _FOLLOWUP_ACTION_RE,
    _READONLY_INSPECT_TOOLS,
    _IMAGE_TOOL_NAMES,
    _AGENT_SPECIALIST_CATALOG,
    _MEMORY_TOOL_CATALOG,
    _BYTE_SIZE_KEYS,
)
from .orchestrator_parts.models import (
    RunNotResumableError,
    WorklistRun,
    WorklistStep,
)
from .orchestrator_parts.checkpoint_and_audit import (
    init_sqlite_db as _part_checkpoint_and_audit_init_sqlite_db,
    record_execution_audit as _part_checkpoint_and_audit_record_execution_audit,
    list_execution_audit as _part_checkpoint_and_audit_list_execution_audit,
    checkpoint_path as _part_checkpoint_and_audit_checkpoint_path,
    write_checkpoint as _part_checkpoint_and_audit_write_checkpoint,
    prune_checkpoints as _part_checkpoint_and_audit_prune_checkpoints,
    load_checkpoint as _part_checkpoint_and_audit_load_checkpoint,
    clear_runs as _part_checkpoint_and_audit_clear_runs,
    undo_run as _part_checkpoint_and_audit_undo_run,
)
from .orchestrator_parts.tool_catalog import (
    collect_plugin_tools as _part_tool_catalog_collect_plugin_tools,
    enabled_mcp_servers as _part_tool_catalog_enabled_mcp_servers,
    stdio_mcp_request as _part_tool_catalog_stdio_mcp_request,
    refresh_mcp_tools as _part_tool_catalog_refresh_mcp_tools,
    catalog as _part_tool_catalog_catalog,
    select_tool_menu as _part_tool_catalog_select_tool_menu,
    sync_dynamic_catalog as _part_tool_catalog_sync_dynamic_catalog,
)
from .orchestrator_parts.trace_and_workspace import (
    run_context as _part_trace_and_workspace_run_context,
    refresh_run_deadline as _part_trace_and_workspace_refresh_run_deadline,
    ensure_public_trace as _part_trace_and_workspace_ensure_public_trace,
    publish_public_event as _part_trace_and_workspace_publish_public_event,
    emit_public_event as _part_trace_and_workspace_emit_public_event,
    public_trace as _part_trace_and_workspace_public_trace,
    workspace_for_run as _part_trace_and_workspace_workspace_for_run,
    derive_goals_for_run as _part_trace_and_workspace_derive_goals_for_run,
    apply_planner_assist as _part_trace_and_workspace_apply_planner_assist,
    record_workspace_outcomes as _part_trace_and_workspace_record_workspace_outcomes,
    finalize_dynamic_run as _part_trace_and_workspace_finalize_dynamic_run,
    update_workspace_from_run as _part_trace_and_workspace_update_workspace_from_run,
)
from .orchestrator_parts.memory_helpers import (
    recent_history_messages as _part_memory_helpers_recent_history_messages,
    is_external_whatsapp_session as _part_memory_helpers_is_external_whatsapp_session,
    core_context_block as _part_memory_helpers_core_context_block,
    last_run_summary_block as _part_memory_helpers_last_run_summary_block,
    is_external_contact_session as _part_memory_helpers_is_external_contact_session,
    recall_context as _part_memory_helpers_recall_context,
    remember_run as _part_memory_helpers_remember_run,
)
from .orchestrator_parts.fast_planners import (
    try_fast_plan as _part_fast_planners_try_fast_plan,
)
from .orchestrator_parts.domain_fast_planners import (
    pytest_command as _part_domain_fast_planners_pytest_command,
    pytest_command_from_python as _part_domain_fast_planners_pytest_command_from_python,
    try_coding_repair_plan as _part_domain_fast_planners_try_coding_repair_plan,
    try_fast_research_plan as _part_domain_fast_planners_try_fast_research_plan,
    is_log_or_data_aggregation_goal as _part_domain_fast_planners_is_log_or_data_aggregation_goal,
    try_direct_log_aggregation_plan as _part_domain_fast_planners_try_direct_log_aggregation_plan,
    try_fast_browser_plan as _part_domain_fast_planners_try_fast_browser_plan,
)
from .orchestrator_parts.chat_and_context import (
    try_early_tier0_reflex as _part_chat_and_context_try_early_tier0_reflex,
    recent_failure_followup_answer as _part_chat_and_context_recent_failure_followup_answer,
    tier3_chat_reply as _part_chat_and_context_tier3_chat_reply,
    gather_parallel_context as _part_chat_and_context_gather_parallel_context,
)
from .orchestrator_parts.safety_and_tools import (
    is_forbidden as _part_safety_and_tools_is_forbidden,
    is_delete_step as _part_safety_and_tools_is_delete_step,
    needs_approval as _part_safety_and_tools_needs_approval,
    invoke_agent_tool as _part_safety_and_tools_invoke_agent_tool,
    invoke_memory_tool as _part_safety_and_tools_invoke_memory_tool,
    invoke_step_tool as _part_safety_and_tools_invoke_step_tool,
    delegate_subworker as _part_safety_and_tools_delegate_subworker,
)
from .orchestrator_parts.repair_helpers import (
    repair_pytest_with_coder as _part_repair_helpers_repair_pytest_with_coder,
    try_repair_step as _part_repair_helpers_try_repair_step,
)
from .orchestrator_parts.synthesis_and_verify import (
    previous_result as _part_synthesis_and_verify_previous_result,
    synthesize as _part_synthesis_and_verify_synthesize,
    record_blackboard as _part_synthesis_and_verify_record_blackboard,
    verify_step_preconditions as _part_synthesis_and_verify_verify_step_preconditions,
    verify_step_outcome as _part_synthesis_and_verify_verify_step_outcome,
    record_shadow_comparison as _part_synthesis_and_verify_record_shadow_comparison,
)
from .orchestrator_parts.step_preparation import (
    prepare_step_args as _part_step_preparation_prepare_step_args,
    compact_execution_window as _part_step_preparation_compact_execution_window,
    unverified_action_only_observation as _part_step_preparation_unverified_action_only_observation,
    missing_coding_verification as _part_step_preparation_missing_coding_verification,
    verified_coding_answer as _part_step_preparation_verified_coding_answer,
    missing_requested_output_files as _part_step_preparation_missing_requested_output_files,
)
from .orchestrator_parts.followup_planner import (
    maybe_plan_followup as _part_followup_planner_maybe_plan_followup,
)
from .orchestrator_parts.react_fallback import (
    react_fallback_run as _part_react_fallback_react_fallback_run,
)

logger = logging.getLogger("jarvis_one.platform.orchestrator")

_MAX_RUNS = 100
# EVOLVE-BLOCK-START: retrieval_limits
_DEFAULT_MAX_STEPS = 40
_MAX_ALLOWED_STEPS = 250
_DEFAULT_TOOL_MENU_LIMIT = 8
# EVOLVE-BLOCK-END: retrieval_limits






# Frozen token-0 constant: 100% byte-identical with routes.JARVIS_CHAT_SYSTEM_PROMPT
# so /api/chat and /api/agent/run share the exact same llama-server --cache-ram (-cram) prefix.




class WorklistOrchestrator:
    """Plans and executes step-by-step work lists using small local LLMs + tools + MCP."""

    def __init__(
        self,
        *,
        settings: Optional[Mapping[str, Any]] = None,
        registry: Any = None,
        models: Any = None,
        memory: Any = None,
        events: Optional[EventBus] = None,
        mcp_config_path: Optional[Path] = None,
        checkpoint_dir: Optional[Path] = None,
    ) -> None:
        self.settings = dict(settings or {})
        self.registry = registry
        self.models = models
        self.memory = memory
        self.events = events
        self.mcp_config_path = mcp_config_path or (CONFIG_DIR / "mcp_servers.yaml")
        self.checkpoint_dir = checkpoint_dir or (DATA_DIR / "worklists")
        orch_cfg = dict(self.settings.get("orchestrator") or {}) if isinstance(self.settings.get("orchestrator"), Mapping) else {}
        sys_cfg = dict(self.settings.get("system_os") or {}) if isinstance(self.settings.get("system_os"), Mapping) else {}
        self.step_timeout_seconds = max(5.0, float(orch_cfg.get("step_timeout_seconds", 120.0) or 120.0))
        self.delete_only_approval = bool(orch_cfg.get("delete_only_approval", False))
        self.full_pc_access = bool(sys_cfg.get("full_pc_access", False))
        self._runs: "OrderedDict[str, WorklistRun]" = OrderedDict()
        self._active_runs: dict[str, asyncio.Task[WorklistRun]] = {}
        self._mcp_tools_cache: dict[str, dict[str, Any]] = {}
        self._tier0_catalog_cache: Optional[list[dict[str, Any]]] = None
        self._tier0_catalog_key: tuple[str, ...] = ()
        # Read-only evidence-based cross-check of legacy completion. Observation
        # only: it never changes run.status, final_answer or stored checkpoints.
        self._shadow_stats: dict[str, int] = {}
        self._last_shadow_comparison: Any = None
        self._last_preflight_timings: dict[str, Any] = {}
        self._sqlite_path: Optional[Path] = (
            (self.checkpoint_dir / "worklists.sqlite")
            if (self.memory is not None or self.checkpoint_dir != (DATA_DIR / "worklists"))
            else None
        )
        if self._sqlite_path is not None:
            self._init_sqlite_db()
        # Late-2026 5-layer upgrades (isolated under checkpoint_dir during tests)
        self._init_layer_extensions()

    def _init_layer_extensions(self) -> None:
        from .ambient_context import AmbientContextBus
        from .biomimetic_memory import BiomimeticMemory
        from .code_graph import CodeGraph
        from .critic_harness import GroundedCritic, HarnessEvolver
        from .semantic_router import build_default_router
        from .skill_loop import SkillLoop
        from .sleep_compute import SleepTimeCompute

        isolated = self.checkpoint_dir != (DATA_DIR / "worklists")
        from .dynamic import DynamicRuntime

        self.dynamic = DynamicRuntime(
            settings=self.settings,
            checkpoint_dir=self.checkpoint_dir,
            isolated=isolated,
        )
        self._public_traces: dict[str, Any] = {}
        self.semantic_router = build_default_router()
        self.ambient = AmbientContextBus(ttl_seconds=3.0)
        self.code_graph = CodeGraph(
            db_path=(self.checkpoint_dir / "code_graph.sqlite") if isolated else None
        )
        self.sleep_compute = SleepTimeCompute(
            db_path=(self.checkpoint_dir / "working_brief.sqlite") if isolated else None
        )
        self.skill_loop = SkillLoop(
            skills_dir=(self.checkpoint_dir / "learned_skills") if isolated else None,
            db_path=(self.checkpoint_dir / "skills_curator.sqlite") if isolated else None,
        )
        mem_bio = getattr(self.memory, "biomimetic", None) if self.memory is not None else None
        self.biomimetic = (
            mem_bio
            if mem_bio is not None
            else BiomimeticMemory(db_path=(self.checkpoint_dir / "biomimetic.sqlite") if isolated else None)
        )
        critic_db = (self.checkpoint_dir / "critic_harness.sqlite") if isolated else None
        self.critic = GroundedCritic(db_path=critic_db)
        self.harness = HarnessEvolver(db_path=critic_db)
        try:
            self.skill_loop.sync_into_router(self.semantic_router, min_uses=1)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.semantic_router.sync_preact_fsms()
        except Exception:  # noqa: BLE001
            pass

        # Unified Hyperdrive runtime handles (lazy/isolated in tests, shared in gateway lifespan)
        from .barrier_recovery import BarrierRecoveryController
        from .safe_web_compiler import SafeWebCompiler
        from .undo_journal import UndoJournal

        self.undo_journal = UndoJournal(
            db_path=(self.checkpoint_dir / "undo_journal.sqlite") if isolated else None,
            snapshot_dir=(self.checkpoint_dir / "undo_snapshots") if isolated else None,
        )
        self.safe_web_compiler = SafeWebCompiler()
        self.barrier_recovery = BarrierRecoveryController(max_retries=2)
        self.hyperdrive: Any = None

    def attach_hyperdrive(self, executor: Any) -> None:
        """Attach the shared gateway HyperdriveStreamExecutor so all surfaces share one instance."""
        self.hyperdrive = executor
        if getattr(executor, "undo_journal", None) is None:
            executor.undo_journal = self.undo_journal
        if getattr(executor, "critic", None) is None:
            executor.critic = self.critic
        if getattr(executor, "barrier_recovery", None) is None:
            executor.barrier_recovery = self.barrier_recovery

    def run_desktop_smart(self, goal: str, *, max_turns: int = 5) -> dict[str, Any]:
        """Run a desktop goal through Instant Grammar -> PreAct 0-LLM FSM -> Live SSE Stream."""
        if self.hyperdrive is None:
            from jarvis_one.desktop.six_clocks import SixClockProfiler  # noqa: PLC0415
            from jarvis_one.desktop.stream_executor import HyperdriveStreamExecutor  # noqa: PLC0415

            self.hyperdrive = HyperdriveStreamExecutor(
                clock_profiler=SixClockProfiler(),
                undo_journal=self.undo_journal,
                critic=self.critic,
                barrier_recovery=self.barrier_recovery,
            )
        return self.hyperdrive.run_smart(goal, semantic_router=self.semantic_router, max_turns=max_turns)

    def run_safe_web(
        self,
        ring0_instruction: str,
        target_url: str,
        *,
        precompiled_code: Optional[str] = None,
        mock_page_html: Optional[str] = None,
    ) -> dict[str, Any]:
        """Execute a Baya Compile-Then-Execute web workflow with AgentHeal barrier detection."""
        from .barrier_recovery import detect_barrier  # noqa: PLC0415

        res = self.safe_web_compiler.compile_and_execute(
            ring0_instruction,
            target_url,
            precompiled_code=precompiled_code,
            mock_page_html=mock_page_html,
        )
        barrier = detect_barrier(content=res.data, actual_url=target_url)
        recovery = self.barrier_recovery.handle(target_url, barrier) if barrier.detected else None
        out = res.to_dict()
        out["barrier"] = barrier.to_dict()
        if recovery is not None:
            out["recovery"] = recovery.to_dict()
        return out

    # ── run store & disk/SQLite checkpoints + audit ──────────────────────────

    def _init_sqlite_db(self) -> None:
        return _part_checkpoint_and_audit_init_sqlite_db(self)

    def _record_execution_audit(self, run: WorklistRun, step: WorklistStep) -> None:
        return _part_checkpoint_and_audit_record_execution_audit(self, run, step)

    def list_execution_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        return _part_checkpoint_and_audit_list_execution_audit(self, limit)

    def _checkpoint_path(self, run_id: str) -> Optional[Path]:
        return _part_checkpoint_and_audit_checkpoint_path(self, run_id)

    def _write_checkpoint(self, run: WorklistRun) -> None:
        return _part_checkpoint_and_audit_write_checkpoint(self, run)

    @staticmethod
    def _prune_checkpoints(directory: Path) -> None:
        return _part_checkpoint_and_audit_prune_checkpoints(directory, max_runs=_MAX_RUNS)

    def _load_checkpoint(self, run_id: str) -> Optional[WorklistRun]:
        return _part_checkpoint_and_audit_load_checkpoint(self, run_id, default_max_steps=_DEFAULT_MAX_STEPS)

    def _save_run(self, run: WorklistRun) -> None:
        if run.run_id in self._runs:
            self._runs.move_to_end(run.run_id)
        self._runs[run.run_id] = run
        while len(self._runs) > _MAX_RUNS:
            self._runs.popitem(last=False)
        self._write_checkpoint(run)

    @staticmethod
    def _is_tier0_reflex_plan(backend_used: str | None, steps: Sequence[WorklistStep]) -> bool:
        return is_tier0_reflex_plan(backend_used, steps)

    def _try_early_tier0_reflex(
        self,
        goal: str,
        *,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
    ) -> Optional[tuple[str, list[WorklistStep]]]:
        return _part_chat_and_context_try_early_tier0_reflex(self, goal, forbidden_tools=forbidden_tools, forbidden_prefixes=forbidden_prefixes, forbid_dangerous=forbid_dangerous)

    @classmethod
    def _is_tier0_reflex_run(cls, run: WorklistRun) -> bool:
        return cls._is_tier0_reflex_plan(run.backend_used, run.steps)

    def get_run(self, run_id: str) -> Optional[WorklistRun]:
        run = self._runs.get(run_id)
        if run is None:
            run = self._load_checkpoint(run_id)
            if run is not None:
                self._runs[run.run_id] = run
        return run

    def clear_runs(self, session_id: Optional[str] = None) -> int:
        return _part_checkpoint_and_audit_clear_runs(self, session_id)

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        items = list(reversed(self._runs.values()))[: max(1, int(limit or 20))]
        return [run.to_dict() for run in items]

    def undo_run(self, run_id: str) -> dict[str, Any]:
        return _part_checkpoint_and_audit_undo_run(self, run_id)

    def run_idle_maintenance(self) -> dict[str, Any]:
        """Run unattended idle maintenance: consolidate sessions, tune hints, & report audit stats."""
        cons: dict[str, Any] = {"ok": False, "reason": "memory unavailable"}
        if self.memory is not None and hasattr(self.memory, "consolidate_all"):
            cons = self.memory.consolidate_all(limit_sessions=10)
        elif self.memory is not None and hasattr(self.memory, "consolidate"):
            cons = self.memory.consolidate("default")
        tuned: dict[str, Any] = {}
        if self.memory is not None and hasattr(self.memory, "tune_from_trajectories"):
            tuned = self.memory.tune_from_trajectories()
        audit_count = len(self.list_execution_audit(limit=200))
        return {"ok": True, "consolidated": cons, "tuned": tuned, "recent_audit_entries": audit_count}

    # ── capability discovery (plugins + MCP) ──────────────────────────────────

    def _collect_plugin_tools(self) -> list[dict[str, Any]]:
        return _part_tool_catalog_collect_plugin_tools(self)

    def _enabled_mcp_servers(self) -> list[dict[str, Any]]:
        return _part_tool_catalog_enabled_mcp_servers(self)

    async def _stdio_mcp_request(
        self,
        srv: Mapping[str, Any],
        *,
        remote_tool: Optional[str] = None,
        arguments: Optional[dict[str, Any]] = None,
        timeout: float = 15.0,
    ) -> Any:
        return await _part_tool_catalog_stdio_mcp_request(self, srv, remote_tool=remote_tool, arguments=arguments, timeout=timeout)

    async def refresh_mcp_tools(self) -> list[dict[str, Any]]:
        return await _part_tool_catalog_refresh_mcp_tools(self)

    def catalog(self) -> list[dict[str, Any]]:
        return _part_tool_catalog_catalog(self)

    @staticmethod
    def _is_tool_permitted(
        item: Mapping[str, Any],
        *,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
    ) -> bool:
        return is_tool_permitted(item, forbidden_tools=forbidden_tools, forbidden_prefixes=forbidden_prefixes, forbid_dangerous=forbid_dangerous)

    def select_tool_menu(
        self,
        goal: str,
        limit: int = _DEFAULT_TOOL_MENU_LIMIT,
        *,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
    ) -> list[dict[str, Any]]:
        return _part_tool_catalog_select_tool_menu(self, goal, limit, forbidden_tools=forbidden_tools, forbidden_prefixes=forbidden_prefixes, forbid_dangerous=forbid_dangerous, default_limit=_DEFAULT_TOOL_MENU_LIMIT)

    # ── events & memory helpers ─────────────────────────────────────────────

    async def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.events is None:
            return
        try:
            await self.events.publish(event_type, payload, source="orchestrator")
        except Exception:  # noqa: BLE001
            pass

    # ── dynamic engine helpers (D02–D09) ─────────────────────────────────────

    def _sync_dynamic_catalog(self) -> None:
        return _part_tool_catalog_sync_dynamic_catalog(self)

    def _run_context(self, run: WorklistRun) -> Optional[RunContext]:
        return _part_trace_and_workspace_run_context(self, run)

    def _refresh_run_deadline(self, run: WorklistRun) -> None:
        return _part_trace_and_workspace_refresh_run_deadline(self, run)

    def _ensure_public_trace(self, run: WorklistRun):
        return _part_trace_and_workspace_ensure_public_trace(self, run)

    def _publish_public_event(
        self,
        run: WorklistRun,
        stage: str,
        detail: str,
        *,
        evidence_refs: Sequence[str] = (),
        persist: Optional[bool] = None,
        **data: Any,
    ):
        return _part_trace_and_workspace_publish_public_event(self, run, stage, detail, evidence_refs=evidence_refs, persist=persist, **data)

    async def _emit_public_event(
        self,
        run: WorklistRun,
        stage: str,
        detail: str,
        *,
        evidence_refs: Sequence[str] = (),
        persist: Optional[bool] = None,
        **data: Any,
    ) -> None:
        return await _part_trace_and_workspace_emit_public_event(self, run, stage, detail, evidence_refs=evidence_refs, persist=persist, **data)

    def public_trace(
        self,
        run_id: str,
        *,
        after_seq: int = 0,
        session_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        return _part_trace_and_workspace_public_trace(self, run_id, after_seq=after_seq, session_id=session_id)

    def _workspace_for_run(self, run: WorklistRun):
        return _part_trace_and_workspace_workspace_for_run(self, run)

    def _derive_goals_for_run(
        self,
        goal: str,
        steps: Sequence[WorklistStep],
    ) -> list[GoalSpec]:
        return _part_trace_and_workspace_derive_goals_for_run(self, goal, steps)

    def _apply_planner_assist(
        self,
        goal: str,
        steps: list[WorklistStep],
        goals: Sequence[GoalSpec],
        *,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
    ) -> list[WorklistStep]:
        return _part_trace_and_workspace_apply_planner_assist(self, goal, steps, goals, forbidden_tools=forbidden_tools, forbidden_prefixes=forbidden_prefixes, forbid_dangerous=forbid_dangerous)

    def _record_workspace_outcomes(
        self,
        run: WorklistRun,
        goals: Sequence[GoalSpec],
        evaluation: Any,
    ) -> None:
        return _part_trace_and_workspace_record_workspace_outcomes(self, run, goals, evaluation)

    def _finalize_dynamic_run(
        self,
        run: WorklistRun,
        *,
        preserve_answer: bool = False,
        waiting: bool = False,
        cancelled: bool = False,
    ) -> Any:
        return _part_trace_and_workspace_finalize_dynamic_run(self, run, preserve_answer=preserve_answer, waiting=waiting, cancelled=cancelled)

    def _update_workspace_from_run(self, run: WorklistRun, *, record_assistant: bool = True) -> None:
        return _part_trace_and_workspace_update_workspace_from_run(self, run, record_assistant=record_assistant)

    def _recent_history_messages(
        self, session_id: str, limit: int = 6, explicit_history: Optional[Sequence[Mapping[str, Any]]] = None
    ) -> list[dict[str, str]]:
        return _part_memory_helpers_recent_history_messages(self, session_id, limit, explicit_history)

    def _is_external_whatsapp_session(self, session_id: str) -> bool:
        return _part_memory_helpers_is_external_whatsapp_session(self, session_id)

    def _core_context_block(self, session_id: str) -> str:
        return _part_memory_helpers_core_context_block(self, session_id)

    def _last_run_summary_block(self, session_id: str, *, exclude_run_id: str = "") -> str:
        return _part_memory_helpers_last_run_summary_block(self, session_id, exclude_run_id=exclude_run_id)

    @staticmethod
    def _sanitize_memory_snippet(text: str) -> str:
        return sanitize_memory_snippet(text)

    def _is_external_contact_session(self, session_id: str) -> bool:
        return _part_memory_helpers_is_external_contact_session(self, session_id)

    def _recall_context(self, session_id: str, goal: str) -> str:
        return _part_memory_helpers_recall_context(self, session_id, goal)

    def _remember_run(self, run: WorklistRun) -> None:
        return _part_memory_helpers_remember_run(self, run)

    # ── planning ────────────────────────────────────────────────────────────

    def _build_planner_prompt(
        self,
        goal: str,
        menu: Sequence[Mapping[str, Any]],
        memory_context: str,
        max_steps: int,
    ) -> tuple[str, str]:
        pinned_lines = [
            f"- {t['name']}[{t['safety']}]: {str(t['description']).split('.', 1)[0][:42]} ({', '.join((t.get('parameters') or {}).get('properties', {}).keys())})"
            for t in menu
            if t.get("name") in _PINNED_UNIVERSAL_TOOLS
        ]
        extra_lines = [
            f"- {t['name']}[{t['safety']}]: {str(t['description']).split('.', 1)[0][:42]} ({', '.join((t.get('parameters') or {}).get('properties', {}).keys())})"
            for t in menu
            if t.get("name") not in _PINNED_UNIVERSAL_TOOLS
        ]
        # Static Token-0 system prefix (BYTE-IDENTICAL across turns, <= 850 tokens total)
        # EVOLVE-BLOCK-START: planner_rules
        system = (
            "You are JARVIS ONE, a local Windows PC planner. Output ONLY JSON: "
            '{"intent":"action"|"chat","goal_summary":"...","reply":"...","confidence":0.9,"steps":[{"title":"...","tool":"...","arguments":{}}]}.\n'
            "Rules:\n"
            "1. Direct-Answer Rule: if Core User Facts, Working Brief, or Last Run Summary answers the user, set intent='chat', steps=[], reply with the exact answer.\n"
            "2. Use intent='action' (reply='') for live PC/OS/app/file/web/research/coding tasks; never invent live data.\n"
            "3. Desktop apps -> system.open(target='app name'); shell -> system.shell(command); Python -> exec_python(code); GUI -> automation.ui_tree/ui_action; web -> research.deep_run.\n"
            "4. Never emit Unix-only commands (cat/grep/rm), fake builtin .exe paths (rd.exe/del.exe), or XML <function> tags; delete files/folders via PowerShell Remove-Item -LiteralPath '...' -Recurse -Force. Use ONLY exact tool names and argument keys below.\n"
            "5. Explicit-Path Rule & File-Processing Rule: preserve exact user filesystem paths; inspect EXISTING named input files with system.file_read before editing, never a brand-new output path you are about to create (use system.file_write, never system.file_edit, for new files); never write empty content or substitute '.'/home.\n"
            "6. Confidence-Calibrated Reflection: if confidence <= 0.5 or target is ambiguous, inspect read-only or ask clarification in reply.\n"
            "7. Test-Execution Rule: run pytest in a fresh process via system.shell (`python -m pytest ...`); never call pytest.main() in exec_python; verify passing tests after edits.\n"
            "8. Database Rule & Unknown-CLI Rule: inspect DB schema/transactions/backups before edits; check `--help` before unknown CLIs."
        )
        # EVOLVE-BLOCK-END: planner_rules
        if pinned_lines:
            system += "\nCore Tools:\n" + "\n".join(pinned_lines)
        # Strict KV-cache order: Extra Tools -> Semi-static Core Context -> Dynamic tail + User Request
        parts = []
        if extra_lines:
            parts.append(f"Max steps: {max_steps}\nTools:\n" + "\n".join(extra_lines))
        else:
            parts.append(f"Max steps: {max_steps}\nTools:\n(use Core Tools above)")
        if memory_context:
            parts.append(memory_context[:1200])
        try:
            _home = Path.home()
            parts.append(
                f"OS Paths: home={_home} | desktop={_home / 'Desktop'} | "
                f"downloads={_home / 'Downloads'} | documents={_home / 'Documents'}"
            )
        except Exception:  # noqa: BLE001
            pass
        parts.append(f"User Request:\n{goal}")
        return system, "\n\n".join(parts)

    @staticmethod
    def _try_fast_plan(
        goal: str,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[tuple[str, list[WorklistStep]]]:
        return _part_fast_planners_try_fast_plan(goal, by_name)

    @staticmethod
    def _extract_thinking(res: Mapping[str, Any]) -> str:
        return extract_thinking(res)

    @staticmethod
    def _record_trace(run: WorklistRun, stage: str, **fields: Any) -> None:
        return record_trace(run, stage, **fields)

    @staticmethod
    def _choose_plan_task_hint(goal: str) -> str:
        return choose_plan_task_hint(goal)

    @classmethod
    def _pytest_command(cls, test_path_str: str, cwd_str: str = "") -> str:
        return _part_domain_fast_planners_pytest_command(cls, test_path_str, cwd_str)

    @staticmethod
    def _shell_literal(value: str) -> str:
        return shell_literal(value)

    @classmethod
    def _pytest_command_from_python(cls, code: str) -> Optional[str]:
        return _part_domain_fast_planners_pytest_command_from_python(cls, code)

    def _try_coding_repair_plan(
        self,
        goal: str,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[tuple[str, list[WorklistStep]]]:
        return _part_domain_fast_planners_try_coding_repair_plan(self, goal, by_name)

    @staticmethod
    def _try_fast_research_plan(
        goal: str,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[tuple[str, list[WorklistStep]]]:
        return _part_domain_fast_planners_try_fast_research_plan(goal, by_name)

    @classmethod
    def _is_log_or_data_aggregation_goal(cls, goal: str) -> bool:
        return _part_domain_fast_planners_is_log_or_data_aggregation_goal(cls, goal)

    async def _try_direct_log_aggregation_plan(
        self,
        goal: str,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[tuple[str, list[WorklistStep], str, str]]:
        return await _part_domain_fast_planners_try_direct_log_aggregation_plan(self, goal, by_name)

    @staticmethod
    def _try_fast_browser_plan(
        goal: str,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[tuple[str, list[WorklistStep]]]:
        return _part_domain_fast_planners_try_fast_browser_plan(goal, by_name)

    @staticmethod
    def _ast_lint_generated_python(
        files: Sequence[Mapping[str, str]],
        goal: str,
    ) -> list[str]:
        return ast_lint_generated_python(files, goal)

    async def _try_direct_coding_plan(
        self,
        goal: str,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[tuple[str, list[WorklistStep], str, str]]:
        """Streamlined 1-call gguf-coder plan for explicit Python+pytest or single-file edit tasks."""
        if "system.file_write" not in by_name:
            return None
        generate_fn = getattr(self.models, "generate", None)
        if not callable(generate_fn):
            return None

        lowered = str(goal or "").lower()
        explicit_paths = self._explicit_paths(goal)

        # Case A: Explicit Python module + pytest creation/execution
        if "pytest" in lowered and ".py" in lowered and "system.shell" in by_name:
            data_previews: list[str] = []
            for p_in in explicit_paths:
                if p_in.is_file() and _DATA_FILE_EXT_RE.search(p_in.name):
                    try:
                        head = p_in.read_text(encoding="utf-8", errors="ignore").splitlines()[:8]
                        if head:
                            data_previews.append(
                                f"Input preview ({p_in}, first {len(head)} lines):\n"
                                + "\n".join(line[:200] for line in head)
                            )
                    except OSError:
                        pass
            preview_block = ("\n\n" + "\n\n".join(data_previews) + "\n") if data_previews else ""
            # Discover requested output dir and module/test filenames for two-phase single-file generation.
            explicit_out_dirs = [
                p for p in explicit_paths
                if (p.is_dir() or not p.suffix) and "fixture" not in str(p).lower()
            ]
            primary_out_dir = explicit_out_dirs[0] if explicit_out_dirs else None
            mentioned_py = list(dict.fromkeys(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*\.py)\b", goal)))
            mod_names = [n for n in mentioned_py if not n.lower().startswith("test")]
            tst_names = [n for n in mentioned_py if n.lower().startswith("test")]

            def _resolve_py_path(raw_p: str) -> str:
                explicit_map_local = {p.name: str(p) for p in explicit_paths}
                fp_clean = str(raw_p or "").strip().strip("`'\"").strip()
                if not fp_clean:
                    return ""
                if not Path(fp_clean).is_absolute():
                    if Path(fp_clean).name in explicit_map_local:
                        return explicit_map_local[Path(fp_clean).name]
                    if primary_out_dir is not None:
                        return str(primary_out_dir / Path(fp_clean).name)
                elif (
                    primary_out_dir is not None
                    and Path(fp_clean).suffix.lower() == ".py"
                    and Path(fp_clean).parent.resolve() == primary_out_dir.parent.resolve()
                ):
                    return str(primary_out_dir / Path(fp_clean).name)
                return fp_clean

            def _extract_single_python(text: str) -> str:
                m_fenced = re.search(r"```(?:python|py)?\s*\r?\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
                code_s = (m_fenced.group(1) if m_fenced else text).strip()
                return (code_s + "\n") if code_s else ""

            async def _ensure_valid_ast(code_s: str, fname: str) -> str:
                import ast

                if not code_s:
                    return code_s
                try:
                    ast.parse(code_s)
                    return code_s
                except SyntaxError as syn_exc:
                    try:
                        fix_res = await asyncio.wait_for(
                            generate_fn(
                                f"Fix the Python SyntaxError in {fname} ({syn_exc}).\n"
                                f"Broken code:\n```python\n{code_s[:3500]}\n```\n"
                                "Output ONLY the corrected Python code inside a ```python block.",
                                system="You are a concise Python syntax fixer. Output ONLY one ```python block.",
                                temperature=0.0,
                                max_tokens=1024,
                                backend="gguf-coder",
                                fallback=True,
                                task_hint="coding",
                            ),
                            timeout=60.0,
                        )
                        fixed = _extract_single_python(str(fix_res.get("content") or ""))
                        if fixed:
                            ast.parse(fixed)
                            return fixed
                    except Exception:  # noqa: BLE001
                        pass
                return code_s

            files: list[dict[str, str]] = []
            res: dict[str, Any] = {}
            used_two_phase = False

            # Two-stage single-file micro-scoped generation (higher 2B accuracy, zero instruction dilution).
            if len(mod_names) == 1 and len(tst_names) == 1:
                mod_name, tst_name = mod_names[0], tst_names[0]
                mod_path_s = _resolve_py_path(mod_name)
                tst_path_s = _resolve_py_path(tst_name)
                if mod_path_s and tst_path_s and Path(mod_path_s).is_absolute():
                    mod_prompt = (
                        f"Write ONLY the Python implementation file `{mod_path_s}` ({mod_name}). Do NOT write tests yet.\n"
                        "Implement ONLY what the Request specifies — do NOT add unrelated helper functions.\n"
                        "Use the EXACT absolute file paths from Request/Input preview — never guess relative Path(__file__).parent.parent paths.\n"
                        "Double-check state mutations (e.g. decrementing counters/balances), split indices, and boundary conditions.\n"
                        f"Output ONLY a single ```python code block for {mod_name}."
                        f"{preview_block}\n\nRequest:\n{goal}"
                    )
                    try:
                        res1 = await asyncio.wait_for(
                            generate_fn(
                                mod_prompt,
                                system="You are a precise Python coding specialist. Output ONLY one ```python block for the module.",
                                temperature=0.1,
                                max_tokens=1024,
                                backend="gguf-coder",
                                fallback=True,
                                task_hint="coding",
                            ),
                            timeout=85.0,
                        )
                        res = dict(res1 or {})
                        raw1 = str(res.get("content") or "")
                        multi_pairs = re.findall(
                            r"###\s*FILE:\s*([^\r\n`]+)\s*\r?\n```(?:python|py)?\s*\r?\n(.*?)```",
                            raw1,
                            flags=re.DOTALL | re.IGNORECASE,
                        )
                        if len(multi_pairs) >= 2:
                            files = [
                                {"path": fp.strip().strip("`'\""), "content": fc.strip() + "\n"}
                                for fp, fc in multi_pairs
                                if fp.strip() and fc.strip()
                            ]
                        else:
                            # Support mocked JSON {"files": [...]} responses seamlessly.
                            try:
                                parsed_j = json.loads(raw1)
                                if isinstance(parsed_j, Mapping) and isinstance(parsed_j.get("files"), list):
                                    files = [
                                        {"path": str(f.get("path") or "").strip(), "content": str(f.get("content") or "")}
                                        for f in parsed_j["files"]
                                        if isinstance(f, Mapping)
                                    ]
                            except Exception:  # noqa: BLE001
                                pass
                        if not files:
                            mod_code = await _ensure_valid_ast(_extract_single_python(raw1), mod_name)
                            if mod_code:
                                tst_prompt = (
                                    f"Write ONLY the pytest test file `{tst_path_s}` ({tst_name}) testing `{mod_name}`.\n"
                                    "Import from the module directly (add its directory to sys.path only if needed or assume cwd is the output directory).\n"
                                    "Compute expected values programmatically from input rows/data (never guess arithmetic or SHA-256 digests).\n"
                                    "Never assert a CLI output file exists unless the test runs the script via subprocess.run first (prefer tmp_path).\n"
                                    "Never reference pytest fixtures like tmp_path at module level or inside @pytest.mark.parametrize arguments — use them only inside test function bodies.\n"
                                    f"Output ONLY a single ```python code block for {tst_name}.\n\n"
                                    f"Implementation ({mod_name}):\n```python\n{mod_code[:4000]}\n```\n"
                                    f"{preview_block}\n\nRequest:\n{goal}"
                                )
                                res2 = await asyncio.wait_for(
                                    generate_fn(
                                        tst_prompt,
                                        system="You are a precise pytest test author. Output ONLY one ```python block for the test file.",
                                        temperature=0.1,
                                        max_tokens=1024,
                                        backend="gguf-coder",
                                        fallback=True,
                                        task_hint="coding",
                                    ),
                                    timeout=85.0,
                                )
                                tst_code = await _ensure_valid_ast(_extract_single_python(str((res2 or {}).get("content") or "")), tst_name)
                                if tst_code:
                                    files = [
                                        {"path": mod_path_s, "content": mod_code},
                                        {"path": tst_path_s, "content": tst_code},
                                    ]
                                    used_two_phase = True
                    except Exception:  # noqa: BLE001
                        files = []

            if not files:
                prompt = (
                    "Generate the requested Python module and pytest test file so all pytest tests pass.\n"
                    "Never hardcode guessed SHA-256 hex digests in tests; compute expected values with hashlib or test format/determinism.\n"
                    "In pytest tests, compute expected totals/sums/winners programmatically from the input rows (never guess arithmetic by hand), and never assert a CLI output file exists unless the test invokes the CLI first (prefer tmp_path).\n"
                    "Use exact column names/headers from any previewed input file (e.g. revenue = qty * price when both columns exist).\n"
                    "Use the EXACT absolute file paths from the Request and Input preview — never guess relative Path(__file__).parent.parent paths.\n"
                    "Format your response ONLY using these exact file blocks (no extra prose):\n"
                    "### FILE: <exact_path_1>\n```python\n<code_1>\n```\n"
                    "### FILE: <exact_path_2>\n```python\n<code_2>\n```"
                    f"{preview_block}\n\n"
                    f"Request:\n{goal}"
                )
                try:
                    res = await asyncio.wait_for(
                        generate_fn(
                            prompt,
                            system="You are a concise Python coding specialist. Output ONLY ### FILE: <path> fenced python blocks.",
                            temperature=0.1,
                            max_tokens=2048,
                            backend="gguf-coder",
                            fallback=True,
                            task_hint="coding",
                        ),
                        timeout=120.0,
                    )
                except Exception:  # noqa: BLE001
                    return None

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
            if not files:
                return None
            # Pre-write AST sanity lint (<5ms): fix tmp_path scope, uninvoked .exists(), self-overwriting __main__, misnamed files.
            lint_warnings = self._ast_lint_generated_python(files, goal)
            if lint_warnings:
                lint_block = "\n".join(f"- {w}" for w in lint_warnings[:6])
                cur_blocks = "\n\n".join(
                    f"Current file ({f.get('path')}):\n```python\n{str(f.get('content') or '')[:3500]}\n```"
                    for f in files
                )
                try:
                    lfix_res = await asyncio.wait_for(
                        generate_fn(
                            f"Fix these static lint issues before running pytest:\n{lint_block}\n\n"
                            f"{cur_blocks}\n\nRequest:\n{goal}\n\n"
                            "Output ONLY ### FILE: <exact_path> fenced python blocks.",
                            system="You are a concise Python fixer. Resolve every listed lint issue and output ONLY ### FILE: <path> blocks.",
                            temperature=0.0,
                            max_tokens=1536,
                            backend="gguf-coder",
                            fallback=True,
                            task_hint="coding",
                        ),
                        timeout=65.0,
                    )
                    lraw = str((lfix_res or {}).get("content") or "")
                    lpairs = re.findall(
                        r"###\s*FILE:\s*([^\r\n`]+)\s*\r?\n```(?:python|py)?\s*\r?\n(.*?)```",
                        lraw,
                        flags=re.DOTALL | re.IGNORECASE,
                    )
                    if lpairs:
                        fixed_files = [
                            {"path": fp.strip().strip("`'\""), "content": fc.strip() + "\n"}
                            for fp, fc in lpairs
                            if fp.strip() and fc.strip()
                        ]
                        if fixed_files:
                            files = fixed_files
                except Exception:  # noqa: BLE001
                    pass
            write_meta = by_name["system.file_write"]
            shell_meta = by_name["system.shell"]
            steps: list[WorklistStep] = []
            test_path_str = ""
            for f in files:
                fpath = _resolve_py_path(str(f.get("path") or "").strip())
                fcontent = str(f.get("content") or "")
                if not fpath or not fcontent:
                    continue
                if not test_path_str and Path(fpath).name.lower().startswith("test"):
                    test_path_str = fpath
                steps.append(
                    WorklistStep(
                        id=len(steps) + 1,
                        title=f"Write {Path(fpath).name}",
                        tool="system.file_write",
                        arguments={"path": fpath, "content": fcontent},
                        safety=str(write_meta.get("safety") or "caution"),
                    )
                )
            if not steps:
                return None
            py_cands = [p for p in explicit_paths if p.suffix.lower() == ".py" and p.name.lower().startswith("test")]
            if py_cands:
                test_path_str = str(py_cands[0])
            elif not test_path_str:
                test_path_str = str(Path(steps[-1].arguments["path"]))
            cwd_str = str(Path(test_path_str).parent) if Path(test_path_str).parent != Path(".") else "."
            steps.append(
                WorklistStep(
                    id=len(steps) + 1,
                    title=f"Run pytest on {Path(test_path_str).name}",
                    tool="system.shell",
                    arguments={"command": self._pytest_command(test_path_str, cwd_str), "cwd": cwd_str},
                    safety=str(shell_meta.get("safety") or "dangerous"),
                )
            )
            plan_label = (
                f"Create {Path(test_path_str).name} (two-phase) and run pytest"
                if used_two_phase
                else f"Create code and run pytest on {Path(test_path_str).name}"
            )
            return (
                plan_label,
                steps,
                str(res.get("backend") or "gguf-coder"),
                str(res.get("model") or "gguf-coder"),
            )

        # Case B: Fast single-file edit/create for plain text/config/list files (no code execution)
        if (
            len(explicit_paths) == 1
            and "pytest" not in lowered
            and re.search(r"\b(edit|update|append|modify|replace|change|add|make|create|write|save)\b", lowered)
            and not re.search(r"\b(delete|remove|run|execute|test|browser|search)\b", lowered)
            and explicit_paths[0].suffix.lower() in {".txt", ".md", ".json", ".yaml", ".yml", ".csv", ".ini", ".cfg", ".toml", ".env"}
        ):
            target = explicit_paths[0]
            existing = ""
            if target.is_file():
                try:
                    existing = target.read_text(encoding="utf-8", errors="ignore")[:3000]
                except OSError:
                    existing = ""
            if existing:
                prompt = (
                    f"Target file: {target}\n"
                    f"Current content:\n```\n{existing}\n```\n"
                    f"Requested edit: {goal}\n"
                    'Output ONLY valid JSON: {"content":"<complete_updated_file_content>"}.'
                )
            else:
                prompt = (
                    f"Create the plain file `{target}` matching the user's request.\n"
                    f"Request: {goal}\n"
                    "Write ONLY the clean file body (e.g. one item per line for lists). Do NOT echo the prompt or add `# requested edit:` headers.\n"
                    'Output ONLY valid JSON: {"content":"<clean_file_content>"}.'
                )
            schema = {
                "type": "object",
                "required": ["content"],
                "properties": {"content": {"type": "string"}},
            }
            try:
                res = await asyncio.wait_for(
                    generate_fn(
                        prompt,
                        system="You are a precise file editor. Return ONLY valid JSON with the complete updated file content.",
                        temperature=0.0,
                        max_tokens=1024,
                        json_schema=schema,
                        smart=True,
                        task_hint="coding" if target.suffix.lower() == ".py" else "summary",
                    ),
                    timeout=60.0,
                )
            except Exception:  # noqa: BLE001
                return None
            parsed = res.get("parsed")
            if parsed is None:
                try:
                    parsed = json.loads(str(res.get("content") or "{}"))
                except Exception:  # noqa: BLE001
                    return None
            new_content = str((parsed or {}).get("content") or "") if isinstance(parsed, Mapping) else ""
            if not new_content:
                return None
            write_meta = by_name["system.file_write"]
            step = WorklistStep(
                id=1,
                title=f"Edit {target.name}",
                tool="system.file_write",
                arguments={"path": str(target), "content": new_content},
                safety=str(write_meta.get("safety") or "caution"),
            )
            return (
                f"Edit {target.name}",
                [step],
                str(res.get("backend") or "gguf-lfm"),
                str(res.get("model") or "gguf-lfm"),
            )

        # Case C: Single explicit Python script creation (+ optional execution)
        py_targets = [p for p in explicit_paths if p.suffix.lower() == ".py"]
        if (
            len(py_targets) == 1
            and "pytest" not in lowered
            and re.search(r"\b(?:write|create|make|build|generate)\b", lowered)
            and not re.search(r"\b(?:delete|remove|uninstall|trash|browser|whatsapp)\b", lowered)
        ):
            target = py_targets[0]
            prompt = (
                f"Write a standalone, working Python 3 script for this request:\n{goal}\n"
                f"Target file path: {target}\n"
                "Return ONLY a single ```python ... ``` code block with no extra prose."
            )
            try:
                res = await asyncio.wait_for(
                    generate_fn(
                        prompt,
                        system="You are a concise Python coding specialist. Output ONLY a single fenced ```python code block.",
                        temperature=0.1,
                        max_tokens=1536,
                        backend="gguf-coder",
                        fallback=True,
                        task_hint="coding",
                    ),
                    timeout=90.0,
                )
            except Exception:  # noqa: BLE001
                return None
            raw_text = str(res.get("content") or "")
            m_code = re.search(r"```(?:python|py)?\s*\r?\n(.*?)```", raw_text, flags=re.DOTALL | re.IGNORECASE)
            code_txt = (m_code.group(1) if m_code else raw_text).strip()
            if not code_txt:
                return None
            try:
                import ast as _ast  # noqa: PLC0415

                _ast.parse(code_txt)
            except SyntaxError:
                return None
            write_meta = by_name["system.file_write"]
            steps_c = [
                WorklistStep(
                    id=1,
                    title=f"Write {target.name}",
                    tool="system.file_write",
                    arguments={"path": str(target), "content": code_txt + "\n", "overwrite": True},
                    safety=str(write_meta.get("safety") or "caution"),
                )
            ]
            if re.search(r"\b(?:run|execute)\b", lowered) and "system.shell" in by_name:
                shell_meta = by_name["system.shell"]
                py_exe = (
                    sys.executable
                    if not any(ch.isspace() for ch in sys.executable)
                    else f"& {self._shell_literal(sys.executable)}"
                )
                cwd_str = str(target.parent) if str(target.parent) not in {"", "."} else "."
                steps_c.append(
                    WorklistStep(
                        id=2,
                        title=f"Run {target.name}",
                        tool="system.shell",
                        arguments={"command": f"{py_exe} {self._shell_literal(str(target))}", "cwd": cwd_str},
                        safety=str(shell_meta.get("safety") or "dangerous"),
                    )
                )
            return (
                f"Create and run {target.name}" if len(steps_c) == 2 else f"Create {target.name}",
                steps_c,
                str(res.get("backend") or "gguf-coder"),
                str(res.get("model") or "gguf-coder"),
            )
        return None

    @staticmethod
    def _ambiguous_cleanup_goal(goal: str) -> bool:
        return ambiguous_cleanup_goal(goal)

    def _recent_failure_followup_answer(self, session_id: str) -> Optional[str]:
        return _part_chat_and_context_recent_failure_followup_answer(self, session_id)

    def _tier3_chat_reply(self, goal: str) -> Optional[str]:
        return _part_chat_and_context_tier3_chat_reply(self, goal)

    async def _gather_parallel_context(
        self,
        session_id: str,
        goal: str,
        *,
        preflight_timeout_s: Optional[float] = None,
    ) -> dict[str, Any]:
        return await _part_chat_and_context_gather_parallel_context(
            self, session_id, goal, preflight_timeout_s=preflight_timeout_s
        )

    async def _plan(
        self,
        *,
        progress=None,
        goal: str,
        session_id: str,
        backend: Optional[str],
        max_steps: int,
        history: Optional[Sequence[Mapping[str, Any]]] = None,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
        state: Optional[dict[str, Any]] = None,
    ) -> tuple[str, str, list[WorklistStep], Optional[str], Optional[str], Optional[str]]:
        plan_state = state if state is not None else {}

        def set_plan(**fields: Any) -> None:
            plan_state.update(fields)
            for key, value in fields.items():
                setattr(self, f"_last_plan_{key}", value)

        tier3_reply = self._tier3_chat_reply(goal) if self.models is None else None
        if tier3_reply is not None:
            set_plan(
                thinking="Deterministic evidence-backed chat reply",
                source="tier3-chat",
                reply=tier3_reply,
                confidence=1.0,
            )
            return "chat", goal, [], "deterministic", None, None

        if self._ambiguous_cleanup_goal(goal):
            reply = "What would you like me to clean up? Please name the file, folder, or app; I won't take action until the target is clear."
            set_plan(thinking="", source="clarification", reply=reply, confidence=0.0)
            return "chat", goal, [], "deterministic", None, None

        if _RECENT_FAILURE_FOLLOWUP_RE.fullmatch(goal):
            reply = self._recent_failure_followup_answer(session_id)
            if reply is not None:
                set_plan(
                    thinking="Recent failure answered directly from persisted run evidence",
                    source="last-run-followup",
                    reply=reply,
                    confidence=1.0,
                )
                return "chat", goal, [], "deterministic", None, None

        # How-to / explain-only questions must answer directly without executing tools.
        if re.search(r"\b(?:just\s+explain|only\s+explain|don'?t\s+run\s+anything|do\s+not\s+run\s+anything)\b", goal, re.I):
            direct_ans = ""
            gen_fn = getattr(self.models, "generate", None)
            if callable(gen_fn):
                try:
                    g_res = await asyncio.wait_for(
                        gen_fn(
                            goal,
                            system="Answer clearly and concisely in plain text. Do NOT execute or claim to have executed any command.",
                            temperature=0.2,
                            max_tokens=350,
                            backend="gguf-lfm",
                            fallback=True,
                            task_hint="explain",
                        ),
                        timeout=45.0,
                    )
                    direct_ans = str((g_res or {}).get("content") or "").strip()
                except Exception:  # noqa: BLE001
                    direct_ans = ""
            set_plan(
                thinking="Explain-only request routed directly to chat (0 tools)",
                source="explain-only",
                reply=direct_ans,
            )
            return "chat", goal, [], "gguf-lfm", "gguf-lfm", None

        # Read-only "tell me if <app> is installed" queries (even with preceding "don't uninstall/close" negation).
        m_inv = re.search(r"\b(?:tell\s+me\s+)?if\s+([A-Za-z][A-Za-z0-9 .+\-]{1,30}?)\s+is\s+installed\b", goal, re.I)
        if m_inv:
            inv_catalog = {item["name"]: item for item in self.catalog()}
            if "system.apps_installed" in inv_catalog and "system.apps_installed" not in forbidden_tools:
                app_q = m_inv.group(1).strip()
                if app_q.casefold() in {"it", "this", "that", "them", "one"}:
                    prior_sw = _software_request(goal)
                    if prior_sw and str(prior_sw.get("target") or "").strip():
                        app_q = str(prior_sw["target"]).strip()
                    else:
                        m_prior = re.search(
                            r"\b(?:uninstall|remove|delete|close|kill|stop|open|launch|install|update)\s+([A-Za-z][A-Za-z0-9 .+\-]{1,30}?)(?=[,;.]|\s+(?:just|only|please|instead|but|and|if|tell)\b|$)",
                            goal[: m_inv.start()],
                            re.I,
                        )
                        if m_prior:
                            app_q = m_prior.group(1).strip()
                if app_q.casefold() not in {"it", "this", "that", "them", "one"}:
                    set_plan(thinking=f"Read-only inventory check for {app_q}", source="software-inventory", reply="")
                    return (
                        "action",
                        f"Check if {app_q} is installed (read-only)",
                        [
                            WorklistStep(
                                id=1,
                                title=f"Check installed apps for {app_q}",
                                tool="system.apps_installed",
                                arguments={"query": app_q},
                                safety=str(inv_catalog["system.apps_installed"].get("safety") or "safe"),
                            )
                        ],
                        "deterministic",
                        "inventory",
                        None,
                    )

        software = _software_request(goal)
        if software:
            tool = "system.apps_installed"
            if tool in forbidden_tools or any(tool.startswith(prefix) for prefix in forbidden_prefixes) or not any(
                item["name"] == tool for item in self.catalog()
            ):
                set_plan(thinking="", source="software-inventory", reply="")
                return "chat", "Installed application inventory unavailable. No change made.", [], "deterministic", None, None
            name = software["name"]
            title = f"Verify registration of {name} (read-only)"
            set_plan(thinking="", source="software-inventory", reply="")
            return "action", title, [WorklistStep(id=1, title=title, tool=tool, arguments={"query": name})], "deterministic", "inventory", None
        # Deterministic Tier-0 fast-paths (time, mute, volume, disks, lock, screenshot)
        # run BEFORE model availability, MCP discovery, _recall_context(), and _remember_run()
        # so reflexes complete in < 100 ms E2E.
        if backend is None:
            by_name_fast = {item["name"]: item for item in self.catalog()}
            coding_fast = self._try_coding_repair_plan(goal, by_name_fast)
            if coding_fast is not None:
                summary_f, fast_steps_f = coding_fast
                allowed_f = [
                    st for st in fast_steps_f
                    if st.tool not in forbidden_tools
                    and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                    and not (forbid_dangerous and st.safety == "dangerous")
                ]
                if allowed_f:
                    set_plan(
                        thinking="Deterministic coding repair plan matched explicit source and test paths",
                        source="coding-fast-path",
                        task_hint="coding",
                        menu=[
                            {"name": st.tool, "pinned": st.tool in _PINNED_UNIVERSAL_TOOLS, "safety": st.safety}
                            for st in allowed_f
                        ],
                        core_context_len=0,
                        reply="",
                    )
                    return "action", summary_f, allowed_f, "deterministic", "coding-fast-path", None
            fast_early = self._try_fast_plan(goal, by_name_fast)
            if fast_early is not None:
                summary_f, fast_steps_f = fast_early
                allowed_f = [
                    st for st in fast_steps_f
                    if st.tool not in forbidden_tools
                    and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                    and not (forbid_dangerous and st.safety == "dangerous")
                ]
                if allowed_f:
                    plan_state["resolved_history"] = [] if history is None else (
                        self._recent_history_messages(
                            session_id, limit=6, explicit_history=history
                        )
                    )
                    set_plan(
                        thinking=f"0 ms deterministic Tier-0 fast-path matched: {summary_f}",
                        source="fast-path",
                        task_hint="deterministic",
                        menu=[
                            {"name": st.tool, "pinned": st.tool in _PINNED_UNIVERSAL_TOOLS, "safety": st.safety}
                            for st in allowed_f
                        ],
                        core_context_len=0,
                        reply="",
                    )
                    return "action", summary_f, allowed_f, "deterministic", "fast-path", None

        resolved_history = self._recent_history_messages(
            session_id, limit=6, explicit_history=history
        )
        plan_state["resolved_history"] = resolved_history

        if self.models is None:
            set_plan(thinking="", source="unavailable", reply="")
            return "chat", goal, [], None, None, "model router unavailable"

        if resolved_history and _RESULT_FOLLOWUP.fullmatch(goal.strip()):
            set_plan(source="conversation", reply="")
            return "chat", goal, [], None, None, None

        if (
            (is_casual_checkin(goal)
             or is_simple_identity_fact_query(goal)
             or (
                (_PERSONAL_MEMORY_RE.search(goal)
                 or _PURE_CHAT_START_RE.match(goal)
                 or _BILINGUAL_EXPLAIN_RE.search(goal))
                and not _ACTION_HINT_RE.search(goal)
             ))
            and not _URL_OR_FILE_EXT_RE.search(goal)
        ):
            set_plan(thinking="Direct chat intent matched (fast conversational route).", source="chat-shortcut", reply="")
            return "chat", goal, [], None, None, None

        if self._enabled_mcp_servers() and not self._mcp_tools_cache:
            await self.refresh_mcp_tools()

        by_name = {item["name"]: item for item in self.catalog()}
        if backend is None:
            candidate = goal
            if _CLOSE_FOLLOWUP.fullmatch(" ".join(goal.split())):
                prior = next((r for r in reversed(self._runs.values()) if r.session_id == session_id), None)
                last_user = next((m["content"] for m in reversed(history or []) if m.get("role") == "user"), None)
                if (prior and prior.goal == last_user and time.time() - prior.created_at < 300
                        and self._inspection_only_close(prior)
                        and _CLOSE_APP.fullmatch(" ".join(prior.goal.split()).rstrip("?.!"))):
                    candidate = prior.goal
                else:
                    set_plan(thinking="", source="clarification", reply="Which application should I close?")
                    return "chat", "Which application should I close?", [], "deterministic", None, None
            fast = self._try_fast_plan(candidate, by_name)
            if fast is not None:
                summary, fast_steps = fast
                allowed = [
                    st for st in fast_steps
                    if st.tool not in forbidden_tools
                    and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                    and not (forbid_dangerous and st.safety == "dangerous")
                ]
                if allowed:
                    set_plan(
                        thinking=f"0 ms deterministic fast-path matched: {summary}",
                        source="fast-path",
                        task_hint="deterministic",
                        menu=[
                            {"name": st.tool, "pinned": st.tool in _PINNED_UNIVERSAL_TOOLS, "safety": st.safety}
                            for st in allowed
                        ],
                        core_context_len=0,
                        reply="",
                    )
                    return "action", summary, allowed, "deterministic", "fast-path", None
                if fast_steps[0].tool == "system.close_app":
                    set_plan(thinking="", source="policy", reply="Closing applications is disabled in this channel.")
                    return "chat", "Closing applications is disabled in this channel.", [], "deterministic", None, None

            browser_fast = self._try_fast_browser_plan(goal, by_name)
            if browser_fast is not None:
                b_summary, b_steps = browser_fast
                allowed_b = [
                    st for st in b_steps
                    if st.tool not in forbidden_tools
                    and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                    and not (forbid_dangerous and st.safety == "dangerous")
                ]
                if allowed_b:
                    set_plan(
                        thinking=f"0 ms deterministic browser fast-path: {b_summary}",
                        source="browser-fast-path",
                        task_hint="deterministic",
                        menu=[{"name": st.tool, "pinned": False, "safety": st.safety} for st in allowed_b],
                        core_context_len=0,
                        reply="",
                    )
                    return "action", b_summary, allowed_b, "deterministic", "browser-fast-path", None

            research_fast = self._try_fast_research_plan(goal, by_name)
            if research_fast is not None:
                r_summary, r_steps = research_fast
                allowed_r = [
                    st for st in r_steps
                    if st.tool not in forbidden_tools
                    and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                    and not (forbid_dangerous and st.safety == "dangerous")
                ]
                if allowed_r:
                    set_plan(
                        thinking=f"Research fast-path: single research.deep_run step ({r_summary})",
                        source="research-fast-path",
                        task_hint="research",
                        menu=[{"name": st.tool, "pinned": st.tool in _PINNED_UNIVERSAL_TOOLS, "safety": st.safety} for st in allowed_r],
                        core_context_len=0,
                        reply="",
                    )
                    return "action", r_summary, allowed_r, "deterministic", "research-fast-path", None

            if self.models is not None:
                log_agg_plan = await self._try_direct_log_aggregation_plan(goal, by_name)
                if log_agg_plan is not None:
                    a_summary, a_steps, a_backend, a_model = log_agg_plan
                    allowed_a = [
                        st for st in a_steps
                        if st.tool not in forbidden_tools
                        and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                        and not (forbid_dangerous and st.safety == "dangerous")
                    ]
                    if allowed_a:
                        set_plan(
                            thinking=f"CodeAct log/data aggregation via exec_python ({a_summary})",
                            source="codeact-aggregation-fast-path",
                            task_hint="coding",
                            menu=[{"name": st.tool, "pinned": st.tool in _PINNED_UNIVERSAL_TOOLS, "safety": st.safety} for st in allowed_a],
                            core_context_len=0,
                            reply="",
                        )
                        return "action", a_summary, allowed_a, a_backend, a_model, None

                direct_code = await self._try_direct_coding_plan(goal, by_name)
                if direct_code is not None:
                    c_summary, c_steps, c_backend, c_model = direct_code
                    allowed_c = [
                        st for st in c_steps
                        if st.tool not in forbidden_tools
                        and not any(st.tool.startswith(p) for p in forbidden_prefixes)
                        and not (forbid_dangerous and st.safety == "dangerous")
                    ]
                    if allowed_c:
                        set_plan(
                            thinking="Direct 2-turn gguf-coder pipeline",
                            source="direct-coder",
                            task_hint="coding",
                            menu=[{"name": st.tool, "pinned": False, "safety": st.safety} for st in allowed_c],
                            core_context_len=0,
                            reply="",
                        )
                        return "action", c_summary, allowed_c, c_backend, c_model, None

        menu = self.select_tool_menu(
            goal,
            forbidden_tools=forbidden_tools,
            forbidden_prefixes=forbidden_prefixes,
            forbid_dangerous=forbid_dangerous,
        )
        if progress:
            await progress("context", f"Retrieving context for {len(menu)} eligible tools")
        core_ctx = self._core_context_block(session_id)
        history_msgs = self._recent_history_messages(
            session_id, limit=4, explicit_history=resolved_history
        )
        history_text = "\n".join(f"{m['role'].upper()}: {m['content'][:220]}" for m in history_msgs[-4:])
        parallel_context = await self._gather_parallel_context(session_id, goal)
        preflight_meta = (
            parallel_context.get("preflight_timings")
            if isinstance(parallel_context.get("preflight_timings"), Mapping)
            else getattr(self, "_last_preflight_timings", None)
        ) or {}
        recalled_text = str(parallel_context.get("brain_recall") or "")
        if _ACTION_HINT_RE.search(goal) and len(recalled_text) > 600:
            recalled_text = recalled_text[:600]
        tail_ctx = self._last_run_summary_block(session_id)
        memory_context = "\n\n".join(
            part for part in (core_ctx, ("History:\n" + history_text if history_text else ""), recalled_text, tail_ctx) if part
        )

        system, prompt = self._build_planner_prompt(goal, menu, memory_context, max_steps)
        allowed_names = [str(item.get("name") or "") for item in menu if item.get("name")]
        step_item = {
            "type": "object",
            "required": ["title", "tool", "arguments"],
            "properties": {
                "title": {"type": "string"},
                "tool": (
                    {"type": "string", "enum": allowed_names}
                    if allowed_names
                    else {"type": "string"}
                ),
                "arguments": {"type": "object"},
            },
        }
        schema = {
            "type": "object",
            "required": ["intent", "goal_summary", "steps"],
            "properties": {
                "intent": (
                    {"type": "string", "enum": ["action"]}
                    if (_ACTION_HINT_RE.search(goal) and allowed_names)
                    else {"type": "string", "enum": ["action", "chat"]}
                ),
                "goal_summary": {"type": "string"},
                "reply": {"type": "string"},
                "confidence": {"type": "number"},
                "steps": {
                    "type": "array",
                    "minItems": 1 if (_ACTION_HINT_RE.search(goal) and allowed_names) else 0,
                    "maxItems": max(1, min(int(max_steps or _DEFAULT_MAX_STEPS), 12)),
                    "items": step_item,
                },
            },
        }
        plan_hint = self._choose_plan_task_hint(goal)
        set_plan(
            task_hint=plan_hint,
            menu=[
                {
                    "name": str(item.get("name") or ""),
                    "pinned": str(item.get("name") or "") in _PINNED_UNIVERSAL_TOOLS,
                    "safety": str(item.get("safety") or "safe"),
                }
                for item in menu
                if item.get("name")
            ],
            core_context_len=len(core_ctx),
            history_count=len(history_msgs),
            recalled_len=len(recalled_text),
            preflight_ms=preflight_meta.get("preflight_ms"),
            preflight_sources=preflight_meta.get("sources"),
        )
        if progress:
            await progress("planner", f"Waiting for a structured plan · {plan_hint} · 90 s deadline",
                           candidates=allowed_names, requested_backend=backend)
        generate_fn = getattr(self.models, "generate", None)
        if not callable(generate_fn):
            set_plan(thinking="", source="unavailable", reply="")
            return "chat", goal, [], None, None, "No local model backend is available"

        is_action_goal = bool(_ACTION_HINT_RE.search(goal) and allowed_names)

        async def _try_plan_call(
            call_backend: Optional[str],
            call_hint: str,
            timeout_s: float,
        ) -> tuple[str, str, list[WorklistStep], Optional[str], Optional[str], Optional[str]]:
            try:
                res = await asyncio.wait_for(
                    generate_fn(
                        prompt,
                        system=system,
                        temperature=0.0,
                        max_tokens=1536,
                        backend=call_backend,
                        json_schema=schema,
                        smart=True if call_backend is None else None,
                        task_hint=call_hint,
                    ),
                    timeout=timeout_s,
                )
            except asyncio.TimeoutError:
                return "chat", goal, [], call_backend, None, f"planner timed out after {int(timeout_s)}s ({call_hint})"
            except ModelRouterError as exc:
                return "chat", goal, [], call_backend, None, str(exc)

            b_used = res.get("backend")
            m_used = res.get("model")
            set_plan(thinking=self._extract_thinking(res), source=str(b_used or "router"))
            parsed = res.get("parsed")
            if parsed is None:
                try:
                    parsed = json.loads(str(res.get("content") or "{}"))
                except json.JSONDecodeError as exc:
                    return "chat", goal, [], b_used, m_used, f"Planner returned invalid JSON (line {exc.lineno}, column {exc.colno})"

            if not isinstance(parsed, Mapping):
                return "chat", goal, [], b_used, m_used, "Planner returned a non-object response"
            p_intent = str(parsed.get("intent") or "chat").lower()
            if p_intent not in {"chat", "action"}:
                p_intent = "chat"
            p_summary = str(parsed.get("goal_summary") or goal).strip() or goal
            set_plan(reply=str(parsed.get("reply") or "").strip() if p_intent == "chat" else "")
            raw_steps = parsed.get("steps") if isinstance(parsed.get("steps"), list) else []

            built_steps: list[WorklistStep] = []
            for raw in raw_steps[:max_steps]:
                if not isinstance(raw, Mapping):
                    continue
                tool_name = str(raw.get("tool") or "").strip().split("(", 1)[0].strip()
                if tool_name not in by_name:
                    continue
                meta = by_name[tool_name]
                args = raw.get("arguments")
                if not isinstance(args, Mapping):
                    args = {}
                if tool_name == "system.shell" and not args.get("command") and not args.get("argv"):
                    continue
                built_steps.append(
                    WorklistStep(
                        id=len(built_steps) + 1,
                        title=str(raw.get("title") or tool_name),
                        tool=tool_name,
                        arguments=dict(args),
                        safety=str(meta.get("safety") or "safe"),
                    )
                )
            if p_intent == "action" and not built_steps:
                return "chat", goal, [], b_used, m_used, "Planner returned no executable steps"
            if not built_steps:
                p_intent = "chat"
            return p_intent, p_summary, built_steps, b_used, m_used, None

        first_timeout = 90.0 if backend is None else 180.0
        intent, goal_summary, steps, backend_used, model_used, err_reason = await _try_plan_call(
            backend, plan_hint, first_timeout
        )
        if err_reason is not None and backend is None and (is_action_goal or "timed out" in err_reason):
            if progress:
                await progress("planner", "Primary planner failed/timed out; retrying with fast tool router (gguf-lfm)",
                               candidates=allowed_names, requested_backend="gguf-lfm")
            fb_intent, fb_summary, fb_steps, fb_b, fb_m, fb_err = await _try_plan_call(
                "gguf-lfm", "tool_calling", 60.0
            )
            if fb_err is None and (fb_steps or not is_action_goal):
                return fb_intent, fb_summary, fb_steps, fb_b, fb_m, None
        if err_reason is not None:
            if "timed out" in err_reason:
                set_plan(thinking="", source="timeout", reply="")
            elif "invalid" in err_reason.lower() or "non-object" in err_reason.lower() or "no executable steps" in err_reason.lower():
                set_plan(thinking="", source="planner-invalid", reply="")
            else:
                set_plan(thinking="", source="unavailable", reply="")
            return "chat", goal, [], backend_used, model_used, err_reason
        return intent, goal_summary, steps, backend_used, model_used, None

    # ── execution & repair ──────────────────────────────────────────────────

    def _is_forbidden(self, run: WorklistRun, step: WorklistStep) -> Optional[str]:
        return _part_safety_and_tools_is_forbidden(self, run, step)

    @staticmethod
    def _is_delete_step(step: WorklistStep) -> bool:
        return _part_safety_and_tools_is_delete_step(step)

    def _needs_approval(self, run: WorklistRun, step: WorklistStep) -> bool:
        return _part_safety_and_tools_needs_approval(self, run, step)

    async def _invoke_agent_tool(
        self,
        tool_name: str,
        args: Mapping[str, Any],
        *,
        run: Optional[WorklistRun] = None,
        backend: Optional[str] = None,
    ) -> dict[str, Any]:
        return await _part_safety_and_tools_invoke_agent_tool(self, tool_name, args, run=run, backend=backend)

    def _invoke_memory_tool(
        self,
        tool_name: str,
        args: Mapping[str, Any],
        *,
        run: Optional[WorklistRun] = None,
    ) -> dict[str, Any]:
        return _part_safety_and_tools_invoke_memory_tool(self, tool_name, args, run=run)

    async def _invoke_step_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        approved: bool,
        run: Optional[WorklistRun] = None,
        backend: Optional[str] = None,
    ) -> Any:
        return await _part_safety_and_tools_invoke_step_tool(self, tool_name, args, approved=approved, run=run, backend=backend)

    async def _repair_pytest_with_coder(self, run: WorklistRun, pytest_output: str) -> bool:
        return await _part_repair_helpers_repair_pytest_with_coder(self, run, pytest_output)

    async def _try_repair_step(
        self,
        run: WorklistRun,
        step: WorklistStep,
        error_text: str,
        *,
        backend: Optional[str],
    ) -> Optional[tuple[str, dict[str, Any]]]:
        return await _part_repair_helpers_try_repair_step(self, run, step, error_text, backend=backend)

    @staticmethod
    def _format_fast_answer(run: WorklistRun) -> Optional[str]:
        return format_fast_answer(run)

    def _previous_result(self, run: WorklistRun) -> Optional[str]:
        return _part_synthesis_and_verify_previous_result(self, run)

    async def _synthesize(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str],
    ) -> str:
        return await _part_synthesis_and_verify_synthesize(self, run, backend=backend)

    @staticmethod
    def _step_signature(tool_name: str, args: Mapping[str, Any]) -> str:
        return step_signature(tool_name, args)

    def _record_blackboard(self, run: WorklistRun, step: WorklistStep) -> None:
        return _part_synthesis_and_verify_record_blackboard(self, run, step)

    def _verify_step_preconditions(
        self,
        step: WorklistStep,
        by_name: Mapping[str, Mapping[str, Any]],
    ) -> Optional[str]:
        return _part_synthesis_and_verify_verify_step_preconditions(self, step, by_name)

    def _verify_step_outcome(self, step: WorklistStep, result: Any) -> Optional[str]:
        return _part_synthesis_and_verify_verify_step_outcome(self, step, result)

    def _record_shadow_comparison(self, run: WorklistRun) -> None:
        return _part_synthesis_and_verify_record_shadow_comparison(self, run)

    SUBWORKER_ROLES: dict[str, dict[str, Any]] = {
        "researcher": {
            "label": "Researcher",
            "allowed_prefixes": ("research.", "memory.", "system.file_read", "system.files", "vlm."),
            "max_steps": 6,
            "forbid_dangerous": True,
        },
        "coder": {
            "label": "Coder",
            "allowed_prefixes": ("system.file_", "system.files", "system.mkdir", "system.shell", "agent.code", "memory."),
            "max_steps": 8,
            "forbid_dangerous": False,
        },
        "sysadmin": {
            "label": "SysAdmin",
            "allowed_prefixes": ("system.", "automation.", "schedules.", "monitor.", "watcher."),
            "max_steps": 6,
            "forbid_dangerous": False,
        },
        "verifier": {
            "label": "Verifier",
            "allowed_prefixes": ("system.file_read", "system.files", "system.info", "system.processes", "automation.ui_tree", "automation.list_windows", "memory.recall"),
            "max_steps": 5,
            "forbid_dangerous": True,
        },
    }

    async def delegate_subworker(
        self,
        *,
        role: str,
        goal: str,
        session_id: str = "subworker",
        max_steps: Optional[int] = None,
        backend: Optional[str] = None,
    ) -> WorklistRun:
        return await _part_safety_and_tools_delegate_subworker(self, role=role, goal=goal, session_id=session_id, max_steps=max_steps, backend=backend)

    @staticmethod
    def _explicit_paths(goal: str) -> list[Path]:
        return explicit_paths(goal)

    def _prepare_step_args(self, run: WorklistRun, step: WorklistStep) -> None:
        return _part_step_preparation_prepare_step_args(self, run, step)

    def _compact_execution_window(self, run: WorklistRun) -> str:
        return _part_step_preparation_compact_execution_window(self, run)

    @staticmethod
    def _inspection_only_close(run: WorklistRun) -> bool:
        return inspection_only_close(run)

    @staticmethod
    def _needs_observation(run: WorklistRun) -> bool:
        return needs_observation(run)

    @staticmethod
    def _requested_tests_incomplete(run: WorklistRun) -> bool:
        return requested_tests_incomplete(run)

    @staticmethod
    def _pytest_step_passed(step: WorklistStep) -> bool:
        return pytest_step_passed(step)

    def _unverified_action_only_observation(self, run: WorklistRun) -> bool:
        return _part_step_preparation_unverified_action_only_observation(self, run)

    def _missing_coding_verification(self, run: WorklistRun) -> bool:
        return _part_step_preparation_missing_coding_verification(self, run)

    def _verified_coding_answer(self, run: WorklistRun) -> str:
        return _part_step_preparation_verified_coding_answer(self, run)

    @staticmethod
    def _requested_output_files(goal: str) -> list[str]:
        return requested_output_files(goal)

    @classmethod
    def _missing_requested_output_files(cls, run: WorklistRun) -> list[str]:
        return _part_step_preparation_missing_requested_output_files(cls, run)

    async def _maybe_plan_followup(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str],
    ) -> list[WorklistStep]:
        return await _part_followup_planner_maybe_plan_followup(self, run, backend=backend)

    def _timeout_for_step(self, tool_name: str) -> float:
        if tool_name in {"vlm.describe", "vlm.ocr"}:
            return max(self.step_timeout_seconds, 180.0)
        if (
            tool_name.startswith(("research.", "forge.", "vlm.", "omniparser."))
            or tool_name == "agent.collaborate"
        ):
            return max(self.step_timeout_seconds, 240.0)
        return self.step_timeout_seconds

    async def _invoke_step_with_timeout(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        approved: bool,
        run: Optional[WorklistRun] = None,
        backend: Optional[str] = None,
    ) -> Any:
        timeout = self._timeout_for_step(tool_name)
        return await asyncio.wait_for(
            self._invoke_step_tool(tool_name, args, approved=approved, run=run, backend=backend),
            timeout=timeout,
        )

    async def _execute_run(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str] = None,
        persist_memory: bool = True,
    ) -> WorklistRun:
        if run.status == "cancelled":
            return run
        active = self._active_runs.get(run.run_id)
        if active is not None:
            # A second resume must never dispatch the same side effects twice.
            return run
        task = asyncio.create_task(self._execute_steps(run, backend=backend, persist_memory=persist_memory))
        self._active_runs[run.run_id] = task
        try:
            return await task
        except asyncio.CancelledError:
            if run.status == "cancelled":
                return run
            await self.cancel(run.run_id, persist_memory=persist_memory)
            raise
        finally:
            self._active_runs.pop(run.run_id, None)

    async def _pause_at_checkpoint(self, run: WorklistRun) -> WorklistRun:
        run.pause_requested = False
        run.status = "paused"
        run.pending_step_id = None
        run.final_answer = "Work list paused at a step boundary; resume to continue."
        run.replied_at = datetime.now(timezone.utc).isoformat()
        self._save_run(run)
        await self._emit("agent.paused", run.to_dict())
        return run

    async def _execute_steps(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str],
        persist_memory: bool,
    ) -> WorklistRun:
        run.status = "running"
        run.pending_step_id = None

        if (
            not run.steps
            and self._missing_requested_output_files(run)
        ):
            extra_steps = await self._maybe_plan_followup(run, backend=backend)
            if extra_steps:
                run.steps.extend(extra_steps)
                self._record_trace(
                    run,
                    "replan",
                    added_steps=len(extra_steps),
                    tools=[step.tool for step in extra_steps],
                    reason="requested outputs missing from initial plan",
                )
                self._save_run(run)

        idx = 0
        while idx < len(run.steps):
            if run.status == "cancelled":
                return run
            if run.pause_requested:
                return await self._pause_at_checkpoint(run)

            step = run.steps[idx]
            idx += 1
            if step.status == "done":
                continue

            forbidden = self._is_forbidden(run, step)
            if forbidden:
                step.status = "failed"
                step.error = forbidden
                run.errors.append(forbidden)
                await self._emit(
                    "agent.step_done",
                    {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
                )
                continue

            if self._needs_approval(run, step):
                step.status = "awaiting_approval"
                run.status = "awaiting_approval"
                run.pending_step_id = step.id
                run.replied_at = datetime.now(timezone.utc).isoformat()
                self._record_trace(run, "awaiting_approval", step_id=step.id, tool=step.tool, title=step.title)
                await self._emit(
                    "agent.awaiting_approval",
                    {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
                )
                self._save_run(run)
                return run

            step.status = "running"
            self._record_trace(
                run,
                "step_start",
                step_id=step.id,
                tool=step.tool,
                title=step.title,
                arguments=step.arguments,
            )
            await self._emit(
                "agent.step_start",
                {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
            )
            t0 = time.perf_counter()
            explicitly_approved = (
                step.id in run._approved_step_ids
                or (run.delete_only_approval and not self._is_delete_step(step))
                or (step.safety == "caution" and run.auto_approve_caution)
                or (step.safety == "dangerous" and run.approved_dangerous)
            )

            try:
                self._prepare_step_args(run, step)
                catalog = (
                    self._tier0_catalog_cache
                    if self._is_tier0_reflex_run(run)
                    else self.catalog()
                )
                catalog_by_name = {item["name"]: item for item in catalog}
                for core_name, core_safety in (
                    ("system.file_write", "caution"),
                    ("system.shell", "dangerous"),
                ):
                    if core_name not in catalog_by_name:
                        catalog_by_name[core_name] = {
                            "name": core_name,
                            "description": core_name,
                            "category": "system",
                            "safety": core_safety,
                            "parameters": {},
                        }
                pre_err = self._verify_step_preconditions(
                    step,
                    catalog_by_name,
                )
                if pre_err:
                    result = {"ok": False, "reason": pre_err}
                    failure = pre_err
                else:
                    if step.tool in {"system.file_write", "system.file_patch", "system.file_copy", "system.file_move"}:
                        snap_target = str((step.arguments or {}).get("path") or (step.arguments or {}).get("dst") or "").strip()
                        if snap_target:
                            if self.undo_journal.snapshot_file(run.run_id, snap_target) is None:
                                raise RuntimeError(f"Unable to snapshot file before editing: {snap_target}")
                            snapshot_for_undo(
                                snap_target,
                                run_id=run.run_id,
                                undo_dir=self.checkpoint_dir / "undo",
                                **({"full_pc_access": True} if getattr(self, "full_pc_access", False) else {}),
                            )
                    if (
                        step.tool in _IMAGE_TOOL_NAMES
                        and not _is_valid_image_b64((step.arguments or {}).get("image_b64"))
                        and not str((step.arguments or {}).get("path") or (step.arguments or {}).get("image_path") or "").strip()
                        and any(
                            prev.id < step.id and prev.status == "failed" and "screenshot" in prev.tool
                            for prev in run.steps
                        )
                    ):
                        raise RuntimeError("No image available because screenshot capture failed")
                    result = await self._invoke_step_with_timeout(
                        step.tool, step.arguments, approved=explicitly_approved, run=run, backend=backend
                    )
                    failure = self._verify_step_outcome(step, result)
                # If plugin requires approval dynamically despite tool safety tag
                if (
                    isinstance(result, Mapping)
                    and result.get("decision") == "approval_required"
                    and not explicitly_approved
                ):
                    step.status = "awaiting_approval"
                    run.status = "awaiting_approval"
                    run.pending_step_id = step.id
                    run.replied_at = datetime.now(timezone.utc).isoformat()
                    step.duration_ms = (time.perf_counter() - t0) * 1000.0
                    self._save_run(run)
                    return run
            except Exception as exc:  # noqa: BLE001
                result = None
                failure = (
                    f"TimeoutError: step exceeded {self._timeout_for_step(step.tool)}s"
                    if isinstance(exc, asyncio.TimeoutError) else f"{type(exc).__name__}: {exc}"
                )

            step.result = result
            step.error = failure or None
            step.status = "failed" if failure else "done"
            if failure and step.tool == "system.shell" and "pytest" in str(step.arguments) and run.status != "cancelled":
                repairs_done = int(run.blackboard.get("coder_pytest_repairs") or 0)
                if repairs_done < 2 and self.models is not None:
                    run.blackboard["coder_pytest_repairs"] = repairs_done + 1
                    pytest_out = ""
                    if isinstance(result, Mapping):
                        pytest_out = f"{result.get('stdout', '')}\n{result.get('stderr', '')}".strip()
                    if await self._repair_pytest_with_coder(run, pytest_out or str(failure)):
                        step.status, step.result, step.error = "pending", None, None
                        idx -= 1
                        continue
            # This probe owns its bounded retry policy. Preserve explicit provider choices.
            if failure and not _software_request(run.goal) and step.tool not in {"system.download_speed", "system.close_app"} and not step.repair_attempted and run.status != "cancelled":
                step.repair_attempted = True
                repaired = await self._try_repair_step(run, step, failure, backend=backend)
                if repaired is not None:
                    new_tool, new_args = repaired
                    meta = next((item for item in self.catalog() if item["name"] == new_tool), None)
                    if meta is not None:
                        step.duration_ms = (time.perf_counter() - t0) * 1000.0
                        self._record_execution_audit(run, step)
                        original = step.tool
                        run._approved_step_ids.discard(step.id)
                        step.tool = new_tool
                        step.arguments = dict(new_args)
                        step.arguments.pop("approved", None)
                        step.safety = str(meta.get("safety") or "dangerous")
                        step.title = f"Retry {new_tool}"
                        step.status, step.result, step.error = "pending", None, None
                        details = dict(step_id=step.id, from_tool=original, to_tool=new_tool, reason=str(failure)[:240])
                        self._record_trace(run, "step_repair", **details, arguments=step.arguments)
                        await self._emit("agent.step_repair", {
                            "run_id": run.run_id, "session_id": run.session_id, **details,
                        })
                        # Re-enter all channel, approval, snapshot and precondition checks.
                        idx -= 1
                        continue
            if failure:
                run.errors.append(f"Step {step.id} ({step.tool}): {failure}")
            elif step.diagnosis_id and getattr(self, "critic", None) is not None:
                self.critic.mark_recovered(step.diagnosis_id)
                try:
                    from .self_evolution import WikiSkillLedger  # noqa: PLC0415

                    WikiSkillLedger().record_lesson(
                        step.tool,
                        f"Recovered diagnosis #{step.diagnosis_id}",
                        f"Succeeded with {step.tool} {json.dumps(step.arguments, default=str)[:200]}",
                        source_run_id=run.run_id,
                    )
                except Exception:  # noqa: BLE001
                    pass
                step.diagnosis_id = 0
            self._record_blackboard(run, step)
            step.duration_ms = (time.perf_counter() - t0) * 1000.0
            self._record_execution_audit(run, step)
            critic = getattr(self, "critic", None)
            bio = getattr(self, "biomimetic", None)
            if step.status == "failed" and step.error:
                diag = (
                    critic.diagnose_symbolic(run_id=run.run_id, tool=step.tool, error=step.error, arguments=step.arguments)
                    if critic is not None
                    else None
                )
                if bio is not None:
                    try:
                        exp = bio.retain(
                            f"Failed {step.tool}: {step.error[:200]}",
                            network="experience",
                            entity=step.tool,
                            session_id=run.session_id,
                            importance=0.72,
                            bypass_gate=True,
                        )
                        if diag and exp.get("node_id"):
                            op = bio.retain(
                                f"[{diag['failure_class']}] {diag['recommendation']}",
                                network="opinion",
                                entity=step.tool,
                                slot=diag["failure_class"],
                                confidence=0.82,
                                importance=0.8,
                                session_id="__global__",
                            )
                            if op.get("node_id"):
                                bio.link(int(exp["node_id"]), int(op["node_id"]), "causes", note=diag["failure_class"])
                    except Exception:  # noqa: BLE001
                        pass
            elif step.status == "done" and bio is not None and any(
                f.get("tool") == step.tool for f in (run.blackboard.get("failed_approaches") or [])
            ):
                try:
                    bio.retain(
                        f"Recovered via {step.tool} for goal: {run.goal[:120]}",
                        network="observation",
                        entity=step.tool,
                        slot="recovery",
                        confidence=0.88,
                        importance=0.85,
                        session_id="__global__",
                    )
                except Exception:  # noqa: BLE001
                    pass
            if self.memory is not None and hasattr(self.memory, "record_reflexion"):
                if step.status == "failed" and step.error:
                    self.memory.record_reflexion(
                        run.run_id,
                        run.goal,
                        step.tool,
                        step.error,
                        f"Avoid {step.tool} with {json.dumps(step.arguments, default=str)[:120]}: {step.error[:160]}",
                        session_id=run.session_id,
                    )
                elif step.status == "done" and any(
                    f.get("tool") == step.tool for f in (run.blackboard.get("failed_approaches") or [])
                ):
                    self.memory.record_reflexion(
                        run.run_id,
                        run.goal,
                        step.tool,
                        "repaired",
                        f"Recovered via {step.tool} with {json.dumps(step.arguments, default=str)[:140]}",
                        session_id=run.session_id,
                    )
            self._record_trace(
                run,
                "step_done" if step.status == "done" else "step_failed",
                step_id=step.id,
                tool=step.tool,
                duration_ms=round(step.duration_ms, 1),
                error=step.error,
            )
            await self._emit(
                "agent.step_done",
                {"run_id": run.run_id, "session_id": run.session_id, "step": step.to_dict()},
            )

            if run.pause_requested:
                return await self._pause_at_checkpoint(run)

            if idx == len(run.steps):
                done_now = sum(1 for s in run.steps if s.status == "done")
                last_prog = getattr(run, "_last_done_count", -1)
                if done_now <= last_prog:
                    run._stalled_replans += 1
                else:
                    run._stalled_replans = 0
                    run._last_done_count = done_now  # type: ignore[attr-defined]
                if run._stalled_replans < 3:
                    extra_steps = await self._maybe_plan_followup(run, backend=backend)
                    if extra_steps:
                        run.steps.extend(extra_steps)
                        self._record_trace(
                            run,
                            "replan",
                            added_steps=len(extra_steps),
                            tools=[s.tool for s in extra_steps],
                        )
                        await self._emit(
                            "agent.replan",
                            {
                                "run_id": run.run_id,
                                "session_id": run.session_id,
                                "added_steps": len(extra_steps),
                                "tools": [s.tool for s in extra_steps],
                            },
                        )
                        if not self._is_tier0_reflex_run(run):
                            self._save_run(run)
                        await self._emit("agent.plan", run.to_dict())

        if run.pause_requested:
            return await self._pause_at_checkpoint(run)

        phase = "Composing the chat reply" if not run.steps else "Checking tool evidence against the request"
        self._record_trace(run, "synthesizing", backend=backend or run.backend_used, detail=phase)
        await self._emit("agent.progress", {"run_id": run.run_id, "session_id": run.session_id,
                                           **run.trace[-1]})
        inspected_only = self._inspection_only_close(run)
        missing_outputs = self._missing_requested_output_files(run)
        missing_action_evidence = self._unverified_action_only_observation(run)
        missing_coding_verification = self._missing_coding_verification(run)
        missing_test_evidence = self._requested_tests_incomplete(run)
        incomplete = (
            inspected_only
            or self._needs_observation(run)
            or bool(missing_outputs)
            or missing_action_evidence
            or missing_coding_verification
            or missing_test_evidence
        )
        verified_coding_answer = self._verified_coding_answer(run)
        software = _software_request(run.goal)
        if software:
            step = run.steps[0] if run.steps else None
            result = step.result if step and step.status == "done" and step.tool == "system.apps_installed" else None
            name = software["name"]
            verified = isinstance(result, Mapping) and result.get("available") is True and isinstance(result.get("apps"), list)
            match = next((a for a in result["apps"] if a["name"].casefold() == name.casefold()), None) if verified else None
            if match:
                observation = f"{match['name']} {match.get('version', '')}".strip() + " is registered as installed."
            elif verified:
                observation = f"No exact match for {name} in the installed application inventory."
            else:
                observation = f"I could not verify whether {name} is installed."
            incomplete = bool(software["remove"]) or not verified
            run.final_answer = observation
            if software["remove"]:
                run.final_answer += " No uninstall was performed. Only a read-only check ran." if verified else " No uninstall was performed."
            if incomplete:
                run.errors.append(run.final_answer)
        elif inspected_only:
            run.final_answer = "I checked the running applications. I could not verify that the requested application closed."
            run.errors.append(run.final_answer)
        elif missing_outputs:
            run.final_answer = (
                "I could not verify the requested output file(s): "
                + ", ".join(missing_outputs)
                + "."
            )
            run.errors.append(run.final_answer)
        elif missing_action_evidence:
            run.final_answer = (
                "Only observation steps completed. I could not verify that the requested action was carried out."
            )
            run.errors.append(run.final_answer)
        elif missing_test_evidence:
            run.final_answer = "I could not verify that all requested pytest tests passed."
            run.errors.append(run.final_answer)
        elif missing_coding_verification:
            run.final_answer = (
                "I could not verify the coding repair: the source edit or passing test rerun is missing."
            )
            run.errors.append(run.final_answer)
        elif incomplete:
            run.final_answer = "The target opened, but I could not verify the requested result."
            run.errors.append(run.final_answer)
        elif verified_coding_answer:
            run.final_answer = verified_coding_answer
        else:
            run.final_answer = await self._synthesize(run, backend=backend)
        run.replied_at = datetime.now(timezone.utc).isoformat()
        run.status = (
            "failed"
            if incomplete
            or (run.degraded_reason and not run.steps)
            or (run.steps and all(s.status == "failed" for s in run.steps))
            else "completed"
        )
        self._record_shadow_comparison(run)
        self._record_trace(
            run,
            "done",
            status=run.status,
            backend=run.backend_used,
            model=run.model_used,
            steps_done=sum(1 for s in run.steps if s.status == "done"),
            steps_failed=sum(1 for s in run.steps if s.status == "failed"),
        )
        done_steps = [s for s in run.steps if s.status == "done"]
        dedup_chain: list[str] = []
        for s in done_steps:
            if not dedup_chain or dedup_chain[-1] != s.tool:
                dedup_chain.append(s.tool)
        if (
            run.status == "completed"
            and len(dedup_chain) >= 2
            and len(set(dedup_chain)) >= 2
            and self.memory is not None
            and hasattr(self.memory, "record_procedure")
        ):
            from .skill_loop import _slugify as _clean_skill_slug

            proc_name = _clean_skill_slug(run.goal) or f"run_{run.run_id}"
            self.memory.record_procedure(
                proc_name,
                run.goal[:200],
                f"{run.goal_summary}: {' -> '.join(dedup_chain)}",
                tool_chain=dedup_chain,
                session_id=run.session_id,
            )
            # Hermes-style progressive-disclosure skill crystallization
            sl = getattr(self, "skill_loop", None)
            if sl is not None:
                try:
                    sl.crystallize(
                        proc_name,
                        f"{run.goal_summary[:180]} ({' -> '.join(dedup_chain[:6])})",
                        instructions=f"Goal example: {run.goal[:240]}",
                        tool_chain=dedup_chain,
                    )
                    sr = getattr(self, "semantic_router", None)
                    if sr is not None:
                        sl.sync_into_router(sr, min_uses=1)
                except Exception:  # noqa: BLE001
                    pass
        is_tier0_reflex = (
            run.backend_used == "deterministic"
            and len(run.steps) == 1
            and run.steps[0].tool in {
                "system.time", "system.volume_set", "system.mute",
                "system.power", "system.disks", "system.lock", "automation.screenshot",
            }
        )
        if persist_memory and not is_tier0_reflex:
            self._remember_run(run)
        if run.status == "completed":
            bio = getattr(self, "biomimetic", None)
            if bio is not None:
                for nid in list(getattr(self, "_last_recalled_bio_ids", None) or []):
                    try:
                        bio.reinforce(int(nid))
                    except Exception:  # noqa: BLE001
                        pass
            self._last_recalled_bio_ids = []
        await self._emit("agent.done", run.to_dict())
        if not self._is_tier0_reflex_run(run):
            self._save_run(run)
        return run

    # ── public entrypoints ──────────────────────────────────────────────────

    async def _react_fallback_run(
        self,
        run: WorklistRun,
        *,
        backend: Optional[str] = None,
        persist_memory: bool = True,
        max_turns: int = 5,
    ) -> WorklistRun:
        return await _part_react_fallback_react_fallback_run(self, run, backend=backend, persist_memory=persist_memory, max_turns=max_turns)

    async def run(
        self,
        goal: str,
        *,
        session_id: str = "default",
        backend: Optional[str] = None,
        auto_approve_caution: bool = False,
        approved_dangerous: bool = False,
        delete_only_approval: Optional[bool] = None,
        max_steps: int = _DEFAULT_MAX_STEPS,
        persist_memory: bool = True,
        forbidden_tools: Sequence[str] = (),
        forbidden_prefixes: Sequence[str] = (),
        forbid_dangerous: bool = False,
        history: Optional[Sequence[Mapping[str, Any]]] = None,
    ) -> WorklistRun:
        """Plan a work list for `goal` and execute steps until done or approval needed."""
        sent_at = datetime.now(timezone.utc).isoformat()
        run_id = uuid.uuid4().hex[:12]
        limit_steps = max(1, min(int(max_steps or _DEFAULT_MAX_STEPS), _MAX_ALLOWED_STEPS))
        rolling_replans = max(12, min(limit_steps, 64))
        delete_only_value = (
            self.delete_only_approval if delete_only_approval is None else bool(delete_only_approval)
        )
        t_plan = time.perf_counter()
        early_tier0 = (
            self._try_early_tier0_reflex(
                goal,
                forbidden_tools=forbidden_tools,
                forbidden_prefixes=forbidden_prefixes,
                forbid_dangerous=forbid_dangerous,
            )
            if backend is None
            else None
        )
        if early_tier0 is None:
            self._sync_dynamic_catalog()
        dynamic = getattr(self, "dynamic", None)
        run_ctx: Optional[RunContext] = None
        public_trace = None
        if dynamic is not None and early_tier0 is None:
            try:
                channel = "whatsapp" if str(session_id).startswith("whatsapp:") else "console"
                run_ctx = dynamic.new_context(
                    run_id=run_id,
                    session_id=session_id,
                    channel=channel,
                    max_steps=limit_steps,
                    max_replans=rolling_replans,
                    forbidden_tools=forbidden_tools,
                    forbidden_prefixes=forbidden_prefixes,
                    forbid_dangerous=forbid_dangerous,
                    auto_approve_caution=auto_approve_caution,
                    approved_dangerous=approved_dangerous,
                    delete_only_approval=delete_only_value,
                )
                public_trace = dynamic.new_trace(
                    run_id=run_id,
                    session_id=session_id,
                    message_id=run_ctx.source_message_id,
                )
                self._public_traces[run_id] = public_trace
                ev = public_trace.publish(
                    "received",
                    f"Received request via {channel}",
                    goal=str(goal or "")[:200],
                    received_at=sent_at,
                )
                await self._emit("agent.public_event", ev.to_dict())
            except Exception as exc:  # noqa: BLE001
                logger.debug("dynamic context setup failed: %s", exc)
                run_ctx = None
        if (
            dynamic is not None
            and early_tier0 is None
            and dynamic.settings.conversation_mode != "off"
        ):
            try:
                workspace = dynamic.workspace(
                    run_ctx.principal_id if run_ctx is not None else "owner",
                    session_id,
                )
                workspace.record_user_turn(goal)
                if is_correction_turn(goal):
                    apply_workspace_correction(workspace, goal)
                dynamic.save_workspace(workspace)
            except Exception as exc:  # noqa: BLE001
                logger.debug("conversation workspace setup failed: %s", exc)
        if early_tier0 is None:
            await self._emit(
                "agent.received",
                {
                    "run_id": run_id,
                    "session_id": session_id,
                    "goal": goal[:400],
                    "requested_backend": backend,
                    "sent_at": sent_at,
                },
            )
        planning_events = [{"stage": "received", "ts": sent_at, "goal": goal[:400]}]
        _public_stage_map = {"routing": "understanding", "context": "resolving", "planner": "planning"}

        async def progress(stage, detail, **extra):
            if early_tier0 is not None:
                return
            entry = {"stage": stage, "detail": detail, "ts": datetime.now(timezone.utc).isoformat(), **extra}
            planning_events.append(entry)
            await self._emit("agent.progress", {"run_id": run_id, "session_id": session_id, **entry})
            mapped = _public_stage_map.get(str(stage))
            if public_trace is not None and mapped:
                try:
                    pub = public_trace.publish(mapped, str(detail), stage_detail=str(stage), **{
                        k: v for k, v in extra.items() if k in {"candidates", "requested_backend"}
                    })
                    await self._emit("agent.public_event", pub.to_dict())
                except Exception:  # noqa: BLE001
                    pass

        await progress("routing", "Checking request type, available tools and channel permissions")
        self._last_plan_thinking = ""
        self._last_plan_source = ""
        self._last_plan_reply = ""
        self._last_plan_task_hint = ""
        self._last_plan_menu = []
        self._last_core_context_len = 0
        self._last_history_count = 0
        self._last_recalled_len = 0
        plan_state: dict[str, Any] = {}
        if early_tier0 is not None:
            goal_summary, steps = early_tier0
            intent = "action"
            backend_used = "deterministic"
            model_used = "fast-path"
            degraded = None
            plan_state.update(
                {
                    "resolved_history": list(history or []),
                    "thinking": "0 ms deterministic Tier-0 fast-path matched before session/memory setup",
                    "source": "fast-path",
                    "task_hint": "deterministic",
                    "menu": [
                        {
                            "name": step.tool,
                            "pinned": step.tool in _PINNED_UNIVERSAL_TOOLS,
                            "safety": step.safety,
                        }
                        for step in steps
                    ],
                    "core_context_len": 0,
                    "reply": "",
                }
            )
        else:
            intent, goal_summary, steps, backend_used, model_used, degraded = await self._plan(
                progress=progress,
                goal=goal,
                session_id=session_id,
                backend=backend,
                max_steps=limit_steps,
                history=history,
                forbidden_tools=forbidden_tools,
                forbidden_prefixes=forbidden_prefixes,
                forbid_dangerous=forbid_dangerous,
                state=plan_state,
            )
        resolved_history = plan_state.get("resolved_history")
        if resolved_history is None:
            if history or not self._is_tier0_reflex_plan(backend_used, steps):
                resolved_history = self._recent_history_messages(
                    session_id, limit=6, explicit_history=history
                )
            else:
                resolved_history = []
        resolved_history = list(resolved_history)
        plan_ms = round((time.perf_counter() - t_plan) * 1000.0, 1)
        plan_thinking = str(plan_state.get("thinking", getattr(self, "_last_plan_thinking", "")) or "")
        plan_direct_reply = str(plan_state.get("reply", getattr(self, "_last_plan_reply", "")) or "").strip()
        plan_source = str(plan_state.get("source", getattr(self, "_last_plan_source", "")) or "router")
        plan_task_hint = str(plan_state.get("task_hint", getattr(self, "_last_plan_task_hint", "")) or "")
        plan_menu = list(plan_state.get("menu", getattr(self, "_last_plan_menu", [])) or [])
        plan_core_ctx_len = int(plan_state.get("core_context_len", getattr(self, "_last_core_context_len", 0)) or 0)
        plan_history_count = int(plan_state.get("history_count", getattr(self, "_last_history_count", 0)) or 0)
        plan_recalled_len = int(plan_state.get("recalled_len", getattr(self, "_last_recalled_len", 0)) or 0)
        steps = list(steps or [])
        run = WorklistRun(
            run_id=run_id,
            session_id=session_id,
            goal=goal,
            intent=intent,
            goal_summary=goal_summary,
            steps=steps,
            backend_used=backend_used,
            model_used=model_used,
            thinking=plan_thinking,
            available=degraded is None,
            degraded_reason=degraded,
            auto_approve_caution=bool(auto_approve_caution),
            approved_dangerous=bool(approved_dangerous),
            delete_only_approval=delete_only_value,
            forbidden_tools=tuple(forbidden_tools),
            forbidden_prefixes=tuple(forbidden_prefixes),
            forbid_dangerous=bool(forbid_dangerous),
            max_steps_limit=limit_steps,
            max_replans=rolling_replans,
            sent_at=sent_at,
            history=resolved_history,
            run_context=run_ctx.model_dump(mode="json") if run_ctx is not None else {},
        )
        if plan_direct_reply and intent == "chat" and not steps:
            run.blackboard["direct_reply"] = plan_direct_reply
        run.blackboard["xray"] = {
            "plan_ms": plan_ms,
            "plan_source": plan_source,
            "task_hint": plan_task_hint,
            "tool_menu": plan_menu,
            "core_context_chars": plan_core_ctx_len,
            "history_turns": plan_history_count,
            "recalled_chars": plan_recalled_len,
            "single_pass_reply": bool(plan_direct_reply and intent == "chat" and not steps),
        }
        # D07 shadow intent extraction/comparison (never invokes a second plan or model call).
        if dynamic is not None and early_tier0 is None and dynamic.settings.intent_mode != "off":
            try:
                permitted = [
                    str(item.get("name"))
                    for item in self.catalog()
                    if item.get("name")
                    and self._is_tool_permitted(
                        item,
                        forbidden_tools=forbidden_tools,
                        forbidden_prefixes=forbidden_prefixes,
                        forbid_dangerous=forbid_dangerous,
                    )
                ]
                extraction = dynamic.extract_shadow(
                    goal,
                    eligible=permitted,
                    forbidden=list(forbidden_tools),
                    forbid_dangerous=forbid_dangerous,
                )
                comparison = dynamic.intent_router.compare_with_legacy(
                    extraction,
                    legacy_intent=intent,
                    legacy_steps=steps,
                    legacy_source=plan_source,
                )
                run.intent_shadow = {
                    "extraction": extraction.to_dict(),
                    "comparison": comparison,
                }
            except Exception as exc:  # noqa: BLE001
                logger.debug("shadow intent extraction failed: %s", exc)
        # D02/D04 server-attested strict goals for the core families.
        goals: list[GoalSpec] = []
        if dynamic is not None and early_tier0 is None:
            try:
                goals = self._derive_goals_for_run(goal, steps)
                if run_ctx is not None and goals and dynamic.settings.conversation_mode != "off":
                    workspace = dynamic.workspace(run_ctx.principal_id, session_id)
                    goals, ref_questions = resolve_goal_references(goals, workspace)
                    if ref_questions:
                        workspace.record_unresolved_question(ref_questions[0])
                    workspace.set_active_goals(goals)
                    dynamic.save_workspace(workspace)
                if goals and dynamic.settings.planner_mode == "assist":
                    steps = self._apply_planner_assist(
                        goal,
                        steps,
                        goals,
                        forbidden_tools=forbidden_tools,
                        forbidden_prefixes=forbidden_prefixes,
                        forbid_dangerous=forbid_dangerous,
                    )
                    run.steps = steps
                run.goals = [g.model_dump(mode="json") for g in goals]
            except Exception as exc:  # noqa: BLE001
                logger.debug("goal derivation failed: %s", exc)
        run.trace.extend(planning_events)
        if public_trace is not None:
            try:
                try:
                    summary = goal_summary_for_trace(goals) if goals else str(goal_summary or goal)[:200]
                    if summary and not any(
                        str(e.get("stage")) == "understanding" for e in public_trace.to_dicts()
                    ):
                        public_trace.publish("understanding", f"Requested outcome: {summary}")
                    tools_planned = [s.tool for s in run.steps]
                    detail = (
                        f"Planned {len(tools_planned)} step(s): {', '.join(tools_planned[:6])}"
                        if tools_planned
                        else f"Intent {intent}: no tool steps required"
                    )
                    public_trace.publish(
                        "planning",
                        detail,
                        intent=intent,
                        plan_source=plan_source,
                        step_count=len(tools_planned),
                        tools=tools_planned[:10],
                        catalog_revision=str(getattr(dynamic.registry, "revision", "") if dynamic is not None else ""),
                    )
                except Exception:  # noqa: BLE001
                    pass
                run.public_events = public_trace.to_dicts()[-200:]
            except Exception:  # noqa: BLE001
                pass
        self._record_trace(
            run,
            "planned",
            intent=intent,
            goal_summary=goal_summary[:300],
            backend=backend_used,
            model=model_used,
            plan_ms=plan_ms,
            step_count=len(steps),
            thinking=plan_thinking[:600] if plan_thinking else "",
        )
        await self._emit(
            "agent.thinking",
            {
                "run_id": run.run_id,
                "session_id": run.session_id,
                "intent": intent,
                "goal_summary": goal_summary[:300],
                "backend": backend_used,
                "model": model_used,
                "plan_ms": plan_ms,
                "step_count": len(steps),
                "thinking": plan_thinking[:800],
            },
        )
        self._save_run(run)
        await self._emit("agent.plan", run.to_dict())
        if (
            not run.steps
            and early_tier0 is None
            and self.models is not None
            and _ACTION_HINT_RE.search(goal)
            and not str((run.blackboard or {}).get("direct_reply") or "").strip()
            and plan_source not in {
                "clarification",
                "tier3-chat",
                "last-run-followup",
                "chat-shortcut",
                "conversation",
                "policy",
                "software-inventory",
                "unavailable",
            }
            and degraded not in {"model router unavailable", "No local model backend is available"}
        ):
            return await self._react_fallback_run(run, backend=backend, persist_memory=persist_memory)
        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    async def resume(
        self,
        run_id: str,
        *,
        backend: Optional[str] = None,
        persist_memory: bool = True,
    ) -> WorklistRun:
        """Resume a persisted or paused work-list run cleanly from its last checkpoint."""
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status == "cancelled":
            raise RunNotResumableError(
                f"run {run_id} was cancelled and is terminal; start a new run instead"
            )
        if run.status == "awaiting_approval":
            return run
        if all(s.status == "done" for s in run.steps) and run.status == "completed":
            return run
        run.pause_requested = False
        if run.status == "paused":
            run.final_answer = ""
        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    async def pause(self, run_id: str) -> WorklistRun:
        """Request a resumable pause at the next completed step boundary."""
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status in {"completed", "failed", "cancelled"}:
            return run
        if run.status in {"awaiting_approval", "paused"}:
            return run

        run.pause_requested = True
        self._save_run(run)
        active = self._active_runs.get(run_id)
        if active is None or active.done():
            return await self._pause_at_checkpoint(run)

        await self._emit("agent.pause_requested", run.to_dict())
        return run

    async def approve(
        self,
        run_id: str,
        *,
        approved: bool,
        backend: Optional[str] = None,
        persist_memory: bool = True,
    ) -> WorklistRun:
        """Approve or deny the pending step of an `awaiting_approval` work list."""
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status != "awaiting_approval" or run.pending_step_id is None:
            return run

        pending_id = run.pending_step_id
        for step in run.steps:
            if step.id == pending_id:
                if approved:
                    run._approved_step_ids.add(pending_id)
                    step.status = "pending"
                else:
                    step.status = "skipped"
                    step.error = "denied by user"
                    run.errors.append(f"Step {step.id} ({step.tool}): denied by user")
                break

        if not approved:
            # Skip remaining pending steps after a denial unless user resumes
            for step in run.steps:
                if step.status == "pending":
                    step.status = "skipped"
            run.pending_step_id = None
            run.status = "cancelled"
            run.final_answer = await self._synthesize(run, backend=backend)
            run.replied_at = datetime.now(timezone.utc).isoformat()
            if persist_memory:
                self._remember_run(run)
            if not self._is_tier0_reflex_run(run):
                self._save_run(run)
            await self._emit("agent.done", run.to_dict())
            return run

        return await self._execute_run(run, backend=backend, persist_memory=persist_memory)

    async def cancel(
        self,
        run_id: str,
        *,
        persist_memory: bool = True,
    ) -> WorklistRun:
        """Cancel a running or awaiting-approval work list cleanly."""
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status in {"completed", "cancelled", "failed"}:
            return run
        run.pause_requested = False
        active = self._active_runs.get(run_id)
        if active is not None and not active.done() and active is not asyncio.current_task():
            active.cancel()
        for step in run.steps:
            if step.status in {"pending", "awaiting_approval", "running"}:
                step.status = "skipped"
                step.error = "cancelled"
        run.pending_step_id = None
        run.status = "cancelled"
        run.replied_at = datetime.now(timezone.utc).isoformat()
        if not run.final_answer:
            run.final_answer = "Work list cancelled by user."
        is_tier0_reflex = (
            run.backend_used == "deterministic"
            and len(run.steps) == 1
            and run.steps[0].tool in {
                "system.time", "system.volume_set", "system.mute",
                "system.power", "system.disks", "system.lock", "automation.screenshot",
            }
        )
        if persist_memory and not is_tier0_reflex:
            self._remember_run(run)
        self._save_run(run)
        await self._emit("agent.done", run.to_dict())
        return run

    async def cancel_all(self, *, persist_memory: bool = True) -> dict[str, Any]:
        """Global kill switch: cancel every planned, running, or awaiting-approval run."""
        cancelled_ids: list[str] = []
        for rid, run in list(self._runs.items()):
            if run.status in {"planned", "running", "awaiting_approval"}:
                await self.cancel(rid, persist_memory=persist_memory)
                cancelled_ids.append(rid)
        await self._emit("agent.kill_all", {"cancelled": cancelled_ids})
        return {"ok": True, "cancelled_count": len(cancelled_ids), "cancelled_run_ids": cancelled_ids}
