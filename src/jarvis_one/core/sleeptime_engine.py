"""
Sleeptime Compute Engine v1.0

IRONMAN+ Phase 1: Executes scheduled background tasks during idle periods to consolidate memories,
prune redundancies, scan for capability gaps, and pre-compute insights.
"""

import time
import threading
import traceback
from typing import Optional, List, Dict, Any
from datetime import datetime

from jarvis_one.core.errors import get_logger, log_info, log_error, log_warning
from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.memory.unified_memory import UnifiedMemory
from jarvis_one.memory.intelligent_memory_manager import IntelligentMemoryManager
from jarvis_one.core.execution_tracer import ExecutionTracer

try:
    from jarvis_one.core.capability_gap_detector import CapabilityGapDetector
except ImportError:
    CapabilityGapDetector = None

logger = get_logger()

class SleeptimeEngine:
    """
    Background daemon that utilizes idle compute time to organize the agent's mind.
    Mimics human sleep cycles: memory consolidation, pruning, and capability synthesis.
    
    IMPORTANT: Uses a `busy` flag to prevent model-swapping during active requests.
    The orchestrator MUST call `set_busy(True)` before processing and `set_busy(False)` after.
    """
    def __init__(
        self,
        llm_agent: LLMAgent,
        memory: UnifiedMemory,
        intelligent_memory: IntelligentMemoryManager,
        gap_detector: CapabilityGapDetector,
        tracer: ExecutionTracer,
        sleep_interval_seconds: int = 300,  # default 5 minutes
        idle_threshold_seconds: int = 120   # how long system must be idle before "sleeping"
    ):
        self.llm = llm_agent
        self.memory = memory
        self.intelligent_memory = intelligent_memory
        self.gap_detector = gap_detector
        self.tracer = tracer
        
        self.sleep_interval_seconds = sleep_interval_seconds
        self.idle_threshold_seconds = idle_threshold_seconds
        self.last_user_interaction = time.time()
        
        self.running = False
        self.busy = False  # True when orchestrator is processing a request
        self._thread: Optional[threading.Thread] = None
        self._last_sleep_cycle = 0.0

    def set_busy(self, is_busy: bool):
        """Called by orchestrator to signal active request processing."""
        self.busy = is_busy
        if is_busy:
            self.last_user_interaction = time.time()

    def record_user_interaction(self):
        """Called by orchestrator to reset idle timer."""
        self.last_user_interaction = time.time()

    def start(self):
        """Starts the sleeptime background thread."""
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._sleep_cycle_loop, daemon=True, name="SleeptimeEngine")
        self._thread.start()
        log_info("Sleeptime Engine started in background.")

    def stop(self):
        """Stops the background thread gracefully."""
        self.running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        log_info("Sleeptime Engine stopped.")

    def _sleep_cycle_loop(self):
        """Main background loop."""
        while self.running:
            time.sleep(10)  # Check every 10 seconds
            
            now = time.time()
            time_since_interaction = now - self.last_user_interaction
            time_since_last_cycle = now - self._last_sleep_cycle
            
            # Run if idle long enough AND enough time has passed since last sleep
            # CRITICAL: Never run while orchestrator is processing a request
            if self.busy:
                continue
                
            if time_since_interaction >= self.idle_threshold_seconds and time_since_last_cycle >= self.sleep_interval_seconds:
                try:
                    # Double-check busy flag right before starting
                    if self.busy:
                        continue
                    self._run_sleep_cycle()
                except Exception as e:
                    log_error(f"Sleeptime cycle failed: {e}\n{traceback.format_exc()}")
                finally:
                    self._last_sleep_cycle = time.time()

    def _run_sleep_cycle(self):
        """Executes all background maintenance tasks."""
        log_info("💤 Starting Sleeptime Compute Cycle...")
        cycle_start = time.time()
        
        # 1. Consolidate Memory
        self._consolidate_episodic()
        
        # 2. Prune Redundant Memories
        self._prune_redundant_memories()
        
        # 3. Process Capability Gaps
        self._process_capability_gaps()
        
        # 4. Generate Daily Briefing if Morning
        self._precompute_briefing()
        
        duration = time.time() - cycle_start
        log_info(f"☀️ Sleeptime cycle complete in {duration:.2f} seconds.")

    def _consolidate_episodic(self):
        """Compress recent episodic memory into structured facts."""
        log_info("  [Sleeptime] Consolidating episodic memories...")
        # Since intelligent_memory_manager does inline decisions, we trigger its batch distillation
        if hasattr(self.intelligent_memory, "_distill_memories"):
            self.intelligent_memory._distill_memories()

    def _prune_redundant_memories(self):
        """Remove duplicates or conflicting memories from Core Memory."""
        log_info("  [Sleeptime] Pruning redundant memories...")
        # Get learned facts
        if not self.memory or not self.memory.core_memory:
            return
            
        learned_facts = self.memory.core_memory.get("learned_facts", {})
        if len(learned_facts) < 10:
            return # Too small to bother pruning
            
        # Use LLM to identify duplicates or contrdictions
        prompt = "Review these facts and identify any that are completely redundant or directly contradict newer facts. Return a JSON list of keys to delete. If none, return [].\n\nFacts:\n"
        for k, v in learned_facts.items():
            prompt += f"- {k}: {v}\n"
            
        # Temporarily use thinker role
        old_role = self.llm.current_role
        self.llm.load("thinker")
        try:
            res = self.llm.chat_silent([{"role": "system", "content": prompt}], use_smart_routing=True)
            import json, re
            match = re.search(r'\[.*\]', res.strip(), re.DOTALL)
            if match:
                keys_to_delete = json.loads(match.group(0))
                for key in keys_to_delete:
                    if key in learned_facts:
                        del learned_facts[key]
                        log_info(f"  [Sleeptime] Pruned Fact: {key}")
                self.memory.update_core_memory({"learned_facts": learned_facts})
        except Exception as e:
            log_warning(f"Failed to prune memories: {e}")
        finally:
            if old_role:
                self.llm.load(old_role)

    def _process_capability_gaps(self):
        """Analyze accumulated capability gaps and optionally trigger forge."""
        log_info("  [Sleeptime] Processing capability gaps...")
        if not self.gap_detector:
            return
        
        stats = self.gap_detector.get_stats()
        if stats.get("active_gaps", 0) > 0:
            gaps = self.gap_detector.get_gaps()
            log_info(f"  [Sleeptime] Found {len(gaps)} active capability gaps. Gap detector should auto-forge on triggers.")
            # In deeper sleeptime, we could forcefully trigger forge for stubborn gaps that failed before.

    def _precompute_briefing(self):
        """Pre-computes a summary if it's the start of the user's day."""
        current_hour = datetime.now().hour
        # Example: pre-compute at 6 AM so it's ready when user wakes up
        if 4 <= current_hour <= 7:
            log_info("  [Sleeptime] Pre-computing morning briefing...")
            # We would store a 'precomputed_summary' in memory for fast retrieval
            # Omitted complex logic here for brevity, but this is the hook and placeholder
            self.memory.core_memory["precomputed_briefing_time"] = time.time()
            pass
