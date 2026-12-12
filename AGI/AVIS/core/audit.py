"""
AVIS Core Module 4: Audit & Escalation Decision Layer
======================================================
Combines AVIS-Search and AVIS-Calibrate outputs to make
principled routing decisions: Answer / Flag / Escalate.

The audit layer is the operational interface of AVIS —
it translates mathematical guarantees into actionable decisions.
"""

import numpy as np
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
from enum import Enum
import logging

logger = logging.getLogger(__name__)


class Decision(str, Enum):
    ANSWER         = "ANSWER"          # High confidence: return directly
    ANSWER_FLAGGED = "ANSWER_FLAGGED"  # Medium: return with uncertainty caveat
    ABSTAIN        = "ABSTAIN"         # Low: cannot determine answer reliably
    ESCALATE       = "ESCALATE"        # Escalate to stronger model / human


@dataclass
class AVISResult:
    """Complete output of the AVIS pipeline for a single query."""
    query: str

    # AVIS-Search outputs
    answer: str
    stop_step: int
    e_value: float
    evidence_strength: str
    all_verifier_scores: List[float]

    # AVIS-Calibrate outputs
    prediction_set: List[str]
    n_in_set: int
    q_hat: float
    shift_detected: bool
    mmd2: float
    alpha: float

    # AVIS-Audit outputs
    decision: Decision
    confidence: str
    reasoning: str

    # Diagnostics
    compute_saved_pct: float   # vs fixed max_steps budget
    diagnostics: Dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return (
            f"AVIS Result\n"
            f"  Decision      : {self.decision.value} ({self.confidence})\n"
            f"  Answer        : {self.answer[:100]}...\n"
            f"  Prediction Set: {self.n_in_set} candidate(s)\n"
            f"  E-value       : {self.e_value:.2f} (stopped at step {self.stop_step})\n"
            f"  Distribution  : {'SHIFT DETECTED' if self.shift_detected else 'stable'}\n"
            f"  Compute saved : {self.compute_saved_pct:.1f}% vs fixed budget\n"
            f"  Coverage α    : {self.alpha:.2f} | q_hat: {self.q_hat:.4f}\n"
            f"  Reasoning     : {self.reasoning}"
        )


class AVISAudit:
    """
    Makes routing decisions based on combined AVIS-Search + AVIS-Calibrate outputs.

    Implements a 3-tier escalation policy:
      Tier 1 (HIGH)  : E_t ≥ threshold AND |Ĉ| = 1 AND no shift → ANSWER
      Tier 2 (MEDIUM): E_t ≥ threshold AND |Ĉ| ≤ k_max            → ANSWER_FLAGGED
      Tier 3 (LOW)   : Otherwise                                    → ESCALATE/ABSTAIN

    Parameters
    ----------
    alpha : float
        The conformal miscoverage level used (same α as CP).
    max_set_size_for_answer : int
        Maximum prediction set size to still return an answer (default 3).
    min_e_value_for_answer : float
        Minimum e-value to consider the search converged (default 1/alpha = 20).
    """

    def __init__(
        self,
        alpha: float = 0.05,
        max_set_size_for_answer: int = 3,
        min_e_value_for_answer: Optional[float] = None,
    ):
        self.alpha = alpha
        self.max_set_size = max_set_size_for_answer
        self.e_threshold = min_e_value_for_answer or (1.0 / alpha)
        self.decisions_log: List[Decision] = []

    def decide(
        self,
        e_value: float,
        prediction_set: List[str],
        shift_detected: bool,
        stop_step: int,
        max_steps: int,
    ) -> tuple[Decision, str, str]:
        """
        Make an escalation decision.

        Returns
        -------
        decision : Decision enum value
        confidence : str ('HIGH', 'MEDIUM', 'LOW')
        reasoning : str (human-readable explanation)
        """
        n_set = len(prediction_set)
        converged = e_value >= self.e_threshold

        # ---- Tier 1: High confidence answer ----
        if converged and n_set == 1 and not shift_detected:
            decision = Decision.ANSWER
            confidence = "HIGH"
            reasoning = (
                f"E-process converged (E={e_value:.1f} ≥ {self.e_threshold:.1f}), "
                f"unambiguous prediction set (|Ĉ|=1), stable distribution. "
                f"Coverage guarantee: P(y*∈Ĉ) ≥ {1-self.alpha:.0%}."
            )

        # ---- Tier 2: Converged but some ambiguity ----
        elif converged and n_set <= self.max_set_size:
            decision = Decision.ANSWER_FLAGGED
            confidence = "MEDIUM"
            reasoning = (
                f"E-process converged (E={e_value:.1f}) but prediction set has "
                f"|Ĉ|={n_set} candidates. "
                + (f"Distribution shift detected (MMD). " if shift_detected else "")
                + f"Answer returned with uncertainty caveat."
            )

        # ---- Tier 3a: Did not converge but budget exhausted ----
        elif not converged and stop_step >= max_steps:
            decision = Decision.ESCALATE
            confidence = "LOW"
            reasoning = (
                f"Budget exhausted ({max_steps} steps) without e-process convergence "
                f"(E={e_value:.2f} < {self.e_threshold:.1f}). "
                f"Problem may require stronger model or human review."
            )

        # ---- Tier 3b: Large prediction set (too uncertain) ----
        elif n_set > self.max_set_size:
            decision = Decision.ANSWER_FLAGGED if converged else Decision.ESCALATE
            confidence = "LOW"
            reasoning = (
                f"Large prediction set (|Ĉ|={n_set}) indicates high uncertainty. "
                + (f"E-process converged (E={e_value:.1f}). " if converged else
                   f"E-process NOT converged (E={e_value:.2f}). ")
                + (f"Distribution shift detected. " if shift_detected else "")
            )

        # ---- Tier 3c: Distribution shift with no convergence ----
        elif shift_detected and not converged:
            decision = Decision.ESCALATE
            confidence = "LOW"
            reasoning = (
                f"Distribution shift detected AND e-process not converged "
                f"(E={e_value:.2f}). Coverage guarantees may not hold. Escalating."
            )

        # ---- Fallback ----
        else:
            decision = Decision.ANSWER_FLAGGED
            confidence = "MEDIUM"
            reasoning = f"Partial convergence (E={e_value:.2f}). Returning best answer with caveat."

        self.decisions_log.append(decision)
        return decision, confidence, reasoning

    def statistics(self) -> Dict[str, Any]:
        """Summary of all decisions made so far."""
        if not self.decisions_log:
            return {}
        from collections import Counter
        counts = Counter(d.value for d in self.decisions_log)
        total = len(self.decisions_log)
        return {
            "total_decisions": total,
            "answer_rate": counts.get("ANSWER", 0) / total,
            "flagged_rate": counts.get("ANSWER_FLAGGED", 0) / total,
            "escalate_rate": counts.get("ESCALATE", 0) / total,
            "abstain_rate": counts.get("ABSTAIN", 0) / total,
        }


class AVISPipeline:
    """
    End-to-end AVIS pipeline: Search → Calibrate → Audit.

    This is the main entry point for using AVIS on any task.

    Usage
    -----
    pipeline = AVISPipeline(
        llm_fn=my_llm,
        verifier_fn=my_verifier,
        nonconformity_fn=my_nc_score,
        alpha=0.10,
    )
    pipeline.calibrate(calib_queries, calib_answers)
    result = pipeline.run(query)
    print(result)
    """

    def __init__(
        self,
        llm_fn,
        verifier_fn,
        nonconformity_fn=None,
        alpha: float = 0.10,
        p_null: Optional[float] = None,
        max_steps: int = 50,
        n_samples_per_step: int = 4,
        use_shift_detection: bool = True,
        calib_db_size: int = 200,
    ):
        from AVIS.core.e_process import EProcess, ReasoningTree
        from AVIS.core.mmd_detector import HiddenStateMonitor
        from AVIS.core.adaptive_cp import AdaptiveConformalPredictor

        self.llm_fn = llm_fn
        self.verifier_fn = verifier_fn
        self.alpha = alpha
        self.p_null = p_null
        self.max_steps = max_steps
        self.n_samples = n_samples_per_step

        # Core components
        self.shift_monitor = HiddenStateMonitor() if use_shift_detection else None

        self.cp = AdaptiveConformalPredictor(
            alpha=alpha,
            nonconformity_fn=nonconformity_fn,
            shift_detector=self.shift_monitor,
            calib_db_size=calib_db_size,
        )

        self.audit = AVISAudit(alpha=alpha, max_set_size_for_answer=3)
        self._EProcess = EProcess
        self._ReasoningTree = ReasoningTree

    def calibrate(
        self,
        queries: List[str],
        answers: List[str],
        hidden_states: Optional[List[np.ndarray]] = None,
    ) -> None:
        """Calibrate the conformal predictor on known examples."""
        self.cp.calibrate(queries, answers, hidden_states)
        # Also seed p_null from calibration verifier scores
        if self.p_null is None:
            scores = [self.verifier_fn(q, a) for q, a in zip(queries[:20], answers[:20])]
            self.p_null = float(np.mean(scores))
            logger.info(f"p_null estimated from calibration: {self.p_null:.4f}")

    def run(self, query: str, return_all: bool = False) -> AVISResult:
        """
        Run the full AVIS pipeline on a single query.

        Returns AVISResult with answer, prediction set, decision, and diagnostics.
        """
        # ---- Phase 1: AVIS-Search ----
        e_proc = self._EProcess(alpha=self.alpha, p_null=self.p_null)
        tree = self._ReasoningTree(query)
        all_candidates: List[str] = []

        for step in range(1, self.max_steps + 1):
            candidates = tree.expand(self.llm_fn, n_samples=self.n_samples)
            scores = [self.verifier_fn(query, c) for c in candidates]
            tree.add_nodes(candidates, scores)
            all_candidates.extend(candidates)
            E_t, should_stop = e_proc.update(max(scores))
            if should_stop:
                break

        # ---- Phase 2: AVIS-Calibrate ----
        # Deduplicate candidates, keep top-k by verifier score
        unique_candidates = list(dict.fromkeys(all_candidates))[:20]

        pred_set, diag = self.cp.predict_set(
            query=query,
            candidate_answers=unique_candidates,
        )

        # ---- Phase 3: AVIS-Audit ----
        decision, confidence, reasoning = self.audit.decide(
            e_value=e_proc.E_t,
            prediction_set=pred_set,
            shift_detected=diag.get("shift_detected", False),
            stop_step=e_proc.stop_step or step,
            max_steps=self.max_steps,
        )

        compute_saved = 100.0 * (1.0 - (e_proc.stop_step or step) / self.max_steps)

        return AVISResult(
            query=query,
            answer=tree.best_answer or (pred_set[0] if pred_set else ""),
            stop_step=e_proc.stop_step or step,
            e_value=e_proc.E_t,
            evidence_strength=e_proc.evidence_strength,
            all_verifier_scores=e_proc.scores,
            prediction_set=pred_set,
            n_in_set=len(pred_set),
            q_hat=diag.get("q_hat", float("nan")),
            shift_detected=diag.get("shift_detected", False),
            mmd2=diag.get("mmd2", 0.0),
            alpha=self.alpha,
            decision=decision,
            confidence=confidence,
            reasoning=reasoning,
            compute_saved_pct=compute_saved,
            diagnostics=diag,
        )

    def run_batch(self, queries: List[str]) -> List[AVISResult]:
        """Run AVIS pipeline on a batch of queries."""
        results = []
        for i, q in enumerate(queries):
            logger.info(f"Processing query {i+1}/{len(queries)}...")
            results.append(self.run(q))
        return results
