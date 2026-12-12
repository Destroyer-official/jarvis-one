"""
Smart Model Router v3.0 — 100% Local-Only Intelligent Task Routing.

IRONMAN+ v3 Upgrade: ALL external API providers STRIPPED.
Routes exclusively through local GGUF models via the ModelCascade engine.

Routing Strategy:
  1. FAST PATH: Heuristic complexity scoring (immediate, no LLM call)
  2. CASCADE: friend(1.5B) → brain(3B) → thinker(R1) → coder(3B)
  3. VRAM-AWARE: Only one model loaded at a time on low-end hardware
  4. CONFIDENCE GATES: Auto-escalate if response quality is low

Zero external APIs. Zero cloud. Zero cost. 100% local inference.
"""

import re
from typing import Dict, List, Any, Tuple, Optional
from jarvis_one.core.model_cascade import ModelCascade, ModelTier, CascadeDecision, MODEL_SPECS
from jarvis_one.core.errors import get_logger

logger = get_logger()


# ─────────────────────────────────────────────
# TASK CATEGORIES for routing
# ─────────────────────────────────────────────
TASK_CATEGORIES = {
    "reasoning": {
        "keywords": ["analyze", "explain", "why", "because", "reasoning", "think through",
                     "compare", "evaluate", "assess", "critique", "debate"],
        "preferred_tier": ModelTier.BRAIN,
        "weight": 8,
    },
    "coding": {
        "keywords": ["code", "script", "program", "function", "class", "debug", "implement",
                     "refactor", "python", "javascript", "algorithm", "api", "regex",
                     "database", "sql", "html", "css", "git", "deploy"],
        "preferred_tier": ModelTier.CODER,
        "weight": 7,
    },
    "creative": {
        "keywords": ["write", "story", "poem", "creative", "imagine", "fiction",
                     "compose", "design", "brainstorm", "idea"],
        "preferred_tier": ModelTier.BRAIN,
        "weight": 6,
    },
    "research": {
        "keywords": ["research", "find out", "investigate", "study", "paper",
                     "literature", "survey", "state of the art", "latest"],
        "preferred_tier": ModelTier.BRAIN,
        "weight": 7,
    },
    "tool_calling": {
        "keywords": ["move file", "create folder", "delete", "open", "screenshot",
                     "search", "download", "install", "run command", "execute"],
        "preferred_tier": ModelTier.BRAIN,
        "weight": 5,
    },
    "deep_reasoning": {
        "keywords": ["prove", "theorem", "mathematical", "formal verification",
                     "logical deduction", "step by step", "chain of thought"],
        "preferred_tier": ModelTier.THINKER,
        "weight": 9,
    },
    "simple": {
        "keywords": ["hello", "hi", "thanks", "bye", "yes", "no", "ok",
                     "what time", "weather", "who are you", "how are you"],
        "preferred_tier": ModelTier.FRIEND,
        "weight": 2,
    },
}


class SmartModelRouter:
    """
    100% local intelligent model router.
    Selects the optimal local GGUF model based on task complexity,
    category, and VRAM availability via the ModelCascade engine.
    """

    def __init__(self, available_vram_mb: int = 2000):
        self.cascade = ModelCascade(available_vram_mb=available_vram_mb)
        self._routing_history: List[Dict[str, Any]] = []

    # ─────────────────────────────────────────────
    # PUBLIC API
    # ─────────────────────────────────────────────

    def select_model(self, prompt: str,
                     history: List[Dict[str, str]] = None) -> Tuple[ModelTier, str]:
        """
        Select the best LOCAL model based on task analysis.

        Returns:
            Tuple of (ModelTier, model_name)
        """
        history = history or []

        # Step 1: Analyze task
        complexity, category = self.analyze_task(prompt, history)

        # Step 2: Route via cascade
        decision = self.cascade.route(prompt, complexity, category)

        # Step 3: Record for observability
        self._routing_history.append({
            "prompt_preview": prompt[:80],
            "complexity": complexity,
            "category": category,
            "tier": decision.tier.value,
            "model": decision.model_name,
        })

        if len(self._routing_history) > 100:
            self._routing_history = self._routing_history[-50:]

        return decision.tier, decision.model_name

    def analyze_task(self, prompt: str,
                     history: List[Dict[str, str]] = None) -> Tuple[int, str]:
        """
        Analyze task complexity (1-10) and category.

        Returns:
            Tuple of (complexity_score, category_name)
        """
        history = history or []
        complexity = self._heuristic_complexity(prompt, len(history))
        category = self._detect_category(prompt)
        return complexity, category

    def should_escalate(self, response: str, current_tier: ModelTier) -> Optional[ModelTier]:
        """
        Check if a response should be escalated to a more capable model.
        Called after receiving a response from the current tier.
        """
        return self.cascade.should_escalate(response, current_tier)

    def get_cascade_decision(self, prompt: str,
                              history: List[Dict[str, str]] = None) -> CascadeDecision:
        """
        Get a full CascadeDecision with all metadata.
        Use this when you need escalation info, confidence gates, etc.
        """
        history = history or []
        complexity, category = self.analyze_task(prompt, history)
        return self.cascade.route(prompt, complexity, category)

    # ─────────────────────────────────────────────
    # HEURISTIC COMPLEXITY ANALYSIS
    # ─────────────────────────────────────────────
    def _heuristic_complexity(self, prompt: str, history_length: int) -> int:
        """
        Enhanced heuristic complexity scoring (1-10 scale).

        Factors:
          - Prompt length and structure
          - Conversation history depth
          - Keyword indicators (tiered)
          - Multi-step indicators
          - Technical depth indicators
        """
        score = 2  # Base score

        # ── Length heuristics ──
        prompt_len = len(prompt)
        if prompt_len > 3000:
            score += 3
        elif prompt_len > 1500:
            score += 2
        elif prompt_len > 500:
            score += 1

        # ── Conversation depth ──
        if history_length > 15:
            score += 2
        elif history_length > 8:
            score += 1

        prompt_lower = prompt.lower()

        # ── Multi-step indicators (high complexity) ──
        multi_step_patterns = [
            r"step\s*\d", r"first.*then.*finally", r"plan.*execute",
            r"1\.\s.*2\.\s", r"and then", r"after that",
        ]
        if any(re.search(p, prompt_lower) for p in multi_step_patterns):
            score += 2

        # ── Technical depth indicators ──
        expert_keywords = [
            "reinforcement learning", "test-time compute", "theorem", "kernel",
            "architecture", "distributed", "concurrent", "async", "optimization",
            "mathematical proof", "formal verification", "neural network",
            "gradient descent", "backpropagation", "transformer", "attention mechanism",
        ]
        if any(kw in prompt_lower for kw in expert_keywords):
            score += 3

        hard_keywords = [
            "implement", "debug", "refactor", "analyze", "extract",
            "parse", "json", "regex", "api", "database", "algorithm",
            "design pattern", "system design", "security", "encryption",
        ]
        if any(kw in prompt_lower for kw in hard_keywords):
            score += 2

        medium_keywords = [
            "explain", "summarize", "translate", "format", "convert",
            "list", "describe", "compare",
        ]
        if any(kw in prompt_lower for kw in medium_keywords):
            score += 1

        # ── Code presence ──
        code_indicators = ["```", "def ", "class ", "import ", "function ", "const ", "var "]
        if any(ind in prompt for ind in code_indicators):
            score += 2

        # ── Question chain (multiple questions = higher complexity) ──
        question_count = prompt.count("?")
        if question_count >= 3:
            score += 2
        elif question_count >= 2:
            score += 1

        return min(max(score, 1), 10)

    # ─────────────────────────────────────────────
    # CATEGORY DETECTION
    # ─────────────────────────────────────────────
    def _detect_category(self, prompt: str) -> str:
        """
        Detect the task category using keyword matching with weighted scoring.
        Returns the best-matching category.
        """
        prompt_lower = prompt.lower()
        scores = {}

        for category, config in TASK_CATEGORIES.items():
            match_count = sum(1 for kw in config["keywords"] if kw in prompt_lower)
            if match_count > 0:
                scores[category] = match_count * config["weight"]

        if not scores:
            return "simple"

        return max(scores.items(), key=lambda x: x[1])[0]

    # ─────────────────────────────────────────────
    # ROUTING STATS
    # ─────────────────────────────────────────────
    def get_routing_stats(self) -> Dict[str, Any]:
        """Get combined routing statistics (router + cascade)."""
        router_stats = {}
        if self._routing_history:
            tier_counts = {}
            category_counts = {}
            avg_complexity = 0

            for entry in self._routing_history:
                tier_counts[entry["tier"]] = tier_counts.get(entry["tier"], 0) + 1
                category_counts[entry["category"]] = category_counts.get(entry["category"], 0) + 1
                avg_complexity += entry["complexity"]

            router_stats = {
                "total_routes": len(self._routing_history),
                "avg_complexity": round(avg_complexity / len(self._routing_history), 1),
                "tier_distribution": tier_counts,
                "category_distribution": category_counts,
            }

        cascade_stats = self.cascade.get_stats()
        return {**router_stats, "cascade": cascade_stats}

    def get_available_models(self) -> Dict[str, Dict[str, Any]]:
        """Get info about all available local models."""
        return {
            tier.value: {
                "name": spec["name"],
                "vram_mb": spec["vram_mb"],
                "strengths": spec["strengths"],
                "speed": spec["speed"],
            }
            for tier, spec in MODEL_SPECS.items()
        }
