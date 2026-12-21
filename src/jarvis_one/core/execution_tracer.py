"""
Execution Tracer v1.0 — Full observability for every JARVIS action.

IRONMAN+ Phase 2: Provides structured tracing for every decision, tool call,
and reasoning step with cost tracking and performance metrics.

Architecture:
  - ExecutionTrace: One trace per user request (ID, steps, timing, cost)
  - TraceStep: Individual action within a trace (THINK/ACT/OBSERVE/VERIFY)
  - MetricsDashboard: Aggregated system-level metrics
  - TraceStore: SQLite persistence for post-mortem analysis
"""

import os
import time
import json
import uuid
import sqlite3
import threading
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field
from enum import Enum
from contextlib import contextmanager

from jarvis_one.core.errors import get_logger, log_info

logger = get_logger()


class StepType(Enum):
    OBSERVE = "OBSERVE"     # Gathering context (memory, file index, system state)
    ORIENT = "ORIENT"       # Classifying intent, assessing complexity
    DECIDE = "DECIDE"       # Selecting execution strategy
    ACT = "ACT"             # Executing action (tool call, LLM generation)
    VERIFY = "VERIFY"       # Verifying output quality
    LEARN = "LEARN"         # Storing results, updating memory


@dataclass
class TraceStep:
    """A single step within an execution trace."""
    step_id: str
    step_type: StepType
    description: str
    start_time: float
    end_time: float = 0.0
    duration_ms: float = 0.0
    input_data: str = ""
    output_data: str = ""
    provider: str = ""        # LLM provider used
    model: str = ""           # Model name
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    success: bool = True
    error: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def complete(self, output: str = "", success: bool = True, error: str = ""):
        """Mark this step as complete."""
        self.end_time = time.time()
        self.duration_ms = (self.end_time - self.start_time) * 1000
        self.output_data = output[:500] if output else ""
        self.success = success
        self.error = error


@dataclass
class ExecutionTrace:
    """Complete trace of one user request processing cycle."""
    trace_id: str
    user_input: str
    start_time: float
    end_time: float = 0.0
    total_duration_ms: float = 0.0
    steps: List[TraceStep] = field(default_factory=list)
    final_output: str = ""
    success: bool = True
    provider_used: str = ""
    model_used: str = ""
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    category: str = ""        # Task category (coding, research, etc.)
    complexity: int = 0       # Task complexity (1-10)
    error: str = ""

    def complete(self, output: str = "", success: bool = True, error: str = ""):
        """Mark this trace as complete."""
        self.end_time = time.time()
        self.total_duration_ms = (self.end_time - self.start_time) * 1000
        self.final_output = output[:1000] if output else ""
        self.success = success
        self.error = error

        # Aggregate step metrics
        self.total_tokens = sum(s.tokens_in + s.tokens_out for s in self.steps)
        self.total_cost_usd = sum(s.cost_usd for s in self.steps)

    def to_dict(self) -> Dict[str, Any]:
        """Convert trace to dictionary for serialization."""
        return {
            "trace_id": self.trace_id,
            "user_input": self.user_input[:200],
            "start_time": self.start_time,
            "end_time": self.end_time,
            "total_duration_ms": round(self.total_duration_ms, 1),
            "steps": len(self.steps),
            "success": self.success,
            "provider": self.provider_used,
            "model": self.model_used,
            "total_tokens": self.total_tokens,
            "total_cost_usd": round(self.total_cost_usd, 6),
            "category": self.category,
            "complexity": self.complexity,
            "error": self.error,
        }


# ─────────────────────────────────────────────
# COST TRACKER (Per-token costs by provider)
# ─────────────────────────────────────────────
TOKEN_COSTS = {
    # (input_cost_per_1k, output_cost_per_1k)
    "groq": (0.0, 0.0),                     # Free tier
    "ollama": (0.0, 0.0),                   # Local
    "local_gguf": (0.0, 0.0),               # Local
    "openai/gpt-4o": (0.0025, 0.01),
    "openai/gpt-4o-mini": (0.00015, 0.0006),
    "openai/o1": (0.015, 0.06),
    "anthropic/claude-sonnet-4-20250514": (0.003, 0.015),
    "anthropic/claude-3-5-haiku-20241022": (0.001, 0.005),
    "gemini/gemini-2.5-pro-preview-05-06": (0.00125, 0.01),
    "gemini/gemini-2.5-flash-preview-04-17": (0.00015, 0.0006),
    "gemini/gemini-2.0-flash": (0.0001, 0.0004),
}


def estimate_cost(provider: str, model: str, tokens_in: int, tokens_out: int) -> float:
    """Estimate cost for a generation call."""
    key = f"{provider}/{model}"
    if key in TOKEN_COSTS:
        costs = TOKEN_COSTS[key]
    elif provider in TOKEN_COSTS:
        costs = TOKEN_COSTS[provider]
    else:
        costs = (0.0, 0.0)

    return (tokens_in / 1000 * costs[0]) + (tokens_out / 1000 * costs[1])


class ExecutionTracer:
    """
    Full execution tracing for JARVIS.
    
    Creates structured traces for every user request, tracking:
      - Each processing step (OBSERVE → ORIENT → DECIDE → ACT → VERIFY → LEARN)
      - Timing, token usage, and cost per step
      - Success/failure and error details
      - Provider and model selection
    
    Persists traces to SQLite for post-mortem analysis.
    """

    def __init__(self, persist_dir: str = "jarvis_memory"):
        self.persist_dir = persist_dir
        os.makedirs(persist_dir, exist_ok=True)

        self._active_traces: Dict[str, ExecutionTrace] = {}
        self._completed_traces: List[ExecutionTrace] = []
        self._lock = threading.Lock()

        # Metrics aggregation
        self._metrics = {
            "total_requests": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "total_tokens_used": 0,
            "total_cost_usd": 0.0,
            "total_duration_ms": 0.0,
            "provider_usage": {},
            "category_counts": {},
            "avg_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
        }

        # Initialize SQLite trace store
        self._db_path = os.path.join(persist_dir, "execution_traces.db")
        self._init_trace_db()

    def _init_trace_db(self):
        """Initialize SQLite database for trace persistence."""
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            cursor = conn.cursor()
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS traces (
                    trace_id TEXT PRIMARY KEY,
                    user_input TEXT,
                    start_time REAL,
                    end_time REAL,
                    total_duration_ms REAL,
                    step_count INTEGER,
                    success INTEGER,
                    provider TEXT,
                    model TEXT,
                    total_tokens INTEGER,
                    total_cost_usd REAL,
                    category TEXT,
                    complexity INTEGER,
                    error TEXT,
                    trace_json TEXT
                )
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS trace_steps (
                    step_id TEXT PRIMARY KEY,
                    trace_id TEXT,
                    step_type TEXT,
                    description TEXT,
                    start_time REAL,
                    duration_ms REAL,
                    provider TEXT,
                    model TEXT,
                    tokens_in INTEGER,
                    tokens_out INTEGER,
                    cost_usd REAL,
                    success INTEGER,
                    error TEXT,
                    FOREIGN KEY(trace_id) REFERENCES traces(trace_id)
                )
            ''')
            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Could not initialize trace database: {e}")

    # ─────────────────────────────────────────────
    # TRACE LIFECYCLE
    # ─────────────────────────────────────────────
    def start_trace(self, user_input: str) -> str:
        """Start a new execution trace for a user request. Returns trace_id."""
        trace_id = str(uuid.uuid4())[:12]
        trace = ExecutionTrace(
            trace_id=trace_id,
            user_input=user_input,
            start_time=time.time()
        )
        with self._lock:
            self._active_traces[trace_id] = trace
        return trace_id

    def add_step(self, trace_id: str, step_type: StepType, description: str,
                 input_data: str = "") -> str:
        """Add a step to an active trace. Returns step_id."""
        step_id = f"{trace_id}_{len(self._active_traces.get(trace_id, ExecutionTrace('','',0)).steps)}"
        step = TraceStep(
            step_id=step_id,
            step_type=step_type,
            description=description,
            start_time=time.time(),
            input_data=input_data[:300] if input_data else ""
        )
        with self._lock:
            trace = self._active_traces.get(trace_id)
            if trace:
                trace.steps.append(step)
        return step_id

    def complete_step(self, trace_id: str, step_id: str, output: str = "",
                      success: bool = True, error: str = "",
                      provider: str = "", model: str = "",
                      tokens_in: int = 0, tokens_out: int = 0):
        """Complete a step in an active trace."""
        with self._lock:
            trace = self._active_traces.get(trace_id)
            if not trace:
                return
            for step in trace.steps:
                if step.step_id == step_id:
                    step.complete(output, success, error)
                    step.provider = provider
                    step.model = model
                    step.tokens_in = tokens_in
                    step.tokens_out = tokens_out
                    step.cost_usd = estimate_cost(provider, model, tokens_in, tokens_out)
                    break

    def complete_trace(self, trace_id: str, output: str = "",
                       success: bool = True, error: str = "",
                       category: str = "", complexity: int = 0,
                       provider: str = "", model: str = ""):
        """Complete a trace and persist it."""
        with self._lock:
            trace = self._active_traces.pop(trace_id, None)
            if not trace:
                return

            trace.complete(output, success, error)
            trace.category = category
            trace.complexity = complexity
            trace.provider_used = provider
            trace.model_used = model

            self._completed_traces.append(trace)

            # Update metrics
            self._metrics["total_requests"] += 1
            if success:
                self._metrics["successful_requests"] += 1
            else:
                self._metrics["failed_requests"] += 1
            self._metrics["total_tokens_used"] += trace.total_tokens
            self._metrics["total_cost_usd"] += trace.total_cost_usd
            self._metrics["total_duration_ms"] += trace.total_duration_ms

            # Provider usage
            if provider:
                self._metrics["provider_usage"][provider] = \
                    self._metrics["provider_usage"].get(provider, 0) + 1

            # Category counts
            if category:
                self._metrics["category_counts"][category] = \
                    self._metrics["category_counts"].get(category, 0) + 1

            # Compute avg latency
            n = self._metrics["total_requests"]
            self._metrics["avg_latency_ms"] = self._metrics["total_duration_ms"] / n

            # P95 latency
            if len(self._completed_traces) >= 5:
                latencies = sorted([t.total_duration_ms for t in self._completed_traces[-100:]])
                p95_idx = int(len(latencies) * 0.95)
                self._metrics["p95_latency_ms"] = latencies[min(p95_idx, len(latencies) - 1)]

            # Keep completed traces bounded
            if len(self._completed_traces) > 500:
                self._completed_traces = self._completed_traces[-250:]

        # Persist to SQLite (async-safe)
        try:
            self._persist_trace(trace)
        except Exception as e:
            logger.warning(f"Failed to persist trace: {e}")

    @contextmanager
    def trace_step(self, trace_id: str, step_type: StepType, description: str,
                   input_data: str = ""):
        """Context manager for tracing a step. Auto-completes on exit."""
        step_id = self.add_step(trace_id, step_type, description, input_data)
        result = {"output": "", "success": True, "error": "",
                  "provider": "", "model": "", "tokens_in": 0, "tokens_out": 0}
        try:
            yield result
        except Exception as e:
            result["success"] = False
            result["error"] = str(e)
            raise
        finally:
            self.complete_step(
                trace_id, step_id,
                output=result["output"],
                success=result["success"],
                error=result["error"],
                provider=result["provider"],
                model=result["model"],
                tokens_in=result["tokens_in"],
                tokens_out=result["tokens_out"]
            )

    # ─────────────────────────────────────────────
    # PERSISTENCE
    # ─────────────────────────────────────────────
    def _persist_trace(self, trace: ExecutionTrace):
        """Save trace to SQLite database."""
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()

            cursor.execute('''
                INSERT OR REPLACE INTO traces 
                (trace_id, user_input, start_time, end_time, total_duration_ms,
                 step_count, success, provider, model, total_tokens, total_cost_usd,
                 category, complexity, error, trace_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                trace.trace_id,
                trace.user_input[:500],
                trace.start_time,
                trace.end_time,
                trace.total_duration_ms,
                len(trace.steps),
                1 if trace.success else 0,
                trace.provider_used,
                trace.model_used,
                trace.total_tokens,
                trace.total_cost_usd,
                trace.category,
                trace.complexity,
                trace.error,
                json.dumps(trace.to_dict())
            ))

            for step in trace.steps:
                cursor.execute('''
                    INSERT OR REPLACE INTO trace_steps
                    (step_id, trace_id, step_type, description, start_time, duration_ms,
                     provider, model, tokens_in, tokens_out, cost_usd, success, error)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    step.step_id,
                    trace.trace_id,
                    step.step_type.value,
                    step.description,
                    step.start_time,
                    step.duration_ms,
                    step.provider,
                    step.model,
                    step.tokens_in,
                    step.tokens_out,
                    step.cost_usd,
                    1 if step.success else 0,
                    step.error
                ))

            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Trace persistence error: {e}")

    # ─────────────────────────────────────────────
    # METRICS & REPORTING
    # ─────────────────────────────────────────────
    def get_metrics(self) -> Dict[str, Any]:
        """Get aggregated system metrics."""
        metrics = dict(self._metrics)
        metrics["active_traces"] = len(self._active_traces)
        metrics["total_cost_usd"] = round(metrics["total_cost_usd"], 6)
        metrics["avg_latency_ms"] = round(metrics["avg_latency_ms"], 1)
        metrics["p95_latency_ms"] = round(metrics["p95_latency_ms"], 1)
        return metrics

    def get_recent_traces(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Get recent completed traces."""
        return [t.to_dict() for t in self._completed_traces[-limit:]]

    def print_dashboard(self):
        """Print a human-readable metrics dashboard to console."""
        m = self.get_metrics()
        success_rate = (
            (m["successful_requests"] / m["total_requests"] * 100)
            if m["total_requests"] > 0 else 0
        )

        print("\n" + "=" * 60)
        print("📊 JARVIS EXECUTION METRICS")
        print("=" * 60)
        print(f"  Total Requests:     {m['total_requests']}")
        print(f"  Success Rate:       {success_rate:.1f}%")
        print(f"  Avg Latency:        {m['avg_latency_ms']:.0f}ms")
        print(f"  P95 Latency:        {m['p95_latency_ms']:.0f}ms")
        print(f"  Total Tokens:       {m['total_tokens_used']:,}")
        print(f"  Total Cost:         ${m['total_cost_usd']:.4f}")
        print(f"  Active Traces:      {m['active_traces']}")

        if m["provider_usage"]:
            print(f"\n  Provider Usage:")
            for provider, count in sorted(m["provider_usage"].items(), key=lambda x: -x[1]):
                print(f"    • {provider}: {count} requests")

        if m["category_counts"]:
            print(f"\n  Task Categories:")
            for cat, count in sorted(m["category_counts"].items(), key=lambda x: -x[1]):
                print(f"    • {cat}: {count}")

        print("=" * 60 + "\n")
