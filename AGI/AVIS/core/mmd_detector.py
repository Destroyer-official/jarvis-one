"""
AVIS Core Module 2: MMD-Based Distribution Shift Detector
==========================================================
Detects when the LLM's output distribution has shifted enough
to invalidate the current conformal calibration set.

Uses linear-time Maximum Mean Discrepancy via Random Fourier Features.

Theoretical basis:
  - Gretton et al. (2012): A kernel two-sample test, JMLR
  - Rahimi & Recht (2007): Random features for large-scale kernel machines
  - López-Paz & Oquab (2017): Revisiting classifier two-sample tests

Time complexity: O(n * D) where n = calibration set size, D = RFF features
"""

import numpy as np
from typing import List, Optional, Tuple
import logging

logger = logging.getLogger(__name__)


class LinearMMDDetector:
    """
    Linear-time MMD-based distribution shift detector.

    Computes MMD² between a reference calibration set of hidden states
    and new test hidden states using Random Fourier Feature approximation.

    Parameters
    ----------
    n_rff : int
        Number of Random Fourier Features. Higher = more accurate. Default 500.
    bandwidth : float or 'median'
        RBF kernel bandwidth. 'median' uses the median heuristic. Default 'median'.
    significance : float
        Significance level for the permutation test. Default 0.05.
    n_permutations : int
        Number of permutations for the threshold bootstrap. Default 200.
    """

    def __init__(
        self,
        n_rff: int = 500,
        bandwidth: float | str = "median",
        significance: float = 0.05,
        n_permutations: int = 200,
        random_state: int = 42,
    ):
        self.n_rff = n_rff
        self.bandwidth = bandwidth
        self.significance = significance
        self.n_permutations = n_permutations
        self.rng = np.random.RandomState(random_state)

        # RFF parameters (set on first call)
        self._omega: Optional[np.ndarray] = None   # (d, n_rff)
        self._b: Optional[np.ndarray] = None        # (n_rff,)
        self._threshold: Optional[float] = None
        self._sigma: Optional[float] = None

    def _init_rff(self, d: int, sigma: float) -> None:
        """Initialize Random Fourier Feature parameters."""
        self._sigma = sigma
        self._omega = self.rng.randn(d, self.n_rff) / sigma
        self._b = self.rng.uniform(0, 2 * np.pi, self.n_rff)
        logger.debug(f"RFF initialized: d={d}, n_rff={self.n_rff}, sigma={sigma:.4f}")

    def _phi(self, x: np.ndarray) -> np.ndarray:
        """
        Compute RFF embedding φ(x) = sqrt(2/D) * cos(ω^T x + b).
        x: (d,) → returns (n_rff,)
        """
        return np.sqrt(2.0 / self.n_rff) * np.cos(self._omega.T @ x + self._b)

    def _mean_embedding(self, X: np.ndarray) -> np.ndarray:
        """
        Compute mean kernel embedding: μ_P = E_{x~P}[φ(x)]
        X: (n, d) → returns (n_rff,)
        """
        embeddings = np.array([self._phi(X[i]) for i in range(len(X))])
        return embeddings.mean(axis=0)

    def compute_mmd2(self, X: np.ndarray, Y: np.ndarray) -> float:
        """
        Compute the squared MMD² between distributions P (from X) and Q (from Y).

        MMD²(P, Q) = ||μ_P - μ_Q||² ≈ ||Ê[φ(x)] - Ê[φ(y)]||²

        Parameters
        ----------
        X : np.ndarray of shape (n, d)
            Samples from reference distribution P (calibration hidden states).
        Y : np.ndarray of shape (m, d)
            Samples from test distribution Q (new context hidden states).

        Returns
        -------
        float : MMD² value ≥ 0. Larger = more shift detected.
        """
        assert X.ndim == 2 and Y.ndim == 2, "Inputs must be 2D arrays"
        assert X.shape[1] == Y.shape[1], "Feature dimensions must match"
        d = X.shape[1]

        # Set bandwidth using median heuristic if not given
        if self.bandwidth == "median":
            all_data = np.vstack([X, Y])
            # Sample 500 pairs to estimate pairwise distances efficiently
            n_sample = min(500, len(all_data))
            idx = self.rng.choice(len(all_data), n_sample, replace=False)
            subsample = all_data[idx]
            dists = np.linalg.norm(
                subsample[:, None, :] - subsample[None, :, :], axis=2
            )
            sigma = float(np.median(dists[dists > 0]))
            if sigma < 1e-8:
                sigma = 1.0
        else:
            sigma = float(self.bandwidth)

        # Initialize RFF if needed or sigma changed
        if self._omega is None or abs(sigma - (self._sigma or 0)) > 1e-8:
            self._init_rff(d, sigma)

        # Compute mean embeddings
        mu_X = self._mean_embedding(X)
        mu_Y = self._mean_embedding(Y)

        # MMD² = ||μ_P - μ_Q||²
        diff = mu_X - mu_Y
        return float(np.dot(diff, diff))

    def fit_threshold(
        self, X_ref: np.ndarray, n_permutations: Optional[int] = None
    ) -> float:
        """
        Estimate the null MMD² threshold via a permutation test.

        Under H_0 (X and Y from same distribution), the MMD² statistic
        follows a null distribution approximated by permutations.

        Parameters
        ----------
        X_ref : np.ndarray of shape (n, d)
            Reference calibration dataset.
        n_permutations : int, optional
            Override the number of permutations.

        Returns
        -------
        float : MMD² threshold; values above this indicate shift at `significance` level.
        """
        n_perms = n_permutations or self.n_permutations
        n = len(X_ref)
        null_mmds = []

        split = n // 2
        for _ in range(n_perms):
            # Permute indices randomly
            perm = self.rng.permutation(n)
            A = X_ref[perm[:split]]
            B = X_ref[perm[split:]]
            null_mmds.append(self.compute_mmd2(A, B))

        self._threshold = float(np.quantile(null_mmds, 1 - self.significance))
        logger.info(
            f"MMD threshold fitted: τ = {self._threshold:.6f} "
            f"at significance = {self.significance} "
            f"from {n_perms} permutations on n={n} samples"
        )
        return self._threshold

    def detect_shift(
        self, X_ref: np.ndarray, X_test: np.ndarray
    ) -> Tuple[bool, float, float]:
        """
        Test whether X_test comes from a different distribution than X_ref.

        Parameters
        ----------
        X_ref : np.ndarray of shape (n, d)
            Reference calibration set (rolling window of hidden states).
        X_test : np.ndarray of shape (m, d)
            New hidden states from current context.

        Returns
        -------
        shift_detected : bool
            True if distribution shift is detected at `significance` level.
        mmd2_stat : float
            The observed MMD² statistic.
        threshold : float
            The threshold used for decision.
        """
        # Fit threshold on the reference set if not done
        if self._threshold is None:
            self.fit_threshold(X_ref)

        mmd2 = self.compute_mmd2(X_ref, X_test)
        shift = mmd2 > self._threshold

        if shift:
            logger.info(
                f"Distribution shift detected: MMD²={mmd2:.6f} > τ={self._threshold:.6f}"
            )
        else:
            logger.debug(
                f"No shift: MMD²={mmd2:.6f} ≤ τ={self._threshold:.6f}"
            )

        return shift, mmd2, self._threshold


class HiddenStateMonitor:
    """
    Monitors LLM hidden states across context chunks and issues shift alerts.

    Maintains a rolling window of reference hidden states and
    compares each new context window against the reference.
    """

    def __init__(
        self,
        window_size: int = 50,
        shift_level: float = 0.05,
        n_rff: int = 500,
    ):
        self.window_size = window_size
        self.detector = LinearMMDDetector(
            significance=shift_level, n_rff=n_rff
        )
        self.reference_states: List[np.ndarray] = []
        self.shift_count: int = 0
        self.total_queries: int = 0

    def add_reference(self, hidden_state: np.ndarray) -> None:
        """Add a calibration hidden state to the reference window."""
        self.reference_states.append(hidden_state)
        if len(self.reference_states) > self.window_size:
            self.reference_states.pop(0)
        # Reset fitted threshold when reference changes significantly
        if len(self.reference_states) % 10 == 0:
            self.detector._threshold = None  # Force refit

    def check_new_context(
        self, new_hidden_states: List[np.ndarray]
    ) -> Tuple[bool, float]:
        """
        Check whether the new context hidden states represent a shift.

        Parameters
        ----------
        new_hidden_states : list of np.ndarray
            Hidden states from the current query context.

        Returns
        -------
        shift_detected : bool
        mmd2_stat : float
        """
        self.total_queries += 1

        if len(self.reference_states) < 10:
            # Not enough reference data
            return False, 0.0

        X_ref = np.array(self.reference_states)
        X_test = np.array(new_hidden_states)

        shift, mmd2, _ = self.detector.detect_shift(X_ref, X_test)
        if shift:
            self.shift_count += 1

        return shift, mmd2

    @property
    def shift_rate(self) -> float:
        """Fraction of queries where shift was detected."""
        if self.total_queries == 0:
            return 0.0
        return self.shift_count / self.total_queries
