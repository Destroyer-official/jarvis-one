"""
Capability Gap Detector v1.0 — Self-Evolution Trigger.

IRONMAN+ Phase 3: Monitors task failures, identifies missing capabilities,
and triggers the Capability Forge to self-create new tools.

Architecture:
  1. MONITOR: Track all task failures with categorized error analysis
  2. DETECT: Pattern matching on failure reasons to identify capability gaps
  3. TRIGGER: Automatically invoke CapabilityForge.forge_tool() for missing capabilities
  4. VERIFY: Test newly forged tools before adding to tool registry
  5. LEARN: Update success tracking to measure improvement over time
"""

import time
import json
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, field
from collections import defaultdict

from jarvis_one.core.errors import get_logger, log_info, log_warning

logger = get_logger()


@dataclass
class FailureRecord:
    """Record of a task failure for gap analysis."""
    timestamp: float
    task_description: str
    category: str
    error_type: str       # "missing_tool", "tool_failure", "llm_error", "validation_failure"
    error_message: str
    tool_attempted: str
    retry_count: int
    was_resolved: bool = False
    resolution_method: str = ""


@dataclass
class CapabilityGap:
    """An identified gap in the system's capabilities."""
    gap_id: str
    description: str
    category: str
    failure_count: int
    first_seen: float
    last_seen: float
    example_tasks: List[str] = field(default_factory=list)
    forge_attempted: bool = False
    forge_successful: bool = False
    forged_tool_name: str = ""


GAP_DETECTION_PATTERNS = {
    "missing_tool": [
        "no tool found", "unknown function", "not implemented",
        "no handler", "tool not registered", "function not found",
    ],
    "tool_crash": [
        "tool execution failed", "tool error", "execution error",
        "timeout", "process killed", "permission denied",
    ],
    "format_error": [
        "parse error", "json decode", "invalid format",
        "malformed", "unexpected format", "syntax error",
    ],
    "resource_missing": [
        "file not found", "path not found", "no such file",
        "not found", "does not exist", "missing resource",
    ],
    "api_error": [
        "api error", "rate limit", "quota exceeded",
        "authentication", "unauthorized", "forbidden",
    ],
}


class CapabilityGapDetector:
    """
    Monitors task failures, identifies capability gaps, and triggers
    self-evolution through the Capability Forge.
    
    Integration Points:
      - jarvis.py: On task failure, call record_failure()
      - capability_forge.py: Called when a gap is detected to forge new tools
      - tool_system.py: Forged tools are registered dynamically
    """

    def __init__(self, capability_forge=None, tool_system=None):
        """
        Args:
            capability_forge: CapabilityForge instance for self-coding
            tool_system: UnifiedToolSystem for dynamic tool registration
        """
        self.forge = capability_forge
        self.tool_system = tool_system

        self._failures: List[FailureRecord] = []
        self._gaps: Dict[str, CapabilityGap] = {}
        self._success_history: Dict[str, List[bool]] = defaultdict(list)

        # Config
        self._gap_threshold = 2          # Failures before declaring a gap
        self._auto_forge_enabled = True  # Auto-trigger forge on gap detection
        self._max_forge_retries = 2      # Max forge attempts per gap

        self._stats = {
            "total_failures_recorded": 0,
            "gaps_detected": 0,
            "gaps_resolved": 0,
            "forge_attempts": 0,
            "forge_successes": 0,
        }

    def record_failure(self, task_description: str, error_message: str,
                       category: str = "unknown", tool_attempted: str = "",
                       retry_count: int = 0) -> Optional[CapabilityGap]:
        """
        Record a task failure and check for capability gaps.
        
        Args:
            task_description: What the task was trying to do
            error_message: The error that occurred
            category: Task category (coding, automation, research, etc.)
            tool_attempted: Which tool was attempted (if any)
            retry_count: How many retries were attempted
            
        Returns:
            CapabilityGap if a new gap was detected, None otherwise
        """
        # Classify the error type
        error_type = self._classify_error(error_message)

        record = FailureRecord(
            timestamp=time.time(),
            task_description=task_description[:500],
            category=category,
            error_type=error_type,
            error_message=error_message[:500],
            tool_attempted=tool_attempted,
            retry_count=retry_count,
        )

        self._failures.append(record)
        self._stats["total_failures_recorded"] += 1

        # Keep failures bounded
        if len(self._failures) > 500:
            self._failures = self._failures[-250:]

        # Track success rate by category
        self._success_history[category].append(False)
        if len(self._success_history[category]) > 100:
            self._success_history[category] = self._success_history[category][-50:]

        # Check for gap
        gap = self._detect_gap(record)

        if gap and self._auto_forge_enabled:
            self._attempt_forge(gap)

        return gap

    def record_success(self, category: str, tool_used: str = ""):
        """Record a successful task execution."""
        self._success_history[category].append(True)

    # ─────────────────────────────────────────────
    # ERROR CLASSIFICATION
    # ─────────────────────────────────────────────
    def _classify_error(self, error_message: str) -> str:
        """Classify the type of error from the error message."""
        error_lower = error_message.lower()

        for error_type, patterns in GAP_DETECTION_PATTERNS.items():
            if any(pattern in error_lower for pattern in patterns):
                return error_type

        return "unknown"

    # ─────────────────────────────────────────────
    # GAP DETECTION
    # ─────────────────────────────────────────────
    def _detect_gap(self, record: FailureRecord) -> Optional[CapabilityGap]:
        """Check if this failure reveals a capability gap."""

        # Build a gap signature
        gap_signature = f"{record.error_type}:{record.category}"

        if gap_signature in self._gaps:
            # Update existing gap
            gap = self._gaps[gap_signature]
            gap.failure_count += 1
            gap.last_seen = record.timestamp
            if record.task_description not in gap.example_tasks:
                gap.example_tasks.append(record.task_description[:200])
                if len(gap.example_tasks) > 5:
                    gap.example_tasks = gap.example_tasks[-5:]
            return None  # Not a NEW gap

        # Check if we've hit the threshold
        recent_failures = [
            f for f in self._failures[-20:]
            if f.error_type == record.error_type and f.category == record.category
        ]

        if len(recent_failures) >= self._gap_threshold:
            gap_id = f"gap_{len(self._gaps) + 1}_{record.error_type}"
            gap = CapabilityGap(
                gap_id=gap_id,
                description=f"Repeated {record.error_type} failures in {record.category} tasks",
                category=record.category,
                failure_count=len(recent_failures),
                first_seen=recent_failures[0].timestamp,
                last_seen=record.timestamp,
                example_tasks=[f.task_description[:200] for f in recent_failures[:3]],
            )

            self._gaps[gap_signature] = gap
            self._stats["gaps_detected"] += 1

            logger.warning(
                f"[GapDetector] Capability gap detected: {gap.description} "
                f"({gap.failure_count} failures)"
            )

            return gap

        return None

    # ─────────────────────────────────────────────
    # SELF-EVOLUTION: FORGE MISSING CAPABILITIES
    # ─────────────────────────────────────────────
    def _attempt_forge(self, gap: CapabilityGap):
        """Attempt to forge a new tool to fill the capability gap."""
        if not self.forge:
            logger.info(f"[GapDetector] Forge not available to address gap: {gap.gap_id}")
            return

        if gap.forge_attempted and gap.forge_successful:
            return  # Already resolved

        if gap.forge_attempted:
            # Already tried, check retry limit
            attempts = sum(1 for g in self._gaps.values() if g.gap_id == gap.gap_id and g.forge_attempted)
            if attempts >= self._max_forge_retries:
                logger.info(f"[GapDetector] Max forge retries reached for gap: {gap.gap_id}")
                return

        self._stats["forge_attempts"] += 1
        gap.forge_attempted = True

        # Build forge request based on gap type
        forge_description = self._build_forge_request(gap)

        try:
            logger.info(f"[GapDetector] Attempting to forge tool for gap: {gap.description}")
            tool_name = f"resolve_{gap.gap_id}"

            if self.tool_system and hasattr(self.forge, 'forge_and_register'):
                result = self.forge.forge_and_register(forge_description, tool_name, self.tool_system)
            else:
                result = self.forge.forge_tool(forge_description, tool_name)

            if result and result.get("success"):
                gap.forge_successful = True
                gap.forged_tool_name = result.get("tool", tool_name)
                self._stats["forge_successes"] += 1
                self._stats["gaps_resolved"] += 1

                logger.info(
                    f"[GapDetector] Successfully forged and registered tool '{gap.forged_tool_name}' "
                    f"to address gap: {gap.gap_id}"
                )
            else:
                logger.warning(f"[GapDetector] Forge attempt failed for gap: {gap.gap_id}")

        except Exception as e:
            logger.error(f"[GapDetector] Forge error for gap {gap.gap_id}: {e}")

    def _build_forge_request(self, gap: CapabilityGap) -> str:
        """Build a description for the Capability Forge based on the gap."""
        examples = "\n".join([f"  - {ex}" for ex in gap.example_tasks[:3]])
        return (
            f"Create a Python tool to handle '{gap.category}' tasks that are failing "
            f"due to '{gap.description}'.\n\n"
            f"Example failing tasks:\n{examples}\n\n"
            f"The tool should handle these cases and return a structured result dict "
            f"with 'success', 'result', and 'error' keys."
        )

    # ─────────────────────────────────────────────
    # ANALYTICS
    # ─────────────────────────────────────────────
    def get_success_rates(self) -> Dict[str, float]:
        """Get success rates by category."""
        rates = {}
        for category, history in self._success_history.items():
            if history:
                rates[category] = sum(1 for x in history if x) / len(history) * 100
        return rates

    def get_gaps(self) -> List[Dict[str, Any]]:
        """Get all detected capability gaps."""
        return [
            {
                "gap_id": g.gap_id,
                "description": g.description,
                "category": g.category,
                "failure_count": g.failure_count,
                "forge_attempted": g.forge_attempted,
                "forge_successful": g.forge_successful,
                "forged_tool": g.forged_tool_name,
            }
            for g in self._gaps.values()
        ]

    def get_stats(self) -> Dict[str, Any]:
        """Get gap detector statistics."""
        stats = dict(self._stats)
        stats["active_gaps"] = sum(1 for g in self._gaps.values() if not g.forge_successful)
        stats["resolved_gaps"] = sum(1 for g in self._gaps.values() if g.forge_successful)
        stats["success_rates"] = self.get_success_rates()
        return stats
