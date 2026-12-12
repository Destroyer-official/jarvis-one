"""
AVIS: Anytime-Valid Inference Supervision for Language Models
=============================================================
A theoretically-grounded framework providing certified uncertainty
over LLM test-time reasoning chains.

Components:
  - core.e_process       : Martingale-based anytime-valid stopping
  - core.mmd_detector    : Linear-time MMD drift detection
  - core.adaptive_cp     : Context-adaptive conformal prediction
  - core.audit           : Escalation decision logic
  - calibration.*        : Offline/online calibration tools
  - evaluation.*         : Benchmark runners and metrics
"""

__version__ = "0.1.0"
__author__ = "Vanguard AGI Synthesis Team"
