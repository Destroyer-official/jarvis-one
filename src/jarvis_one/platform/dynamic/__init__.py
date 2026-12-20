"""Dynamic autonomous execution engine (stages D02–D09).

Public surface used by the orchestrator, gateway and scenario oracle:

* ``contracts`` — strict versioned `RunContext`, `GoalSpec`, `Observation`,
  `Outcome`, `PlanStep`, `PlanResult`, `Delivery` and legacy checkpoint migration.
* ``capabilities`` — versioned capability registry with an inverted evidence
  index and explicit unsupported reasons.
* ``evidence`` — immutable evidence ledger, trusted predicates, evaluator and
  shared response formatter.
* ``policy`` — central action policy, approval binding and effect deduplication.
* ``trace`` — sequenced public trace events with cursor replay.
* ``intent`` — semantic intent extraction (shadow / authoritative) and router.
* ``planner`` — backward evidence planning, resource locks and bounded recovery.
* ``conversation`` — scoped conversation workspace and SQLite store.
* ``runtime`` — per-orchestrator composition root and settings.
"""

from __future__ import annotations

from .capabilities import (
    ADMISSION_BUILTIN,
    ADMISSION_DECLARED,
    ADMISSION_LEGACY,
    BUILTIN_CAPABILITY_DESCRIPTORS,
    CapabilityRecord,
    CapabilityRegistry,
    EvidenceChain,
    default_registry,
)
from .contracts import (
    CONTRACT_VERSION,
    Authority,
    CapabilityGap,
    CapabilitySpec,
    Completeness,
    ContractError,
    ContractVersionError,
    Delivery,
    DeliveryState,
    EffectClass,
    EntityRef,
    EvidenceType,
    GoalMode,
    GoalProposal,
    GoalSpec,
    IntentDecision,
    IntentProposal,
    Observation,
    Outcome,
    OutcomeState,
    PlanResult,
    PlanStep,
    ProgressBudget,
    RetryClass,
    RunContext,
    migrate_legacy_run_dict,
    serialize_contract,
)
from .conversation import (
    ConversationWorkspace,
    ReferenceResolution,
    VerifiedResultRecord,
    WorkspaceStore,
)
from .evidence import (
    EvidenceEvaluator,
    EvidenceLedger,
    GoalBinder,
    ObservationRecorder,
    PredicateResult,
    RunEvaluation,
    format_outcome,
    format_outcome_response,
    overall_state,
)
from .intent import (
    IntentExtraction,
    IntentRouter,
    ModelIntentExtractor,
    SemanticIntentExtractor,
)
from .planner import (
    BackwardPlan,
    BackwardPlanner,
    BudgetState,
    PlannerLimits,
    RecoveryDecision,
    RecoveryManager,
    RepairPlan,
    ResourceLockTable,
    classify_failure,
    repair_failed_dependency,
)
from .policy import (
    ActionPolicy,
    ApprovalBinding,
    EffectDeduplicator,
    PolicyDecision,
    arguments_digest,
    bind_approval,
    normalize_effect_signature,
)
from .runtime import (
    DynamicRuntime,
    DynamicSettings,
    apply_workspace_correction,
    is_correction_turn,
    resolve_goal_references,
)
from .trace import (
    MILESTONE_STAGES,
    PublicEvent,
    TraceMismatchError,
    TraceRecorder,
    replay_stored_events,
)

__all__ = [
    "ADMISSION_BUILTIN",
    "ADMISSION_DECLARED",
    "ADMISSION_LEGACY",
    "ActionPolicy",
    "ApprovalBinding",
    "Authority",
    "BUILTIN_CAPABILITY_DESCRIPTORS",
    "BackwardPlan",
    "BackwardPlanner",
    "BudgetState",
    "CONTRACT_VERSION",
    "CapabilityGap",
    "CapabilityRecord",
    "CapabilityRegistry",
    "CapabilitySpec",
    "Completeness",
    "ContractError",
    "ContractVersionError",
    "ConversationWorkspace",
    "Delivery",
    "DeliveryState",
    "DynamicRuntime",
    "DynamicSettings",
    "EffectClass",
    "EffectDeduplicator",
    "EntityRef",
    "EvidenceChain",
    "EvidenceEvaluator",
    "EvidenceLedger",
    "EvidenceType",
    "GoalBinder",
    "GoalMode",
    "GoalProposal",
    "GoalSpec",
    "IntentDecision",
    "IntentExtraction",
    "IntentProposal",
    "IntentRouter",
    "MILESTONE_STAGES",
    "ModelIntentExtractor",
    "Observation",
    "ObservationRecorder",
    "Outcome",
    "OutcomeState",
    "PlanResult",
    "PlanStep",
    "PlannerLimits",
    "PolicyDecision",
    "PredicateResult",
    "ProgressBudget",
    "PublicEvent",
    "RecoveryDecision",
    "RecoveryManager",
    "ReferenceResolution",
    "RepairPlan",
    "ResourceLockTable",
    "RetryClass",
    "RunContext",
    "RunEvaluation",
    "SemanticIntentExtractor",
    "TraceMismatchError",
    "TraceRecorder",
    "VerifiedResultRecord",
    "WorkspaceStore",
    "apply_workspace_correction",
    "arguments_digest",
    "bind_approval",
    "classify_failure",
    "default_registry",
    "format_outcome",
    "format_outcome_response",
    "is_correction_turn",
    "migrate_legacy_run_dict",
    "normalize_effect_signature",
    "overall_state",
    "repair_failed_dependency",
    "replay_stored_events",
    "resolve_goal_references",
    "serialize_contract",
]
