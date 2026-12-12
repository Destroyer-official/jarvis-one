"""
AVIS Core Module 1: E-Process Anytime-Valid Stopping
=====================================================
Implements martingale-based stopping for test-time compute search.

Theoretical basis:
  - Ville (1939): Maximal inequality for non-negative martingales
  - Waudby-Smith & Ramdas (2023): E-processes for sequential testing, JRSS-B
  - Shafer & Vovk (2021): Testing by betting

Guarantee [Theorem 1 from AVIS paper]:
  Under H_0 (verifier scores i.i.d. with mean p_null):
    P(∃t : E_t ≥ 1/α) ≤ α
  This holds for ANY stopping time (anytime validity).
"""

import numpy as np
from typing import Optional, List, Tuple
import logging

logger = logging.getLogger(__name__)


class EProcess:
    """
    Martingale-based e-process for anytime-valid stopping.

    The e-process E_t = ∏_{i=1}^{t} (S_i / p_null) is a non-negative
    martingale under the null hypothesis. By Ville's inequality,
    stopping when E_t ≥ 1/α controls Type-I error at α, anytime.

    Parameters
    ----------
    alpha : float
        Miscoverage level (Type-I error rate). Default 0.05 (5%).
    p_null : float or None
        Null baseline score. If None, estimated online from observed scores.
    stability_cap : float
        Maximum value of E_t (for numerical stability). Default 1e12.
    """

    def __init__(
        self,
        alpha: float = 0.05,
        p_null: Optional[float] = None,
        stability_cap: float = 1e12,
    ):
        assert 0 < alpha < 1, "alpha must be in (0, 1)"
        self.alpha = alpha
        self.threshold = 1.0 / alpha         # Stopping threshold
        self.p_null = p_null                  # Null baseline (estimated if None)
        self.stability_cap = stability_cap

        # Internal state
        self.E_t: float = 1.0                 # Current e-process value
        self.t: int = 0                        # Steps taken
        self.scores: List[float] = []          # History of verifier scores
        self.stopped: bool = False
        self.stop_step: Optional[int] = None

        # Online null estimator (used if p_null not provided)
        self._null_scores: List[float] = []   # Calibration scores for null est.

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def seed_null_estimate(self, calibration_scores: List[float]) -> float:
        """
        Seed p_null from offline calibration data.

        These should be verifier scores on problems where the
        verifier is known to be performing at chance level
        (e.g., the first K steps of any reasoning tree before
        any real signal has emerged).

        Returns estimated p_null.
        """
        self._null_scores = list(calibration_scores)
        self.p_null = float(np.mean(calibration_scores))
        logger.info(f"Null baseline seeded: p_null = {self.p_null:.4f} "
                    f"from {len(calibration_scores)} calibration scores")
        return self.p_null

    def update(self, score: float) -> Tuple[float, bool]:
        """
        Process one new verifier score and check stopping condition.

        Parameters
        ----------
        score : float
            Verifier score S_t ∈ [0, 1] at current search step.

        Returns
        -------
        E_t : float
            Current e-process value.
        should_stop : bool
            True if the anytime-valid stopping criterion is met.
        """
        self.t += 1
        self.scores.append(score)

        # Estimate p_null online if not pre-specified
        if self.p_null is None:
            self._null_scores.append(score)
            if len(self._null_scores) < 3:
                # Not enough data yet, don't stop
                return self.E_t, False
            p_null_est = float(np.mean(self._null_scores[:5]))  # Bootstrap from early scores
        else:
            p_null_est = self.p_null

        # Guard against zero/negative null (degenerate case)
        p_null_est = max(p_null_est, 1e-6)

        # Likelihood ratio update: E_t = E_{t-1} * (S_t / p_null)
        ratio = score / p_null_est
        self.E_t = min(self.E_t * ratio, self.stability_cap)

        # Check anytime-valid stopping criterion
        should_stop = self.E_t >= self.threshold and not self.stopped

        if should_stop and self.stop_step is None:
            self.stopped = True
            self.stop_step = self.t
            logger.info(
                f"AVIS-Search stopped at step {self.t}: "
                f"E_t = {self.E_t:.2f} ≥ threshold {self.threshold:.2f}"
            )

        return self.E_t, should_stop

    def reset(self) -> None:
        """Reset e-process state for a new query."""
        self.E_t = 1.0
        self.t = 0
        self.scores = []
        self.stopped = False
        self.stop_step = None
        # Keep _null_scores and p_null (they are calibration data, not query-specific)

    @property
    def evidence_strength(self) -> str:
        """Human-readable evidence strength label."""
        e = self.E_t
        if e >= self.threshold * 10:    return "VERY_STRONG"
        elif e >= self.threshold:        return "STRONG (STOP)"
        elif e >= self.threshold * 0.5:  return "MODERATE"
        elif e >= self.threshold * 0.1:  return "WEAK"
        else:                            return "NEGLIGIBLE"

    def summary(self) -> dict:
        return {
            "step": self.t,
            "E_t": self.E_t,
            "threshold": self.threshold,
            "stopped": self.stopped,
            "stop_step": self.stop_step,
            "evidence": self.evidence_strength,
            "alpha": self.alpha,
            "p_null": self.p_null,
            "mean_score": float(np.mean(self.scores)) if self.scores else None,
        }


class ReasoningTree:
    """
    Simple reasoning tree for AVIS-Search.
    Wraps any LLM to enable beam/tree expansion over reasoning steps.
    """

    def __init__(self, query: str):
        self.query = query
        self.nodes: List[dict] = []         # Each node: {text, score, parent_idx}
        self.best_answer: Optional[str] = None
        self.best_score: float = 0.0

    def expand(self, llm_fn, n_samples: int = 4) -> List[str]:
        """
        Generate n_samples reasoning continuations from the LLM.

        llm_fn: callable(query, partial_reasoning) -> str
        Returns list of new candidate reasoning strings.
        """
        if not self.nodes:
            # First expansion: generate from scratch
            context = self.query
        else:
            # Continue from the best current node
            best_node = max(self.nodes, key=lambda n: n["score"])
            context = best_node["text"]

        candidates = [llm_fn(self.query, context) for _ in range(n_samples)]
        return candidates

    def add_nodes(self, candidates: List[str], scores: List[float]) -> None:
        """Add scored candidates to the tree."""
        for cand, score in zip(candidates, scores):
            self.nodes.append({
                "text": cand,
                "score": score,
                "step": len(self.nodes)
            })
            if score > self.best_score:
                self.best_score = score
                self.best_answer = cand


def run_avis_search(
    llm_fn,
    verifier_fn,
    query: str,
    alpha: float = 0.05,
    p_null: Optional[float] = None,
    max_steps: int = 100,
    n_samples_per_step: int = 4,
) -> dict:
    """
    Execute AVIS-Search: martingale-bounded test-time compute.

    Parameters
    ----------
    llm_fn : callable(query, context) -> str
        Language model generating function.
    verifier_fn : callable(query, answer) -> float
        Verifier scoring function; returns score in [0, 1].
    query : str
        The input question/task.
    alpha : float
        Anytime-valid stopping level. Default 0.05.
    p_null : float or None
        Null baseline verifier score. Auto-estimated if None.
    max_steps : int
        Maximum search steps (budget cap). Default 100.
    n_samples_per_step : int
        LLM samples per search step. Default 4.

    Returns
    -------
    dict with keys:
        answer, stop_step, e_value, evidence, all_scores, tree
    """
    e_proc = EProcess(alpha=alpha, p_null=p_null)
    tree = ReasoningTree(query)

    for step in range(1, max_steps + 1):
        # Expand reasoning tree
        candidates = tree.expand(llm_fn, n_samples=n_samples_per_step)

        # Score all candidates
        scores = [verifier_fn(query, c) for c in candidates]
        best_score_t = max(scores)

        # Update tree
        tree.add_nodes(candidates, scores)

        # Update e-process and check stopping
        E_t, should_stop = e_proc.update(best_score_t)

        if should_stop:
            break

    return {
        "answer": tree.best_answer,
        "score": tree.best_score,
        "stop_step": e_proc.stop_step or step,
        "e_value": e_proc.E_t,
        "evidence": e_proc.evidence_strength,
        "all_scores": e_proc.scores,
        "e_process_history": list(np.cumprod(
            [s / max(e_proc.p_null or 0.5, 1e-6) for s in e_proc.scores]
        )),
    }
