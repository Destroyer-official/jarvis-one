"""
AVIS Evaluation Metrics
========================
Computes coverage, efficiency, compute savings, and calibration metrics.

Key metrics:
  - Empirical Coverage   : fraction of queries where y* ∈ Ĉ(x)
  - Efficiency           : mean |Ĉ(x)| (smaller = sharper guarantees)
  - Compute Savings      : mean % TTC budget saved vs fixed max_steps
  - Escalation Precision : fraction of escalations that are genuinely hard
  - ECE                  : Expected Calibration Error
"""

import numpy as np
from typing import List, Optional, Dict, Any
from dataclasses import dataclass


@dataclass
class AVISMetrics:
    """Container for all AVIS evaluation metrics."""
    # Coverage
    empirical_coverage: float          # Should be ≥ 1-alpha
    target_coverage: float             # 1-alpha (theoretical lower bound)
    coverage_gap: float                # empirical - target (should be ≥ 0)

    # Efficiency
    mean_set_size: float               # Mean |Ĉ(x)|
    fraction_singleton: float          # Fraction of queries with |Ĉ|=1
    fraction_empty: float              # Fraction of queries with |Ĉ|=0 (bad)

    # Compute
    mean_compute_saved_pct: float      # Mean TTC budget saved
    mean_stop_step: float              # Mean steps before stopping
    max_steps: int                     # Budget cap used

    # Decisions
    answer_rate: float                 # Fraction ANSWER decisions
    flagged_rate: float                # Fraction ANSWER_FLAGGED
    escalate_rate: float               # Fraction ESCALATE

    # Shift detection
    shift_rate: float                  # Fraction of queries with shift detected

    # Calibration
    ece: float                         # Expected calibration error

    def __str__(self) -> str:
        lines = [
            "=" * 60,
            "AVIS Evaluation Metrics",
            "=" * 60,
            f"  Coverage (empirical) : {self.empirical_coverage:.3f}  "
            f"[target: ≥{self.target_coverage:.3f}]  "
            f"{'✓' if self.coverage_gap >= -0.01 else '✗ VIOLATION'}",
            f"  Efficiency (|Ĉ| mean): {self.mean_set_size:.2f}  "
            f"(singletons: {self.fraction_singleton:.1%})",
            f"  Compute saved        : {self.mean_compute_saved_pct:.1f}%  "
            f"(mean stop: step {self.mean_stop_step:.1f}/{self.max_steps})",
            f"  Decision rates       : ANSWER={self.answer_rate:.1%}  "
            f"FLAGGED={self.flagged_rate:.1%}  "
            f"ESCALATE={self.escalate_rate:.1%}",
            f"  Distribution shifts  : {self.shift_rate:.1%} of queries",
            f"  ECE                  : {self.ece:.4f}",
            "=" * 60,
        ]
        return "\n".join(lines)


def compute_metrics(
    results: list,                         # List[AVISResult]
    true_answers: List[str],
    alpha: float,
    max_steps: int,
) -> AVISMetrics:
    """
    Compute all AVIS metrics from a list of results and ground-truth answers.

    Parameters
    ----------
    results : list of AVISResult
    true_answers : list of str
    alpha : float — target miscoverage level
    max_steps : int — the budget cap used during search

    Returns
    -------
    AVISMetrics
    """
    from AVIS.core.audit import Decision

    n = len(results)
    assert n == len(true_answers), "Length mismatch: results vs true_answers"

    # ---- Coverage ----
    # prediction_set now contains extracted numeric strings; true_answers also numeric strings
    covered = [
        true_answers[i].strip() in [s.strip() for s in results[i].prediction_set]
        for i in range(n)
    ]
    emp_cov = float(np.mean(covered))

    # ---- Efficiency ----
    set_sizes = [r.n_in_set for r in results]
    mean_set = float(np.mean(set_sizes))
    frac_single = float(np.mean([s == 1 for s in set_sizes]))
    frac_empty = float(np.mean([s == 0 for s in set_sizes]))

    # ---- Compute ----
    compute_saved = [r.compute_saved_pct for r in results]
    stop_steps = [r.stop_step for r in results]

    # ---- Decisions ----
    decisions = [r.decision for r in results]
    answer_rate = float(np.mean([d == Decision.ANSWER for d in decisions]))
    flagged_rate = float(np.mean([d == Decision.ANSWER_FLAGGED for d in decisions]))
    escalate_rate = float(np.mean([d == Decision.ESCALATE for d in decisions]))

    # ---- Shifts ----
    shift_rate = float(np.mean([r.shift_detected for r in results]))

    # ---- ECE ----
    # Group by e-value quartiles and compute calibration error
    e_values = np.array([r.e_value for r in results])
    actual_correct = np.array([
        results[i].answer.strip() == true_answers[i].strip()
        for i in range(n)
    ], dtype=float)

    ece = _compute_ece(e_values, actual_correct, n_bins=10)

    return AVISMetrics(
        empirical_coverage=emp_cov,
        target_coverage=1.0 - alpha,
        coverage_gap=emp_cov - (1.0 - alpha),
        mean_set_size=mean_set,
        fraction_singleton=frac_single,
        fraction_empty=frac_empty,
        mean_compute_saved_pct=float(np.mean(compute_saved)),
        mean_stop_step=float(np.mean(stop_steps)),
        max_steps=max_steps,
        answer_rate=answer_rate,
        flagged_rate=flagged_rate,
        escalate_rate=escalate_rate,
        shift_rate=shift_rate,
        ece=ece,
    )


def _compute_ece(
    e_values: np.ndarray,
    correct: np.ndarray,
    n_bins: int = 10,
) -> float:
    """
    Expected Calibration Error using e-value as proxy confidence.

    We normalize e-values to [0,1] as a confidence proxy and
    compute ECE via equal-width binning.
    """
    # Normalize e-values to [0,1] using sigmoid-like mapping
    from scipy.special import expit
    confidence = expit(np.log(np.clip(e_values, 1e-6, 1e6)) / 3.0)

    bin_boundaries = np.linspace(0, 1, n_bins + 1)
    ece = 0.0
    for i in range(n_bins):
        lo, hi = bin_boundaries[i], bin_boundaries[i + 1]
        mask = (confidence >= lo) & (confidence < hi)
        if mask.sum() == 0:
            continue
        bin_conf = confidence[mask].mean()
        bin_acc = correct[mask].mean()
        ece += mask.sum() / len(correct) * abs(bin_conf - bin_acc)
    return float(ece)


def compare_baselines(
    avis_metrics: AVISMetrics,
    baseline_coverage: float,
    baseline_mean_set: float,
    baseline_compute: float = 0.0,  # baselines use full budget
) -> str:
    """Print a comparison table between AVIS and a baseline method."""
    lines = [
        "\n" + "=" * 70,
        f"{'Metric':<30} {'Baseline':>15} {'AVIS':>15} {'Δ':>10}",
        "=" * 70,
        f"{'Coverage':<30} {baseline_coverage:>14.3f} "
        f"{avis_metrics.empirical_coverage:>14.3f} "
        f"{avis_metrics.empirical_coverage - baseline_coverage:>+9.3f}",
        f"{'Mean Set Size':<30} {baseline_mean_set:>14.2f} "
        f"{avis_metrics.mean_set_size:>14.2f} "
        f"{avis_metrics.mean_set_size - baseline_mean_set:>+9.2f}",
        f"{'Compute Saved (%)':<30} {baseline_compute:>14.1f} "
        f"{avis_metrics.mean_compute_saved_pct:>14.1f} "
        f"{avis_metrics.mean_compute_saved_pct - baseline_compute:>+9.1f}",
        f"{'Escalation Rate':<30} {'N/A':>15} "
        f"{avis_metrics.escalate_rate:>14.1%} {'':>10}",
        f"{'ECE':<30} {'N/A':>15} "
        f"{avis_metrics.ece:>14.4f} {'':>10}",
        "=" * 70,
    ]
    return "\n".join(lines)
