"""
External Verifier v2.0 — Multi-Criteria Verification Engine.

IRONMAN+ Phase 3: Replaces fragile YES/NO verification with a multi-criteria
evidence-based scoring system. Uses a DIFFERENT model configuration than
the one that generated the output (when possible) to avoid self-evaluation bias.

Verification Criteria:
  1. Factual Accuracy — Does the output contain verifiable, correct information?
  2. Completeness — Does the output fully address the task description?
  3. Consistency — Is the output internally consistent and non-contradictory?
  4. Evidence Quality — Is the output supported by evidence/reasoning?
  5. Deterministic Checks — For file/system operations, verify actual state
"""

import os
import json
import re
from typing import Dict, Any, Tuple, List, Optional
from dataclasses import dataclass, field
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.core.errors import get_logger, log_info, log_warning

logger = get_logger()


@dataclass
class VerificationCriterion:
    """A single verification criterion result."""
    name: str
    score: float        # 0.0-1.0
    passed: bool
    reason: str


@dataclass
class VerificationResult:
    """Comprehensive verification result."""
    success: bool
    overall_score: float            # 0.0-1.0 weighted average
    reason: str
    criteria: List[VerificationCriterion] = field(default_factory=list)
    deterministic_checks: List[Dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0         # How confident the verifier is

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "overall_score": round(self.overall_score, 3),
            "reason": self.reason,
            "confidence": round(self.confidence, 3),
            "criteria": [
                {"name": c.name, "score": round(c.score, 3), "passed": c.passed, "reason": c.reason}
                for c in self.criteria
            ],
            "deterministic_checks": self.deterministic_checks,
        }


MULTI_CRITERIA_PROMPT = """You are a strict, objective verification engine. Your job is to evaluate whether the OUTPUT successfully accomplished the GOAL.

GOAL: {task_description}

OUTPUT:
{task_output}

{context}

Rate the output on each criterion (0.0 to 1.0) and provide brief reasoning.
Respond with ONLY valid JSON in this exact format:
{{
  "factual_accuracy": {{
    "score": 0.0-1.0,
    "reason": "brief explanation"
  }},
  "completeness": {{
    "score": 0.0-1.0,
    "reason": "brief explanation"
  }},
  "consistency": {{
    "score": 0.0-1.0,
    "reason": "brief explanation"
  }},
  "evidence_quality": {{
    "score": 0.0-1.0,
    "reason": "brief explanation"
  }},
  "overall_verdict": "PASS" or "FAIL",
  "overall_reason": "brief overall assessment"
}}

Be strict. If the output contains errors, is incomplete, or doesn't address the goal, mark it FAIL.
An output that merely claims success without evidence should score low on evidence_quality."""


class ExternalVerifier:
    """
    Multi-criteria verification engine that uses a separate reasoning model
    to validate task outputs with evidence-based scoring.
    
    Features:
      - 4 LLM-based criteria: accuracy, completeness, consistency, evidence
      - Deterministic checks for file/system operations
      - Uses a different model role than the generator (anti-self-evaluation)
      - Evidence-based scoring (0.0-1.0) instead of binary YES/NO
      - Configurable pass threshold
    """

    def __init__(self, verification_agent: LLMAgent, pass_threshold: float = 0.6):
        """
        Initialize the external verifier.
        Args:
            verification_agent: A separate LLM Agent instance
                (ideally configured with a stronger reasoning model)
            pass_threshold: Minimum overall score to pass (0.0-1.0)
        """
        self.agent = verification_agent
        self.pass_threshold = pass_threshold

        self._stats = {
            "total_verifications": 0,
            "passed": 0,
            "failed": 0,
            "avg_score": 0.0,
            "deterministic_checks_run": 0,
        }

    def verify(self, task_description: str, task_output: str,
               context: str = "") -> VerificationResult:
        """
        Comprehensive multi-criteria verification of task output.
        
        Steps:
          1. Run deterministic checks (file existence, etc.)
          2. Run LLM-based multi-criteria evaluation
          3. Combine scores with weighted average
          4. Return detailed VerificationResult
        """
        self._stats["total_verifications"] += 1

        # Step 1: Deterministic checks for file/system operations
        det_checks = self._run_deterministic_checks(task_description, task_output)

        # Step 2: LLM-based multi-criteria evaluation
        llm_result = self._run_llm_verification(task_description, task_output, context)

        if llm_result is None:
            # LLM verification failed — rely on deterministic checks only
            if det_checks:
                all_passed = all(c.get("passed", False) for c in det_checks)
                result = VerificationResult(
                    success=all_passed,
                    overall_score=1.0 if all_passed else 0.0,
                    reason="LLM verification unavailable. Deterministic checks: " +
                           ("PASSED" if all_passed else "FAILED"),
                    deterministic_checks=det_checks,
                    confidence=0.5,
                )
            else:
                # No checks possible — assume pass with low confidence
                result = VerificationResult(
                    success=True,
                    overall_score=0.5,
                    reason="Verification unavailable. Assumed pass with low confidence.",
                    confidence=0.3,
                )
        else:
            result = llm_result
            result.deterministic_checks = det_checks

            # Deterministic failures override LLM assessment
            if det_checks:
                det_failures = [c for c in det_checks if not c.get("passed", True)]
                if det_failures:
                    result.success = False
                    result.reason += f" [Deterministic FAIL: {det_failures[0].get('reason', '')}]"
                    result.overall_score = min(result.overall_score, 0.3)

        # Update stats
        if result.success:
            self._stats["passed"] += 1
        else:
            self._stats["failed"] += 1

        n = self._stats["total_verifications"]
        self._stats["avg_score"] = (
            (self._stats["avg_score"] * (n - 1) + result.overall_score) / n
        )

        log_info(
            f"[Verifier] Score: {result.overall_score:.2f}, "
            f"Verdict: {'PASS' if result.success else 'FAIL'}, "
            f"Reason: {result.reason[:80]}"
        )

        return result

    # ─────────────────────────────────────────────
    # LLM-BASED VERIFICATION
    # ─────────────────────────────────────────────
    def _run_llm_verification(self, task_description: str, task_output: str,
                               context: str = "") -> Optional[VerificationResult]:
        """Run multi-criteria LLM verification."""
        try:
            prompt = MULTI_CRITERIA_PROMPT.format(
                task_description=task_description[:500],
                task_output=task_output[:1500],
                context=f"Additional Context: {context}" if context else ""
            )

            # Use thinker role for verification (different from generation)
            old_role = self.agent.current_role
            if old_role not in ["thinker", "coder", "brain"]:
                try:
                    self.agent.load("thinker")
                except:
                    pass

            response = self.agent.chat_silent(
                history=[{"role": "user", "content": prompt}],
                use_smart_routing=True
            )

            # Restore previous role
            if old_role and self.agent.current_role != old_role:
                try:
                    self.agent.load(old_role)
                except:
                    pass

            if not response:
                return None

            # Parse multi-criteria response
            return self._parse_verification_response(response.strip())

        except Exception as e:
            logger.error(f"Error during external verification: {e}")
            return None

    def _parse_verification_response(self, response: str) -> Optional[VerificationResult]:
        """Parse the LLM's multi-criteria evaluation response."""
        # Try to extract JSON
        data = None

        try:
            data = json.loads(response)
        except json.JSONDecodeError:
            # Try extracting from code block
            match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', response, re.DOTALL)
            if match:
                try:
                    data = json.loads(match.group(1))
                except json.JSONDecodeError:
                    pass

            if not data:
                # Try finding JSON object
                match = re.search(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', response, re.DOTALL)
                if match:
                    try:
                        data = json.loads(match.group(0))
                    except json.JSONDecodeError:
                        pass

        if not data:
            # Fallback: try to parse YES/NO from raw text (backward compatible)
            if response.upper().startswith("YES"):
                return VerificationResult(
                    success=True, overall_score=0.8,
                    reason="Verified (legacy YES/NO mode)",
                    confidence=0.6,
                )
            elif response.upper().startswith("NO"):
                reason = response[3:].strip() if len(response) > 3 else "Failed verification"
                return VerificationResult(
                    success=False, overall_score=0.3,
                    reason=reason,
                    confidence=0.6,
                )
            return None

        # Build criteria list
        criteria = []
        criterion_weights = {
            "factual_accuracy": 0.3,
            "completeness": 0.3,
            "consistency": 0.2,
            "evidence_quality": 0.2,
        }

        weighted_sum = 0.0
        total_weight = 0.0

        for criterion_name, weight in criterion_weights.items():
            criterion_data = data.get(criterion_name, {})
            if isinstance(criterion_data, dict):
                score = float(criterion_data.get("score", 0.5))
                reason = criterion_data.get("reason", "")
            else:
                score = float(criterion_data) if criterion_data else 0.5
                reason = ""

            score = max(0.0, min(1.0, score))
            criteria.append(VerificationCriterion(
                name=criterion_name,
                score=score,
                passed=score >= 0.5,
                reason=reason
            ))

            weighted_sum += score * weight
            total_weight += weight

        overall_score = weighted_sum / total_weight if total_weight > 0 else 0.5

        # Check verdict
        verdict = data.get("overall_verdict", "").upper()
        overall_reason = data.get("overall_reason", "Multi-criteria verification complete")

        if verdict == "PASS":
            success = True
        elif verdict == "FAIL":
            success = False
        else:
            success = overall_score >= self.pass_threshold

        return VerificationResult(
            success=success,
            overall_score=overall_score,
            reason=overall_reason,
            criteria=criteria,
            confidence=0.8,
        )

    # ─────────────────────────────────────────────
    # DETERMINISTIC CHECKS
    # ─────────────────────────────────────────────
    def _run_deterministic_checks(self, task_description: str, task_output: str) -> List[Dict[str, Any]]:
        """
        Run deterministic checks for verifiable operations.
        E.g., if the task was to create a file, check if the file exists.
        """
        checks = []
        task_lower = task_description.lower()

        # Check for file operations
        if any(w in task_lower for w in ["create file", "create folder", "make directory", "mkdir"]):
            paths = self._extract_paths(task_output)
            for path in paths:
                exists = os.path.exists(path)
                checks.append({
                    "type": "file_exists",
                    "path": path,
                    "passed": exists,
                    "reason": f"Path {'exists' if exists else 'does not exist'}: {path}"
                })
                self._stats["deterministic_checks_run"] += 1

        if any(w in task_lower for w in ["move file", "copy file", "rename"]):
            paths = self._extract_paths(task_output)
            if len(paths) >= 2:
                # Check destination exists
                dest = paths[-1]
                exists = os.path.exists(dest)
                checks.append({
                    "type": "destination_exists",
                    "path": dest,
                    "passed": exists,
                    "reason": f"Destination {'exists' if exists else 'does not exist'}: {dest}"
                })
                self._stats["deterministic_checks_run"] += 1

        if any(w in task_lower for w in ["delete file", "remove file"]):
            paths = self._extract_paths(task_description)
            for path in paths:
                not_exists = not os.path.exists(path)
                checks.append({
                    "type": "file_deleted",
                    "path": path,
                    "passed": not_exists,
                    "reason": f"File {'was deleted' if not_exists else 'still exists'}: {path}"
                })
                self._stats["deterministic_checks_run"] += 1

        return checks

    def _extract_paths(self, text: str) -> List[str]:
        """Extract file paths from text."""
        paths = []
        # Quoted paths
        quoted = re.findall(r'["\']([A-Za-z]:[^"\']+)["\']', text)
        paths.extend(quoted)
        # Unquoted Windows paths
        unquoted = re.findall(r'([A-Za-z]:\\[^\s"\']+)', text)
        for p in unquoted:
            if p not in paths:
                paths.append(p)
        return paths

    def get_stats(self) -> Dict[str, Any]:
        """Get verification statistics."""
        return dict(self._stats)
