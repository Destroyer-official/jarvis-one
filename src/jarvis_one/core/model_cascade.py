"""
Model Cascade Engine — JARVIS IRONMAN+ Local-Only Intelligence Routing
Confidence-based cascading through local GGUF models.

Architecture:
  friend (1.7B) → brain (4B) → thinker (1.5B DeepSeek-R1) → coder (3B)

  1. All requests start at the LIGHTEST model (friend/research 1.5B)
  2. If confidence is LOW or task complexity HIGH → escalate to brain (3-4B)
  3. If task is code-specific → route directly to coder
  4. If task needs deep reasoning → route to thinker (DeepSeek-R1)
  5. VRAM-aware: only one model loaded at a time on low-end hardware

Zero external APIs. Zero cloud. 100% local inference.
"""

import time
import re
import threading
from typing import Dict, List, Any, Optional, Tuple, Callable
from dataclasses import dataclass, field
from enum import Enum
from jarvis_one.core.errors import get_logger

logger = get_logger()


class ModelTier(Enum):
    """Local model tiers ordered by capability."""
    FRIEND = "friend"          # 1.5-1.7B — fast chat, 70% of tasks
    BRAIN = "brain"            # 3-4B — complex reasoning
    THINKER = "thinker"        # 1.5B DeepSeek-R1 — deep chain-of-thought
    CODER = "coder"            # 3B Qwen-Coder — code generation
    VISION = "vision"          # 2B Qwen-VL — image understanding


# Model specs from low_end_device.yaml
MODEL_SPECS = {
    ModelTier.FRIEND: {
        "name": "qwen2.5:1.5b-instruct-q4_K_M",
        "vram_mb": 1000,
        "context_length": 4096,
        "strengths": ["chat", "simple_qa", "classification", "summarization"],
        "speed": "fast",
    },
    ModelTier.BRAIN: {
        "name": "qwen2.5:3b-instruct-q4_K_M",
        "vram_mb": 1900,
        "context_length": 4096,
        "strengths": ["reasoning", "analysis", "planning", "tool_calling"],
        "speed": "medium",
    },
    ModelTier.THINKER: {
        "name": "deepseek-r1:1.5b-qwen-distill-q4_K_M",
        "vram_mb": 1100,
        "context_length": 4096,
        "strengths": ["deep_reasoning", "math", "logic", "step_by_step"],
        "speed": "slow",
    },
    ModelTier.CODER: {
        "name": "qwen2.5-coder:3b-instruct-q4_K_M",
        "vram_mb": 1900,
        "context_length": 4096,
        "strengths": ["code_generation", "debugging", "refactoring", "code_review"],
        "speed": "medium",
    },
    ModelTier.VISION: {
        "name": "qwen2-vl:2b-instruct-q4_K_M",
        "vram_mb": 1600,
        "context_length": 2048,
        "strengths": ["image_analysis", "ocr", "visual_qa"],
        "speed": "medium",
    },
}


@dataclass
class CascadeDecision:
    """Records a cascade routing decision for observability."""
    tier: ModelTier
    model_name: str
    complexity: int
    category: str
    confidence_gate: float
    escalated_from: Optional[ModelTier] = None
    timestamp: float = field(default_factory=time.time)
    latency_ms: float = 0.0


class ModelCascade:
    """
    Confidence-based model cascade engine.
    Routes tasks to the lightest capable model, escalating only when needed.
    VRAM-aware: ensures only one model is loaded at a time.
    """

    def __init__(self, available_vram_mb: int = 2000):
        self.available_vram_mb = available_vram_mb
        self._active_tier: Optional[ModelTier] = None
        self._decision_history: List[CascadeDecision] = []
        self._lock = threading.Lock()

        # Confidence thresholds for escalation
        self.escalation_threshold = 0.4   # Below this → escalate
        self.high_confidence_threshold = 0.7  # Above this → keep result

        # Category → preferred tier mapping
        self._category_routing = {
            "simple": ModelTier.FRIEND,
            "chat": ModelTier.FRIEND,
            "greeting": ModelTier.FRIEND,
            "coding": ModelTier.CODER,
            "code_generation": ModelTier.CODER,
            "debugging": ModelTier.CODER,
            "reasoning": ModelTier.BRAIN,
            "analysis": ModelTier.BRAIN,
            "planning": ModelTier.BRAIN,
            "deep_reasoning": ModelTier.THINKER,
            "math": ModelTier.THINKER,
            "logic": ModelTier.THINKER,
            "research": ModelTier.BRAIN,
            "tool_calling": ModelTier.BRAIN,
            "creative": ModelTier.BRAIN,
            "vision": ModelTier.VISION,
            "image": ModelTier.VISION,
        }

        # Escalation paths: where to go if current tier isn't confident enough
        self._escalation_path = {
            ModelTier.FRIEND: ModelTier.BRAIN,
            ModelTier.BRAIN: ModelTier.THINKER,
            ModelTier.THINKER: ModelTier.BRAIN,  # Loop back (thinker is specialist)
            ModelTier.CODER: ModelTier.BRAIN,
            ModelTier.VISION: ModelTier.BRAIN,
        }

        logger.info(f"Model Cascade initialized. VRAM budget: {available_vram_mb}MB")

    # ─────────────────────────────────────────────
    # PRIMARY ROUTING API
    # ─────────────────────────────────────────────

    def route(self, prompt: str, complexity: int = None,
              category: str = None) -> CascadeDecision:
        """
        Route a prompt to the optimal local model tier.
        
        Args:
            prompt: The user's input
            complexity: Pre-computed complexity score (1-10), or None to auto-detect
            category: Pre-detected task category, or None to auto-detect
            
        Returns:
            CascadeDecision with the selected tier and model info
        """
        # Auto-detect if not provided
        if complexity is None:
            complexity = self._estimate_complexity(prompt)
        if category is None:
            category = self._detect_category(prompt)

        # Step 1: Initial tier selection
        initial_tier = self._select_initial_tier(complexity, category)

        # Step 2: Check VRAM constraints
        tier = self._apply_vram_constraints(initial_tier)

        # Step 3: Record decision
        spec = MODEL_SPECS[tier]
        decision = CascadeDecision(
            tier=tier,
            model_name=spec["name"],
            complexity=complexity,
            category=category,
            confidence_gate=self._get_confidence_gate(tier, complexity),
            escalated_from=initial_tier if initial_tier != tier else None,
        )

        with self._lock:
            self._decision_history.append(decision)
            if len(self._decision_history) > 200:
                self._decision_history = self._decision_history[-100:]

        self._active_tier = tier
        logger.info(
            f"[Cascade] {category}(complexity={complexity}) → "
            f"{tier.value} ({spec['name']})"
        )

        return decision

    def should_escalate(self, response: str, current_tier: ModelTier) -> Optional[ModelTier]:
        """
        Check if a response indicates low confidence and should be escalated.
        Called after getting a response from the current tier.
        
        Returns:
            Next tier to try, or None if response is acceptable
        """
        confidence = self._estimate_response_confidence(response)

        if confidence < self.escalation_threshold:
            next_tier = self._escalation_path.get(current_tier)
            if next_tier and next_tier != current_tier:
                logger.info(
                    f"[Cascade] Escalating from {current_tier.value} → "
                    f"{next_tier.value} (confidence={confidence:.2f})"
                )
                return next_tier

        return None

    # ─────────────────────────────────────────────
    # TIER SELECTION LOGIC
    # ─────────────────────────────────────────────

    def _select_initial_tier(self, complexity: int, category: str) -> ModelTier:
        """Select the initial model tier based on complexity and category."""

        # Category-specific routing takes priority
        if category in self._category_routing:
            category_tier = self._category_routing[category]
            # But only if complexity supports it
            if complexity <= 3 and category_tier in (ModelTier.BRAIN, ModelTier.THINKER):
                return ModelTier.FRIEND  # Simple task → friend regardless
            return category_tier

        # Complexity-based fallback
        if complexity <= 3:
            return ModelTier.FRIEND
        elif complexity <= 6:
            return ModelTier.BRAIN
        elif complexity <= 8:
            return ModelTier.BRAIN
        else:  # 9-10
            return ModelTier.THINKER

    def _apply_vram_constraints(self, desired_tier: ModelTier) -> ModelTier:
        """Ensure the selected tier fits within VRAM budget."""
        spec = MODEL_SPECS[desired_tier]
        if spec["vram_mb"] <= self.available_vram_mb:
            return desired_tier

        # Find the largest model that fits
        sorted_tiers = sorted(
            MODEL_SPECS.items(),
            key=lambda x: x[1]["vram_mb"],
            reverse=True
        )
        for tier, spec in sorted_tiers:
            if spec["vram_mb"] <= self.available_vram_mb:
                logger.warning(
                    f"[Cascade] VRAM constraint: {desired_tier.value} needs "
                    f"{MODEL_SPECS[desired_tier]['vram_mb']}MB, only "
                    f"{self.available_vram_mb}MB available. Falling back to {tier.value}"
                )
                return tier

        # Ultimate fallback — friend is always the lightest
        return ModelTier.FRIEND

    # ─────────────────────────────────────────────
    # COMPLEXITY & CATEGORY DETECTION
    # ─────────────────────────────────────────────

    def _estimate_complexity(self, prompt: str) -> int:
        """Fast heuristic complexity estimation (1-10 scale)."""
        score = 2
        prompt_lower = prompt.lower()
        length = len(prompt)

        # Length-based scoring
        if length > 2000:
            score += 3
        elif length > 800:
            score += 2
        elif length > 300:
            score += 1

        # Multi-step indicators
        multi_step = [r"step\s*\d", r"first.*then.*finally", r"1\.\s.*2\.\s", r"and then"]
        if any(re.search(p, prompt_lower) for p in multi_step):
            score += 2

        # Expert keywords
        expert_kw = ["implement", "architecture", "distributed", "algorithm",
                     "optimization", "neural network", "refactor", "debug",
                     "concurrent", "theorem", "proof"]
        score += min(3, sum(1 for kw in expert_kw if kw in prompt_lower))

        # Code presence
        if any(ind in prompt for ind in ["```", "def ", "class ", "import "]):
            score += 2

        # Multiple questions
        q_count = prompt.count("?")
        if q_count >= 3:
            score += 2
        elif q_count >= 2:
            score += 1

        return min(max(score, 1), 10)

    def _detect_category(self, prompt: str) -> str:
        """Detect task category from prompt content."""
        prompt_lower = prompt.lower()

        categories = {
            "coding": ["code", "script", "function", "class", "debug", "implement",
                       "python", "javascript", "algorithm", "api", "regex", "sql",
                       "program", "refactor", "compile", "syntax"],
            "reasoning": ["analyze", "explain", "why", "because", "compare",
                         "evaluate", "assess", "think through", "reason"],
            "deep_reasoning": ["prove", "theorem", "mathematical", "formal",
                              "logical deduction", "step by step reasoning"],
            "creative": ["write", "story", "poem", "creative", "imagine",
                        "compose", "brainstorm", "idea"],
            "research": ["research", "find out", "investigate", "study",
                        "paper", "latest", "state of the art"],
            "tool_calling": ["move file", "create folder", "delete", "open",
                           "screenshot", "search", "download", "install",
                           "run command", "execute"],
            "simple": ["hello", "hi", "thanks", "bye", "yes", "no", "ok",
                      "what time", "who are you", "how are you"],
        }

        scores = {}
        for cat, keywords in categories.items():
            match_count = sum(1 for kw in keywords if kw in prompt_lower)
            if match_count > 0:
                scores[cat] = match_count

        if not scores:
            return "simple"

        return max(scores.items(), key=lambda x: x[1])[0]

    # ─────────────────────────────────────────────
    # CONFIDENCE ESTIMATION
    # ─────────────────────────────────────────────

    def _estimate_response_confidence(self, response: str) -> float:
        """
        Estimate confidence of a model response.
        Used to decide whether to escalate to a more capable model.
        """
        if not response or len(response.strip()) < 10:
            return 0.1  # Very low confidence for empty/tiny responses

        response_lower = response.lower()

        # Low confidence indicators
        low_conf = ["i'm not sure", "i don't know", "i cannot", "i'm unable",
                    "as an ai", "i apologize", "error", "sorry, i",
                    "i'm not able to", "this is beyond", "i lack"]
        low_count = sum(1 for phrase in low_conf if phrase in response_lower)

        # High confidence indicators
        high_conf_indicators = 0
        if len(response) > 100:
            high_conf_indicators += 0.1
        if any(c in response for c in ["```", "def ", "class "]):  # Contains code
            high_conf_indicators += 0.2
        if response.count("\n") > 3:  # Structured response
            high_conf_indicators += 0.1

        confidence = 0.7 + high_conf_indicators - (low_count * 0.2)
        return max(0.0, min(1.0, confidence))

    def _get_confidence_gate(self, tier: ModelTier, complexity: int) -> float:
        """Get the confidence threshold for accepting a response from this tier."""
        # Higher complexity → higher threshold → more likely to escalate
        base = {
            ModelTier.FRIEND: 0.5,
            ModelTier.BRAIN: 0.3,
            ModelTier.THINKER: 0.2,
            ModelTier.CODER: 0.3,
            ModelTier.VISION: 0.3,
        }
        return base.get(tier, 0.4) + (complexity * 0.02)

    # ─────────────────────────────────────────────
    # STATS & OBSERVABILITY
    # ─────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        """Get cascade routing statistics."""
        if not self._decision_history:
            return {"total_routes": 0}

        tier_counts = {}
        category_counts = {}
        total_complexity = 0
        escalation_count = 0

        for d in self._decision_history:
            tier_counts[d.tier.value] = tier_counts.get(d.tier.value, 0) + 1
            category_counts[d.category] = category_counts.get(d.category, 0) + 1
            total_complexity += d.complexity
            if d.escalated_from:
                escalation_count += 1

        total = len(self._decision_history)
        return {
            "total_routes": total,
            "avg_complexity": round(total_complexity / total, 1),
            "tier_distribution": tier_counts,
            "category_distribution": category_counts,
            "escalation_rate": round(escalation_count / total, 3),
            "active_tier": self._active_tier.value if self._active_tier else None,
            "vram_budget_mb": self.available_vram_mb,
        }

    def get_model_for_tier(self, tier: ModelTier) -> str:
        """Get the model name for a specific tier."""
        return MODEL_SPECS.get(tier, MODEL_SPECS[ModelTier.FRIEND])["name"]
