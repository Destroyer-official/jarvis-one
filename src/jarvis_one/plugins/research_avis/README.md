# research_avis

**Purpose:** deterministic verification and drift/halting math from the AGI
project.
**Engine:** `engine/` (e-process, adaptive conformal prediction, MMD detector,
metrics, self-contained experiments).
**Status:** engine vendored; tool adapter is Phase 6.
**Planned tools:** `verify_claim`, `drift_check`, `halt_decision`.
**Source:** `AGI/AVIS`.

The engine is pure NumPy/SciPy and must remain importable without the AI stack.
