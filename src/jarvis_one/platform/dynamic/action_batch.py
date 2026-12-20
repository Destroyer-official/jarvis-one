"""Validated reversible action batches & semantic-tree fallback guard (D11).

Implements modern desktop/web computer-use execution discipline:
- Structured semantic-tree grounding order: ``uia`` -> ``aria`` -> ``ocr`` -> ``vision``,
  recording which grounding layer actually succeeded.
- Bounded reversible action batches (max 5 steps per batch).
- Hard stop at commitment boundaries (``submit``, ``send``, ``pay``, ``delete``,
  ``uninstall``, ``purchase``, ``confirm_irreversible``).
- Pre-step revalidation of window handle / page origin, control identity, modal state,
  and user-typing activity (background-first pause) before *every* step so unexpected
  dialogs never receive a stray click.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Optional, Sequence

MAX_BATCH_SIZE = 5

COMMITMENT_ACTIONS = frozenset(
    {
        "submit",
        "send",
        "pay",
        "purchase",
        "checkout",
        "delete",
        "remove_permanent",
        "uninstall",
        "confirm_irreversible",
        "publish",
        "transfer",
    }
)


class GroundingLayer(str, Enum):
    UIA = "uia"
    ARIA = "aria"
    OCR = "ocr"
    VISION = "vision"


_FALLBACK_ORDER: tuple[GroundingLayer, ...] = (
    GroundingLayer.UIA,
    GroundingLayer.ARIA,
    GroundingLayer.OCR,
    GroundingLayer.VISION,
)


@dataclass(frozen=True)
class UIStateSnapshot:
    """Minimal revalidation snapshot of the active target surface."""

    window_handle: str = ""
    page_origin: str = ""
    control_ids: frozenset[str] = field(default_factory=frozenset)
    modal_open: bool = False
    modal_id: str = ""
    user_typing: bool = False
    grounding_layer: GroundingLayer = GroundingLayer.UIA


@dataclass(frozen=True)
class BatchedUIAction:
    """One reversible UI step inside a bounded batch."""

    step_id: str
    action: str  # focus | type | select | toggle | click_nav | press_key | ...
    control_id: str
    expected_window_handle: str = ""
    expected_page_origin: str = ""
    expected_modal_id: str = ""
    value: str = ""
    reversible: bool = True

    @property
    def is_commitment_boundary(self) -> bool:
        return (not self.reversible) or (self.action.casefold().strip() in COMMITMENT_ACTIONS)


@dataclass(frozen=True)
class BatchExecutionResult:
    status: str  # completed | halted_commitment | halted_state_drift | halted_modal | halted_user_typing | rejected_oversize | step_failed
    executed_step_ids: tuple[str, ...]
    halted_at_step_id: str = ""
    grounding_layers_used: tuple[str, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "executed_step_ids": list(self.executed_step_ids),
            "halted_at_step_id": self.halted_at_step_id,
            "grounding_layers_used": list(self.grounding_layers_used),
            "reason": self.reason,
        }


def resolve_grounding_layer(
    probes: Mapping[GroundingLayer, Callable[[], bool]],
) -> Optional[GroundingLayer]:
    """Select the highest-fidelity semantic grounding layer available (UIA -> ARIA -> OCR -> Vision)."""
    for layer in _FALLBACK_ORDER:
        fn = probes.get(layer)
        if fn is None:
            continue
        try:
            if fn():
                return layer
        except Exception:  # noqa: BLE001
            continue
    return None


def validate_batch_structure(actions: Sequence[BatchedUIAction]) -> Optional[str]:
    """Reject empty/oversize batches or commitment actions placed mid-batch."""
    if not actions:
        return "empty_batch"
    if len(actions) > MAX_BATCH_SIZE:
        return f"batch_exceeds_max_size:{len(actions)}>{MAX_BATCH_SIZE}"
    for idx, act in enumerate(actions):
        if act.is_commitment_boundary and idx < len(actions) - 1:
            return f"commitment_boundary_not_isolated:{act.step_id}:{act.action}"
    return None


def execute_validated_batch(
    actions: Sequence[BatchedUIAction],
    *,
    observe_fn: Callable[[], UIStateSnapshot],
    execute_fn: Callable[[BatchedUIAction, UIStateSnapshot], tuple[bool, str]],
    cancelled: Optional[Callable[[], bool]] = None,
) -> BatchExecutionResult:
    """Execute reversible UI actions sequentially, revalidating state before every step."""
    err = validate_batch_structure(actions)
    if err is not None:
        return BatchExecutionResult(
            status="rejected_oversize" if "max_size" in err else "halted_commitment",
            executed_step_ids=(),
            reason=err,
        )

    executed: list[str] = []
    layers: list[str] = []
    for act in actions:
        if cancelled and cancelled():
            return BatchExecutionResult(
                status="step_failed",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason="cancelled",
            )
        if act.is_commitment_boundary:
            return BatchExecutionResult(
                status="halted_commitment",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason=f"commitment_boundary_requires_confirmation:{act.action}",
            )

        snap = observe_fn()
        if snap.user_typing:
            return BatchExecutionResult(
                status="halted_user_typing",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason="paused_while_user_typing",
            )
        if snap.modal_open and snap.modal_id != act.expected_modal_id:
            return BatchExecutionResult(
                status="halted_modal",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason=f"unexpected_modal:{snap.modal_id or 'unnamed'}",
            )
        if act.expected_window_handle and snap.window_handle != act.expected_window_handle:
            return BatchExecutionResult(
                status="halted_state_drift",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason=f"window_handle_changed:expected={act.expected_window_handle},got={snap.window_handle}",
            )
        if act.expected_page_origin and snap.page_origin.casefold() != act.expected_page_origin.casefold():
            return BatchExecutionResult(
                status="halted_state_drift",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason=f"page_origin_changed:expected={act.expected_page_origin},got={snap.page_origin}",
            )
        if act.control_id and snap.control_ids and act.control_id not in snap.control_ids:
            return BatchExecutionResult(
                status="halted_state_drift",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason=f"control_missing:{act.control_id}",
            )

        ok, detail = execute_fn(act, snap)
        layers.append(snap.grounding_layer.value)
        if not ok:
            return BatchExecutionResult(
                status="step_failed",
                executed_step_ids=tuple(executed),
                halted_at_step_id=act.step_id,
                grounding_layers_used=tuple(layers),
                reason=detail or "step_execution_failed",
            )
        executed.append(act.step_id)

    return BatchExecutionResult(
        status="completed",
        executed_step_ids=tuple(executed),
        grounding_layers_used=tuple(layers),
    )
