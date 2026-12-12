"""
Local Terminal Dashboard v1.0 — IRONMAN+ Phase 6
Provides a real-time, terminal-based visual dashboard of JARVIS's internal state.
Displays Execution Metrics, Governance Audits, Active Memory, and Evolution Stats.
"""

import os
import sys
import time
import json
from typing import Dict, Any, Optional

from jarvis_one.core.execution_tracer import ExecutionTracer
from jarvis_one.core.governance import GovernanceEngine
from jarvis_one.core.self_evolution import SelfEvolutionSystem
from jarvis_one.memory.unified_memory import UnifiedMemory

class TerminalDashboard:
    def __init__(
        self,
        tracer: ExecutionTracer,
        governance: GovernanceEngine,
        evolution: SelfEvolutionSystem,
        memory: UnifiedMemory
    ):
        self.tracer = tracer
        self.governance = governance
        self.evolution = evolution
        self.memory = memory

    def clear_screen(self):
        os.system('cls' if os.name == 'nt' else 'clear')

    def print_header(self):
        print("=" * 80)
        print(" 🧠 IRONMAN JARVIS - AUTONOMOUS METRICS DASHBOARD ".center(80, "="))
        print("=" * 80)

    def print_execution_metrics(self):
        m = self.tracer.get_metrics()
        success_rate = (m["successful_requests"] / m["total_requests"] * 100) if m["total_requests"] > 0 else 0
        
        print("\n⚡ EXECUTION TRACER")
        print("-" * 40)
        print(f"Total Requests:      {m['total_requests']}")
        print(f"Success Rate:        {success_rate:.1f}%")
        print(f"Avg Latency:         {m['avg_latency_ms']:.0f} ms")
        print(f"Tokens Used:         {m['total_tokens_used']:,}")
        
        if m["category_counts"]:
            print("Categories:          ", end="")
            cats = [f"{k}({v})" for k,v in list(m["category_counts"].items())[:3]]
            print(", ".join(cats))

    def print_governance_audits(self):
        audits = self.governance.get_recent_audits(limit=5)
        print("\n🛡️  GOVERNANCE & SAFETY")
        print("-" * 40)
        if not audits:
            print("No dangerous/caution actions audited recently.")
            return
            
        for a in audits:
            status = "✅" if a["success"] else "❌"
            safe_lvl = a["safety_level"]
            action = a["action_name"]
            print(f"{status} [{safe_lvl}] {action[:30]}")

    def print_evolution_stats(self):
        stats = self.evolution.get_evolution_stats()
        print("\n🧬 SELF-EVOLUTION")
        print("-" * 40)
        print(f"Learned Skills:        {stats.get('learned_skills', 0)}")
        print(f"Learned Anti-Patterns: {stats.get('learned_anti_patterns', 0)}")
        
        top_skills = stats.get('top_skills', [])
        if top_skills:
            print("Top Skills:")
            for s in top_skills[:3]:
                print(f"  - {s['name'][:20]} (Win: {s['win_rate']*100:.0f}%)")

    def print_memory_stats(self):
        print("\n💾 UNIFIED MEMORY")
        print("-" * 40)
        try:
            work_mem = self.memory.working_memory.get_all()
            print(f"Working Memory Items: {len(work_mem)}")
        except Exception:
            print("Working Memory: Offline")

    def render_once(self):
        """Render the dashboard once to stdout."""
        self.clear_screen()
        self.print_header()
        
        # We split the screen into two columns conceptually, but standard print is linear
        self.print_execution_metrics()
        self.print_governance_audits()
        self.print_evolution_stats()
        self.print_memory_stats()
        
        print("\n" + "=" * 80)
        print(f"Last updated: {time.strftime('%Y-%m-%d %H:%M:%S')}")
        
    def start_live_view(self, refresh_rate: int = 5):
        """Run the dashboard in a continuous loop."""
        try:
            while True:
                self.render_once()
                print("\nPress Ctrl+C to exit dashboard...")
                time.sleep(refresh_rate)
        except KeyboardInterrupt:
            self.clear_screen()
            print("Dashboard closed.")
