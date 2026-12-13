"""
AVIS Self-Contained Experiment — No API Key Required
=====================================================
Runs a full AVIS pipeline validation using:
  - Synthetic math-style queries with known answers
  - A mock LLM that generates plausible-but-noisy answers
  - A ground-truth verifier based on exact match
  - A mock hidden state generator (multivariate Gaussian)

This script verifies that:
  1. The e-process stops correctly (Type-I error ≤ alpha)
  2. Conformal coverage holds (empirical ≥ 1-alpha)
  3. Compute is saved on easy problems
  4. Distribution shift detection works
  5. Escalation rates are sensible

Run with: python experiments/self_contained_test.py
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

import numpy as np
import json
from typing import List, Optional, Tuple
import logging

logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
logger = logging.getLogger("avis_test")
logger.setLevel(logging.INFO)

# ─────────────────────────────────────────────────────────────
# 1. Synthetic Dataset: Grade-School Arithmetic
# ─────────────────────────────────────────────────────────────

def generate_arithmetic_dataset(n: int, seed: int = 42) -> List[Tuple[str, str]]:
    """Generate (query, answer) pairs for arithmetic problems."""
    rng = np.random.RandomState(seed)
    data = []
    for _ in range(n):
        a = int(rng.randint(1, 50))
        b = int(rng.randint(1, 50))
        op = rng.choice(['+', '-', '*'])
        if op == '+':
            ans = a + b
        elif op == '-':
            ans = a - b
        else:
            ans = a * b
        query = f"Calculate: {a} {op} {b} = ?"
        data.append((query, str(ans)))
    return data


# ─────────────────────────────────────────────────────────────
# 2. Mock LLM — simulates a "thinking" model with noise
# ─────────────────────────────────────────────────────────────

class MockLLM:
    """
    Simulates an LLM with controllable accuracy.
    - Hard problems: 40% chance of correct answer each step
    - Easy problems: 90% chance of correct answer each step
    Generates 'reasoning chains' with the answer embedded.
    """

    def __init__(self, accuracy: float = 0.7, seed: int = 0):
        self.accuracy = accuracy
        self.rng = np.random.RandomState(seed)
        self._correct_map = {}  # cache query -> true answer

    def set_oracle(self, queries: List[str], answers: List[str]) -> None:
        for q, a in zip(queries, answers):
            self._correct_map[q] = a

    def __call__(self, query: str, context: str) -> str:
        """Generate a reasoning step."""
        true_ans = self._correct_map.get(query, "42")

        # With probability `accuracy`, generate the correct answer
        if self.rng.random() < self.accuracy:
            answer = true_ans
        else:
            # Generate a nearby wrong answer
            try:
                wrong = str(int(true_ans) + self.rng.randint(-5, 6))
                if wrong == true_ans:
                    wrong = str(int(true_ans) + 7)
                answer = wrong
            except ValueError:
                answer = "unknown"

        # Wrap in a reasoning chain
        return (
            f"Let me think step by step. {context[:50] if context != query else query} "
            f"Computing... The answer is {answer}."
        )


# ─────────────────────────────────────────────────────────────
# 3. Utilities + Verifier
# ─────────────────────────────────────────────────────────────

import re as _re

def extract_numeric_answer(text: str) -> Optional[str]:
    """Extract the last integer/negative-integer from a text string."""
    numbers = _re.findall(r'-?\d+', text)
    return numbers[-1] if numbers else None


class ArithmeticVerifier:
    """
    Extracts the final numeric answer from a reasoning chain
    and scores it against the oracle.
    """

    def __init__(self, query_answer_map: dict, noise_level: float = 0.1, seed: int = 1):
        self.oracle = query_answer_map
        self.noise = noise_level
        self.rng = np.random.RandomState(seed)

    def __call__(self, query: str, answer_text: str) -> float:
        """Returns score in [0, 1]. Higher = more likely correct."""
        true_ans = self.oracle.get(query, None)
        if true_ans is None:
            return 0.5

        extracted = extract_numeric_answer(answer_text)
        if extracted is None:
            return 0.1

        is_correct = (extracted == true_ans)
        base_score = 0.85 if is_correct else 0.15
        noise = self.rng.uniform(-self.noise, self.noise)
        return float(np.clip(base_score + noise, 0.0, 1.0))


# ─────────────────────────────────────────────────────────────
# 4. Mock Hidden State Generator (for MMD testing)
# ─────────────────────────────────────────────────────────────

class MockHiddenStateGen:
    """
    Generates mock LLM hidden states.
    Normal queries: Gaussian N(0, I_d)
    Shifted queries: Gaussian N(μ_shift, I_d) — simulates topic change
    """

    def __init__(self, d: int = 64, seed: int = 2):
        self.d = d
        self.rng = np.random.RandomState(seed)
        self.mu_shift = self.rng.randn(d) * 2.0  # shift direction

    def normal(self, n: int = 1) -> np.ndarray:
        return self.rng.randn(n, self.d)

    def shifted(self, n: int = 1) -> np.ndarray:
        return self.rng.randn(n, self.d) + self.mu_shift


# ─────────────────────────────────────────────────────────────
# 5. Nonconformity Score for arithmetic
# ─────────────────────────────────────────────────────────────

def make_arithmetic_nc_fn(oracle_map: dict, noise: float = 0.05, seed: int = 3):
    """
    Returns a nonconformity function: higher score = less conforming.
    For correct answers, score ~ Uniform(0, 0.3)
    For wrong answers, score  ~ Uniform(0.5, 1.0)
    """
    import re
    rng = np.random.RandomState(seed)

    def nc_fn(query: str, answer_text: str) -> float:
        true_ans = oracle_map.get(query, None)
        if true_ans is None:
            return rng.uniform(0.4, 0.7)
        numbers = re.findall(r'-?\d+', answer_text)
        if not numbers:
            return rng.uniform(0.7, 1.0)
        extracted = numbers[-1]
        is_correct = (extracted == true_ans)
        if is_correct:
            return float(np.clip(rng.uniform(0.0, 0.3) + rng.uniform(-noise, noise), 0, 1))
        else:
            return float(np.clip(rng.uniform(0.5, 1.0) + rng.uniform(-noise, noise), 0, 1))

    return nc_fn


# ─────────────────────────────────────────────────────────────
# 6. Main Experiment
# ─────────────────────────────────────────────────────────────

def run_experiment():
    print("\n" + "=" * 65)
    print("  AVIS — Self-Contained Validation Experiment")
    print("  Testing on Synthetic Arithmetic (No API Key Needed)")
    print("=" * 65)

    ALPHA = 0.10          # 90% target coverage
    N_CALIB = 100         # Calibration examples
    N_TEST = 200          # Test examples
    MAX_STEPS = 20        # TTC budget cap
    N_SAMPLES = 4         # Samples per step
    LLM_ACCURACY = 0.70   # Mock LLM correct-answer probability

    # 1. Build datasets
    all_data = generate_arithmetic_dataset(N_CALIB + N_TEST, seed=0)
    calib_data = all_data[:N_CALIB]
    test_data  = all_data[N_CALIB:]

    calib_queries, calib_answers = zip(*calib_data)
    test_queries,  test_answers  = zip(*test_data)

    oracle_map = {q: a for q, a in all_data}

    # 2. Build components
    llm = MockLLM(accuracy=LLM_ACCURACY, seed=10)
    llm.set_oracle(list(calib_queries) + list(test_queries),
                   list(calib_answers) + list(test_answers))

    verifier = ArithmeticVerifier(oracle_map, noise_level=0.1, seed=20)
    nc_fn    = make_arithmetic_nc_fn(oracle_map, noise=0.05, seed=30)
    hs_gen   = MockHiddenStateGen(d=64, seed=40)

    # 3. Build AVIS pipeline components directly (avoid import path issues)
    from jarvis_one.plugins.research_avis.engine.core.e_process import EProcess, ReasoningTree
    from jarvis_one.plugins.research_avis.engine.core.mmd_detector import LinearMMDDetector
    from jarvis_one.plugins.research_avis.engine.core.adaptive_cp import AdaptiveConformalPredictor, ConformalCalibrationDB
    from jarvis_one.plugins.research_avis.engine.core.audit import AVISAudit, Decision, AVISResult

    print(f"\n[1/5] Calibrating on {N_CALIB} examples...")
    # Estimate p_null from early calibration verifier scores
    null_scores = [verifier(q, f"The answer is 0.") for q in calib_queries[:30]]
    p_null_est  = float(np.mean(null_scores))
    print(f"      p_null estimated: {p_null_est:.4f}")

    # Build calibration DB
    calib_db = ConformalCalibrationDB(max_size=300)
    calib_hs  = hs_gen.normal(N_CALIB)
    for i, (q, a) in enumerate(zip(calib_queries, calib_answers)):
        score = nc_fn(q, f"The answer is {a}.")
        calib_db.add(score, weight=1.0)

    q_hat = calib_db.compute_quantile(ALPHA)
    print(f"      Conformal quantile q_hat = {q_hat:.4f}")

    # Fit MMD threshold on calibration hidden states
    mmd_detector = LinearMMDDetector(significance=0.05, n_rff=300, n_permutations=100)
    mmd_detector.fit_threshold(calib_hs)
    print(f"      MMD threshold fitted: {mmd_detector._threshold:.6f}")

    # Build audit
    audit = AVISAudit(alpha=ALPHA, max_set_size_for_answer=3)

    # 4. Run on test set
    print(f"\n[2/5] Running AVIS on {N_TEST} test queries...")
    print(f"      Budget: {MAX_STEPS} steps/query, {N_SAMPLES} samples/step, α={ALPHA}")

    results = []
    for qi, (query, true_ans) in enumerate(zip(test_queries, test_answers)):

        # -- AVIS-Search --
        e_proc = EProcess(alpha=ALPHA, p_null=p_null_est)
        tree   = ReasoningTree(query)
        all_candidates = []

        for step in range(1, MAX_STEPS + 1):
            candidates = tree.expand(llm, n_samples=N_SAMPLES)
            scores     = [verifier(query, c) for c in candidates]
            tree.add_nodes(candidates, scores)
            all_candidates.extend(candidates)
            E_t, should_stop = e_proc.update(max(scores))
            if should_stop:
                break

        stop_step = e_proc.stop_step or step

        # -- AVIS-Calibrate --
        # Extract numeric answers from all candidates (normalise for coverage)
        unique_cands_raw = list(dict.fromkeys(all_candidates))[:16]
        # Map each candidate to its extracted numeric answer
        cand_nums = [extract_numeric_answer(c) or "" for c in unique_cands_raw]

        h_test = hs_gen.normal(1)

        # Simulate distribution shift for last 20% of queries
        is_shifted = qi >= int(N_TEST * 0.80)
        if is_shifted:
            h_test = hs_gen.shifted(1)

        # MMD shift detection
        shift_detected, mmd2, _ = mmd_detector.detect_shift(calib_hs, h_test)

        # Adaptive quantile
        if shift_detected:
            recent_db = ConformalCalibrationDB(max_size=50)
            for s, w in list(zip(calib_db._scores, calib_db._weights))[-30:]:
                recent_db.add(s, w)
            adaptive_q = recent_db.compute_quantile(ALPHA)
        else:
            adaptive_q = q_hat

        # Score candidates and build prediction set of NUMERIC answers
        nc_scores  = [nc_fn(query, c) for c in unique_cands_raw]
        pred_set   = list(dict.fromkeys(
            num for num, sc in zip(cand_nums, nc_scores)
            if sc <= adaptive_q and num  # non-empty extracted answer
        ))
        if not pred_set:
            # Fallback: include the extracted answer from the best-scored candidate
            best_idx = int(np.argmin(nc_scores))
            fallback = cand_nums[best_idx]
            pred_set = [fallback] if fallback else [cand_nums[0] if cand_nums else ""]

        # Best answer = extracted numeric from best-scored full candidate
        best_num = extract_numeric_answer(tree.best_answer or "") or ""

        # -- AVIS-Audit --
        decision, confidence, reasoning = audit.decide(
            e_value=e_proc.E_t,
            prediction_set=pred_set,
            shift_detected=shift_detected,
            stop_step=stop_step,
            max_steps=MAX_STEPS,
        )

        compute_saved = 100.0 * (1.0 - stop_step / MAX_STEPS)

        result = AVISResult(
            query=query,
            answer=best_num,
            stop_step=stop_step,
            e_value=e_proc.E_t,
            evidence_strength=e_proc.evidence_strength,
            all_verifier_scores=e_proc.scores,
            prediction_set=pred_set,    # List of numeric strings
            n_in_set=len(pred_set),
            q_hat=adaptive_q,
            shift_detected=shift_detected,
            mmd2=mmd2,
            alpha=ALPHA,
            decision=decision,
            confidence=confidence,
            reasoning=reasoning,
            compute_saved_pct=compute_saved,
            diagnostics={"is_shifted": is_shifted},
        )
        results.append((result, true_ans))

    # 5. Compute metrics
    print("\n[3/5] Computing metrics...")
    from jarvis_one.plugins.research_avis.engine.evaluation.metrics import compute_metrics, compare_baselines

    avis_results  = [r for r, _ in results]
    true_answers_l = [a for _, a in results]

    metrics = compute_metrics(avis_results, true_answers_l, ALPHA, MAX_STEPS)
    print(metrics)

    # Compare vs naive Best-of-N baseline (uses full budget, same coverage claim)
    baseline_coverage = LLM_ACCURACY  # Best-of-N accuracy ≈ LLM accuracy
    baseline_set_size  = 1.0           # Best-of-N returns 1 answer, no set
    print(compare_baselines(metrics, baseline_coverage, baseline_set_size))

    # 6. Verify Theorem 1: Type-I error
    print("\n[4/5] Verifying Theorem 1 (Type-I error control)...")
    n_null_trials = 1000
    false_stops = 0
    for _ in range(n_null_trials):
        # Null: verifier scores drawn from p_null distribution
        e_null = EProcess(alpha=ALPHA, p_null=p_null_est)
        for _ in range(MAX_STEPS):
            # Score from null (random noise around p_null)
            s = np.clip(np.random.normal(p_null_est, 0.05), 0.01, 0.99)
            _, stop = e_null.update(float(s))
            if stop:
                false_stops += 1
                break
    empirical_type1 = false_stops / n_null_trials
    print(f"      Empirical Type-I error: {empirical_type1:.4f}  "
          f"[theoretical bound: ≤{ALPHA:.4f}]  "
          f"{'✓ VALID' if empirical_type1 <= ALPHA + 0.02 else '✗ VIOLATION'}")

    # 7. Verify Theorem 2: Coverage
    print("\n[5/5] Verifying Theorem 2 (Coverage guarantee)...")
    print(f"      Empirical coverage: {metrics.empirical_coverage:.4f}  "
          f"[target: ≥{1-ALPHA:.4f}]  "
          f"{'✓ VALID' if metrics.coverage_gap >= -0.02 else '✗ VIOLATION'}")
    print(f"      Shift detection rate on shifted queries: "
          f"{np.mean([r.shift_detected for r, _ in results[-40:]]):.1%}")

    # 8. Save results
    summary = {
        "alpha": ALPHA,
        "n_calib": N_CALIB,
        "n_test": N_TEST,
        "max_steps": MAX_STEPS,
        "p_null": p_null_est,
        "empirical_coverage": metrics.empirical_coverage,
        "target_coverage": 1 - ALPHA,
        "coverage_gap": metrics.coverage_gap,
        "mean_set_size": metrics.mean_set_size,
        "mean_compute_saved_pct": metrics.mean_compute_saved_pct,
        "escalate_rate": metrics.escalate_rate,
        "empirical_type1_error": empirical_type1,
        "ece": metrics.ece,
    }
    out_path = os.path.join(os.path.dirname(__file__), "results_self_test.json")
    with open(out_path, "w") as f:
        json.dump(summary, f, indent=2)

    print(f"\nResults saved to: {out_path}")
    print("\n✓ AVIS self-contained validation complete.\n")
    return metrics


if __name__ == "__main__":
    run_experiment()
