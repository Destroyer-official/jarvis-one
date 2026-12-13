"""
AVIS Research Plugin — anytime-valid verification and escalation.

Wraps the AVIS engine (E-process stopping, MMD drift detection, adaptive
conformal prediction, audit routing) and exposes it as agent tools.

Truthfulness rules:
  * Claim verification uses a deterministic lexical verifier, not a hidden LLM.
  * The e-value is a screening statistic unless calibration scores are
    supplied; the output says so explicitly.
  * Math components are the original AVIS implementations — no reimplementation.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

import numpy as np

from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.text import text_similarity

from .engine.core.adaptive_cp import AdaptiveConformalPredictor
from .engine.core.audit import AVISAudit
from .engine.core.e_process import EProcess
from .engine.core.mmd_detector import LinearMMDDetector

logger = logging.getLogger("jarvis_one.plugins.research_avis")


class AVISResearchPlugin(JarvisPlugin):
    """AVIS verification tools: claim check, drift check, halt decision, run."""

    name = "research_avis"
    version = "1.0.0"
    capabilities = ("research", "verification", "uncertainty")

    def __init__(self) -> None:
        self.alpha = 0.10
        self._ctx: Optional[PluginContext] = None

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        cfg = (context.settings.get("research_avis", {}) if context.settings else {}) or {}
        self.alpha = float(cfg.get("alpha", 0.10))
        logger.info("AVIS research plugin ready: alpha=%.2f", self.alpha)

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="research.verify_claim",
                description=(
                    "Check how well a claim is supported by a list of evidence "
                    "passages using a deterministic lexical verifier."
                ),
                handler=self._tool_verify_claim,
                parameters={
                    "type": "object",
                    "properties": {
                        "claim": {"type": "string"},
                        "evidence": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Evidence passages to check the claim against",
                        },
                        "threshold": {
                            "type": "number",
                            "description": "Support threshold in [0,1] (default 0.5)",
                        },
                    },
                    "required": ["claim", "evidence"],
                },
                safety="safe",
                category="research",
            ),
            ToolSpec(
                name="research.drift_check",
                description=(
                    "Detect distribution shift between reference and test vectors "
                    "using AVIS linear-time MMD."
                ),
                handler=self._tool_drift_check,
                parameters={
                    "type": "object",
                    "properties": {
                        "reference": {
                            "type": "array",
                            "items": {"type": "array", "items": {"type": "number"}},
                        },
                        "test": {
                            "type": "array",
                            "items": {"type": "array", "items": {"type": "number"}},
                        },
                        "significance": {"type": "number"},
                    },
                    "required": ["reference", "test"],
                },
                safety="safe",
                category="research",
            ),
            ToolSpec(
                name="research.halt_decision",
                description=(
                    "Apply the AVIS audit policy: ANSWER, ANSWER_FLAGGED, "
                    "ABSTAIN or ESCALATE from e-value, prediction set and drift."
                ),
                handler=self._tool_halt_decision,
                parameters={
                    "type": "object",
                    "properties": {
                        "e_value": {"type": "number"},
                        "prediction_set": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "shift_detected": {"type": "boolean"},
                        "stop_step": {"type": "integer"},
                        "max_steps": {"type": "integer"},
                        "alpha": {"type": "number"},
                    },
                    "required": ["e_value", "prediction_set"],
                },
                safety="safe",
                category="research",
            ),
            ToolSpec(
                name="research.avis_run",
                description=(
                    "Run the AVIS pipeline over candidate answers: e-process "
                    "stopping, conformal prediction set and audit decision."
                ),
                handler=self._tool_avis_run,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "candidates": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "calibration_scores": {
                            "type": "array",
                            "items": {"type": "number"},
                            "description": "Verifier scores on known-null examples",
                        },
                        "alpha": {"type": "number"},
                        "shift_detected": {"type": "boolean"},
                    },
                    "required": ["query", "candidates"],
                },
                safety="safe",
                category="research",
            ),
        ]

    # ── handlers ───────────────────────────────────────────────────────

    async def _tool_verify_claim(
        self,
        claim: str,
        evidence: Sequence[str],
        threshold: float = 0.5,
    ) -> dict[str, Any]:
        if not (claim or "").strip():
            return {"error": "claim must not be empty", "supported": False}
        passages = [p for p in (evidence or []) if isinstance(p, str) and p.strip()]
        if not passages:
            return {
                "claim": claim,
                "score": 0.0,
                "threshold": threshold,
                "supported": False,
                "error": "no evidence passages supplied",
            }

        scores = [text_similarity(claim, passage) for passage in passages]
        best_index = int(np.argmax(scores))
        best_score = float(scores[best_index])
        supported = best_score >= threshold

        result = {
            "claim": claim,
            "score": round(best_score, 4),
            "threshold": threshold,
            "supported": supported,
            "best_evidence_index": best_index,
            "best_evidence": passages[best_index][:500],
            "all_scores": [round(float(s), 4) for s in scores],
            "verifier": "lexical-f1-jaccard",
        }
        await self._publish("research.verification", result)
        return result

    async def _tool_drift_check(
        self,
        reference: Sequence[Sequence[float]],
        test: Sequence[Sequence[float]],
        significance: float = 0.05,
    ) -> dict[str, Any]:
        try:
            ref = np.asarray(reference, dtype=float)
            tst = np.asarray(test, dtype=float)
        except (TypeError, ValueError) as exc:
            return {"error": f"invalid vectors: {exc}"}

        if ref.ndim != 2 or tst.ndim != 2:
            return {"error": "reference and test must be 2D arrays of vectors"}
        if ref.shape[1] != tst.shape[1]:
            return {"error": "reference and test vectors must share dimensionality"}
        if len(ref) < 4 or len(tst) < 2:
            return {"error": "need at least 4 reference vectors and 2 test vectors"}

        detector = LinearMMDDetector(significance=significance)
        shift, mmd2, threshold = detector.detect_shift(ref, tst)
        return {
            "shift_detected": bool(shift),
            "mmd2": round(float(mmd2), 8),
            "threshold": None if threshold is None else round(float(threshold), 8),
            "significance": significance,
            "n_reference": int(len(ref)),
            "n_test": int(len(tst)),
            "dimensionality": int(ref.shape[1]),
        }

    async def _tool_halt_decision(
        self,
        e_value: float,
        prediction_set: Sequence[str],
        shift_detected: bool = False,
        stop_step: int = 0,
        max_steps: int = 50,
        alpha: Optional[float] = None,
    ) -> dict[str, Any]:
        audit = AVISAudit(alpha=alpha or self.alpha)
        decision, confidence, reasoning = audit.decide(
            e_value=float(e_value),
            prediction_set=list(prediction_set or []),
            shift_detected=bool(shift_detected),
            stop_step=int(stop_step),
            max_steps=int(max_steps),
        )
        return {
            "decision": decision.value,
            "confidence": confidence,
            "reasoning": reasoning,
            "threshold": round(audit.e_threshold, 4),
            "alpha": audit.alpha,
        }

    async def _tool_avis_run(
        self,
        query: str,
        candidates: Sequence[str],
        calibration_scores: Optional[Sequence[float]] = None,
        alpha: Optional[float] = None,
        shift_detected: bool = False,
    ) -> dict[str, Any]:
        candidates = [c for c in (candidates or []) if isinstance(c, str) and c.strip()]
        if not candidates:
            return {"error": "at least one candidate answer is required"}

        alpha = float(alpha or self.alpha)
        scores = [text_similarity(query, candidate) for candidate in candidates]

        calibrated = bool(calibration_scores)
        if calibrated:
            p_null = float(np.mean(list(calibration_scores)))
        else:
            # Explicit screening baseline; not a certified guarantee.
            p_null = 0.5

        e_proc = EProcess(alpha=alpha, p_null=p_null)
        for score in scores:
            e_proc.update(score)
            if e_proc.stopped:
                break

        cp = AdaptiveConformalPredictor(
            alpha=alpha,
            nonconformity_fn=lambda q, a: 1.0 - text_similarity(q, a),
        )
        if calibrated:
            for score in calibration_scores:
                cp.calib_db.add(1.0 - float(score))
        else:
            for score in scores:
                cp.calib_db.add(1.0 - float(score))

        prediction_set, diag = cp.predict_set(
            query=query, candidate_answers=candidates
        )

        max_steps = len(scores)
        stop_step = e_proc.stop_step or len(scores)
        audit = AVISAudit(alpha=alpha)
        decision, confidence, reasoning = audit.decide(
            e_value=e_proc.E_t,
            prediction_set=prediction_set,
            shift_detected=shift_detected,
            stop_step=stop_step,
            max_steps=max_steps,
        )

        best_index = int(np.argmax(scores))
        result = {
            "query": query,
            "answer": candidates[best_index],
            "decision": decision.value,
            "confidence": confidence,
            "reasoning": reasoning,
            "e_value": round(float(e_proc.E_t), 4),
            "evidence_strength": e_proc.evidence_strength,
            "p_null": round(float(p_null), 4),
            "calibrated": calibrated,
            "calibration_note": (
                "e-value uses supplied calibration scores"
                if calibrated
                else "screening only: p_null=0.5 default, supply calibration_scores for AVIS guarantees"
            ),
            "stop_step": stop_step,
            "max_steps": max_steps,
            "prediction_set": prediction_set,
            "n_in_set": len(prediction_set),
            "q_hat": None if not np.isfinite(diag.get("q_hat", np.nan)) else round(float(diag["q_hat"]), 6),
            "shift_detected": bool(shift_detected),
            "scores": [round(float(s), 4) for s in scores],
            "audit_statistics": audit.statistics(),
        }
        await self._publish("research.avis_result", {
            "query": query,
            "decision": result["decision"],
            "e_value": result["e_value"],
        })
        return result

    # ── events ─────────────────────────────────────────────────────────

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)


# Export the plugin class for discovery
Plugin = AVISResearchPlugin
