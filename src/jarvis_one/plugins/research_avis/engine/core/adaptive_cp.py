"""
AVIS Core Module 3: Context-Adaptive Conformal Prediction
==========================================================
Provides distribution-free coverage guarantees for LLM answers
via conformal prediction with MMD-based adaptive recalibration.

Theoretical basis:
  - Vovk et al. (2005): Algorithmic Learning in a Random World
  - Angelopoulos & Bates (2023): A Gentle Introduction to Conformal Prediction
  - Gibbs & Candès (2021): Adaptive Conformal Inference Under Distribution Shift
  - Romano et al. (2019): Conformalized Quantile Regression

Coverage Guarantee [Theorem 2 from AVIS paper]:
  If there are S_T shift events up to time T:
    (1/T) Σ 1[y* ∉ Ĉ_t(x_t)] ≤ α + √(S_T · log(T/δ) / T)
  with probability ≥ 1-δ.
"""

import numpy as np
from typing import Callable, List, Optional, Tuple, Dict, Any
from collections import deque
import logging

logger = logging.getLogger(__name__)


class ConformalCalibrationDB:
    """
    Rolling calibration database for adaptive conformal prediction.

    Stores (nonconformity_score, context_hash) pairs in a sliding window.
    Supports weighted quantile computation to down-weight distant examples.
    """

    def __init__(self, max_size: int = 200):
        self.max_size = max_size
        self._scores: deque = deque(maxlen=max_size)
        self._weights: deque = deque(maxlen=max_size)

    def add(self, score: float, weight: float = 1.0) -> None:
        self._scores.append(score)
        self._weights.append(weight)

    def compute_quantile(self, alpha: float, use_weights: bool = False) -> float:
        """
        Compute the (1-alpha) conformal quantile.

        Standard formula: q_hat = quantile at level ⌈(n+1)(1-α)⌉/n
        """
        scores = np.array(self._scores)
        n = len(scores)
        if n == 0:
            return np.inf

        if use_weights and len(self._weights) == n:
            weights = np.array(self._weights)
            return self._weighted_quantile(scores, weights, 1 - alpha)
        else:
            # Standard CP quantile with finite-sample correction
            level = min(np.ceil((n + 1) * (1 - alpha)) / n, 1.0)
            return float(np.quantile(scores, level))

    def _weighted_quantile(
        self, values: np.ndarray, weights: np.ndarray, q: float
    ) -> float:
        """Compute weighted quantile via interpolation."""
        sorter = np.argsort(values)
        sorted_vals = values[sorter]
        sorted_weights = weights[sorter]
        cum_weights = np.cumsum(sorted_weights)
        cum_weights /= cum_weights[-1]
        idx = np.searchsorted(cum_weights, q)
        return float(sorted_vals[min(idx, len(sorted_vals) - 1)])

    def get_stable_subset(
        self,
        shift_start_idx: int,
        min_size: int = 20,
    ) -> "ConformalCalibrationDB":
        """
        Return a new DB with only the most recent stable examples
        (those after the last detected shift event).
        """
        all_scores = list(self._scores)
        all_weights = list(self._weights)

        # Take from shift_start_idx onwards (the stable region)
        stable_scores = all_scores[shift_start_idx:]
        stable_weights = all_weights[shift_start_idx:]

        if len(stable_scores) < min_size:
            # Fall back to last `min_size` points
            stable_scores = all_scores[-min_size:]
            stable_weights = all_weights[-min_size:]

        new_db = ConformalCalibrationDB(max_size=self.max_size)
        for s, w in zip(stable_scores, stable_weights):
            new_db.add(s, w)
        return new_db

    def __len__(self):
        return len(self._scores)


class AdaptiveConformalPredictor:
    """
    Context-adaptive conformal predictor for LLM answers.

    Provides prediction sets with formal coverage guarantees:
        P(y* ∈ Ĉ(x)) ≥ 1 - α - δ
    where α = CP miscoverage level, δ = drift detection error.

    Parameters
    ----------
    alpha : float
        Target miscoverage level (e.g., 0.10 for 90% coverage).
    nonconformity_fn : callable(query, answer) -> float
        Nonconformity measure. Higher = more unusual. E.g., -log_prob.
    shift_detector : LinearMMDDetector or None
        MMD-based shift detector. If None, no shift detection (static CP).
    calib_db_size : int
        Maximum calibration set size. Default 200.
    """

    def __init__(
        self,
        alpha: float = 0.10,
        nonconformity_fn: Optional[Callable] = None,
        shift_detector=None,
        calib_db_size: int = 200,
    ):
        self.alpha = alpha
        self.nonconformity_fn = nonconformity_fn or self._default_nonconformity
        self.shift_detector = shift_detector
        self.calib_db = ConformalCalibrationDB(max_size=calib_db_size)

        # Tracking
        self.n_calibration_points: int = 0
        self.n_shifts_detected: int = 0
        self.n_queries: int = 0
        self.coverage_history: List[bool] = []

    def _default_nonconformity(self, query: str, answer: str) -> float:
        """
        Default nonconformity score: negative normalized length ratio.
        (Placeholder — should be replaced with model-based score.)
        """
        return 1.0 - min(len(answer) / max(len(query), 1), 1.0)

    def calibrate(
        self,
        queries: List[str],
        true_answers: List[str],
        hidden_states: Optional[List[np.ndarray]] = None,
    ) -> None:
        """
        Offline calibration phase.

        Populates the calibration database with nonconformity scores
        from known (query, answer) pairs.

        Parameters
        ----------
        queries : list of str
        true_answers : list of str
        hidden_states : list of np.ndarray or None
            Hidden states for each example (used by shift detector).
        """
        assert len(queries) == len(true_answers)
        logger.info(f"Calibrating conformal predictor on {len(queries)} examples...")

        for i, (q, a) in enumerate(zip(queries, true_answers)):
            score = self.nonconformity_fn(q, a)
            self.calib_db.add(score, weight=1.0)
            self.n_calibration_points += 1

            # Feed hidden states to shift detector if available
            if hidden_states is not None and self.shift_detector is not None:
                self.shift_detector.add_reference(hidden_states[i])

        q_hat = self.calib_db.compute_quantile(self.alpha)
        logger.info(
            f"Calibration complete. q_hat({1-self.alpha:.0%}) = {q_hat:.4f} "
            f"(n={self.n_calibration_points})"
        )

    def predict_set(
        self,
        query: str,
        candidate_answers: List[str],
        hidden_states: Optional[List[np.ndarray]] = None,
        return_diagnostics: bool = False,
    ) -> Tuple[List[str], Dict[str, Any]]:
        """
        Generate a conformal prediction set for the query.

        Parameters
        ----------
        query : str
            Test query.
        candidate_answers : list of str
            Model-generated candidate answers to include/exclude.
        hidden_states : list of np.ndarray or None
            Hidden states for shift detection.
        return_diagnostics : bool
            If True, include diagnostic info in the returned dict.

        Returns
        -------
        prediction_set : list of str
            Subset of candidates with valid coverage certificate.
        diagnostics : dict
            {shift_detected, mmd2, q_hat, n_calib, scores, alpha}
        """
        self.n_queries += 1
        diag: Dict[str, Any] = {"alpha": self.alpha}

        # 1. Detect distribution shift
        shift_detected = False
        mmd2 = 0.0
        if self.shift_detector is not None and hidden_states is not None:
            ref_states = np.array(
                self.shift_detector.reference_states
            ) if self.shift_detector.reference_states else None

            if ref_states is not None and len(ref_states) >= 10:
                test_states = np.array(hidden_states)
                shift_detected, mmd2, _ = self.shift_detector.detect_shift(
                    ref_states, test_states
                )
                if shift_detected:
                    self.n_shifts_detected += 1

        # 2. Determine conformal quantile
        if shift_detected:
            # Adaptive: use only the most recent stable window (last 30 examples)
            stable_db = self.calib_db.get_stable_subset(
                shift_start_idx=max(0, len(self.calib_db) - 30),
                min_size=20,
            )
            q_hat = stable_db.compute_quantile(self.alpha)
            logger.info(f"Adaptive recalibration: q_hat={q_hat:.4f} from {len(stable_db)} stable points")
        else:
            q_hat = self.calib_db.compute_quantile(self.alpha)

        # 3. Compute nonconformity scores for each candidate
        nc_scores = [self.nonconformity_fn(query, ans) for ans in candidate_answers]

        # 4. Build prediction set: include answers with score ≤ q_hat
        prediction_set = [
            ans for ans, sc in zip(candidate_answers, nc_scores)
            if sc <= q_hat
        ]

        # If prediction set is empty (q_hat too tight), include minimum-score answer
        if not prediction_set and candidate_answers:
            best_idx = int(np.argmin(nc_scores))
            prediction_set = [candidate_answers[best_idx]]
            logger.warning("Prediction set was empty; falling back to best-score answer.")

        diag.update({
            "shift_detected": shift_detected,
            "mmd2": mmd2,
            "q_hat": q_hat,
            "n_calib": len(self.calib_db),
            "nc_scores": nc_scores,
            "n_in_set": len(prediction_set),
        })

        return prediction_set, diag

    def update_with_feedback(self, query: str, true_answer: str, weight: float = 1.0) -> None:
        """
        Online update: add a new ground-truth calibration point.
        Enables continual calibration as queries are processed.
        """
        score = self.nonconformity_fn(query, true_answer)
        self.calib_db.add(score, weight=weight)
        self.n_calibration_points += 1

    def record_coverage(self, true_answer: str, prediction_set: List[str]) -> bool:
        """Track empirical coverage (for evaluation)."""
        covered = true_answer in prediction_set
        self.coverage_history.append(covered)
        return covered

    @property
    def empirical_coverage(self) -> float:
        if not self.coverage_history:
            return float("nan")
        return float(np.mean(self.coverage_history))

    @property
    def empirical_efficiency(self) -> float:
        """Average prediction set size (smaller is better)."""
        # Tracked externally by evaluation code
        return float("nan")

    def summary(self) -> dict:
        return {
            "alpha": self.alpha,
            "n_calibration": self.n_calibration_points,
            "n_queries": self.n_queries,
            "n_shifts_detected": self.n_shifts_detected,
            "shift_rate": self.n_shifts_detected / max(self.n_queries, 1),
            "empirical_coverage": self.empirical_coverage,
            "q_hat_current": self.calib_db.compute_quantile(self.alpha),
        }
