"""
Agent Blackboard v1.0 — Shared Memory for Multi-Agent Coordination.

IRONMAN+ Phase 3: Provides a shared communication space for inter-agent
coordination, task delegation, and result aggregation.

Architecture:
  - Blackboard: Shared memory space with typed entries
  - TaskDelegation: Protocol for agent-to-agent task passing
  - ResultAggregation: Combine results from multiple agents
  - ConflictResolution: Handle disagreements between agents
"""

import time
import threading
from typing import Dict, List, Any, Optional, Callable
from dataclasses import dataclass, field
from enum import Enum
from collections import defaultdict

from jarvis_one.core.errors import get_logger, log_info

logger = get_logger()


class EntryType(Enum):
    OBSERVATION = "observation"  # Something noticed about the environment  
    HYPOTHESIS = "hypothesis"    # A proposed explanation or solution
    FACT = "fact"                # Verified information
    REQUEST = "request"          # A request for another agent to act
    RESULT = "result"            # Result from a completed action
    CONFLICT = "conflict"        # Contradictory information


class Priority(Enum):
    LOW = 1
    NORMAL = 5
    HIGH = 8
    CRITICAL = 10


@dataclass
class BlackboardEntry:
    """A single entry on the blackboard."""
    entry_id: str
    entry_type: EntryType
    source_agent: str        # Which agent posted this
    content: str
    priority: Priority = Priority.NORMAL
    timestamp: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)
    references: List[str] = field(default_factory=list)  # IDs of related entries
    consumed_by: List[str] = field(default_factory=list)  # Agents that have read this
    ttl: float = 0.0        # Time-to-live in seconds (0 = permanent)

    def __post_init__(self):
        if self.timestamp == 0:
            self.timestamp = time.time()


@dataclass
class DelegatedTask:
    """A task delegated from one agent to another."""
    task_id: str
    from_agent: str
    to_agent: str
    description: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    priority: Priority = Priority.NORMAL
    deadline: float = 0.0      # Unix timestamp deadline
    status: str = "pending"    # pending, in_progress, completed, failed
    result: Any = None
    created_at: float = 0.0
    completed_at: float = 0.0

    def __post_init__(self):
        if self.created_at == 0:
            self.created_at = time.time()


class AgentBlackboard:
    """
    Shared communication space for multi-agent coordination.
    
    Features:
      1. Posted observations, facts, and hypotheses visible to all agents
      2. Task delegation protocol (agent A → agent B)
      3. Result aggregation from multiple agents
      4. Conflict detection when agents disagree
      5. Priority-based entry ordering
      6. TTL-based automatic cleanup
    """

    def __init__(self):
        self._entries: Dict[str, BlackboardEntry] = {}
        self._tasks: Dict[str, DelegatedTask] = {}
        self._subscribers: Dict[str, List[Callable]] = defaultdict(list)
        self._lock = threading.Lock()
        self._entry_counter = 0

        self._stats = {
            "total_entries": 0,
            "total_delegations": 0,
            "total_conflicts": 0,
            "entries_by_type": defaultdict(int),
            "entries_by_agent": defaultdict(int),
        }

    # ─────────────────────────────────────────────
    # POSTING ENTRIES
    # ─────────────────────────────────────────────
    def post(self, source_agent: str, entry_type: EntryType, content: str,
             priority: Priority = Priority.NORMAL, metadata: Optional[Dict] = None,
             references: Optional[List[str]] = None, ttl: float = 0.0) -> str:
        """
        Post an entry to the blackboard.
        
        Args:
            source_agent: Name of the posting agent
            entry_type: Type of entry (OBSERVATION, FACT, REQUEST, etc.)
            content: The entry content
            priority: Entry priority
            metadata: Optional metadata dict
            references: IDs of related entries
            ttl: Time-to-live in seconds (0 = permanent)
            
        Returns:
            Entry ID
        """
        with self._lock:
            self._entry_counter += 1
            entry_id = f"bb_{self._entry_counter}"

            entry = BlackboardEntry(
                entry_id=entry_id,
                entry_type=entry_type,
                source_agent=source_agent,
                content=content,
                priority=priority,
                metadata=metadata or {},
                references=references or [],
                ttl=ttl,
            )

            self._entries[entry_id] = entry
            self._stats["total_entries"] += 1
            self._stats["entries_by_type"][entry_type.value] += 1
            self._stats["entries_by_agent"][source_agent] += 1

            # Check for conflicts
            if entry_type in [EntryType.FACT, EntryType.HYPOTHESIS]:
                self._check_conflicts(entry)

            # Notify subscribers
            self._notify_subscribers(entry)

        return entry_id

    def get(self, entry_id: str) -> Optional[BlackboardEntry]:
        """Get a specific entry by ID."""
        return self._entries.get(entry_id)

    def query(self, entry_type: Optional[EntryType] = None,
              source_agent: Optional[str] = None,
              min_priority: Priority = Priority.LOW,
              limit: int = 20) -> List[BlackboardEntry]:
        """
        Query the blackboard for entries matching criteria.
        
        Args:
            entry_type: Filter by entry type
            source_agent: Filter by source agent
            min_priority: Minimum priority threshold
            limit: Maximum results
            
        Returns:
            List of matching entries, sorted by priority (highest first)
        """
        self._cleanup_expired()

        with self._lock:
            results = []
            for entry in self._entries.values():
                if entry_type and entry.entry_type != entry_type:
                    continue
                if source_agent and entry.source_agent != source_agent:
                    continue
                if entry.priority.value < min_priority.value:
                    continue
                results.append(entry)

            # Sort by priority (desc) then timestamp (desc)
            results.sort(key=lambda e: (e.priority.value, e.timestamp), reverse=True)
            return results[:limit]

    def consume(self, entry_id: str, agent_name: str) -> Optional[BlackboardEntry]:
        """Mark an entry as consumed by an agent."""
        entry = self._entries.get(entry_id)
        if entry and agent_name not in entry.consumed_by:
            entry.consumed_by.append(agent_name)
        return entry

    # ─────────────────────────────────────────────
    # TASK DELEGATION
    # ─────────────────────────────────────────────
    def delegate_task(self, from_agent: str, to_agent: str, description: str,
                      parameters: Optional[Dict] = None,
                      priority: Priority = Priority.NORMAL,
                      deadline: float = 0.0) -> str:
        """
        Delegate a task from one agent to another.
        
        Returns:
            Task ID
        """
        with self._lock:
            task_id = f"task_{len(self._tasks) + 1}"

            task = DelegatedTask(
                task_id=task_id,
                from_agent=from_agent,
                to_agent=to_agent,
                description=description,
                parameters=parameters or {},
                priority=priority,
                deadline=deadline,
            )

            self._tasks[task_id] = task
            self._stats["total_delegations"] += 1

            # Also post as a REQUEST on the blackboard
            self.post(
                source_agent=from_agent,
                entry_type=EntryType.REQUEST,
                content=f"Task delegated to {to_agent}: {description}",
                priority=priority,
                metadata={"task_id": task_id, "to_agent": to_agent},
            )

        log_info(f"[Blackboard] Task delegated: {from_agent} → {to_agent}: {description[:60]}")
        return task_id

    def complete_task(self, task_id: str, result: Any = None, success: bool = True):
        """Mark a delegated task as completed."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return

            task.status = "completed" if success else "failed"
            task.result = result
            task.completed_at = time.time()

            # Post result to blackboard
            self.post(
                source_agent=task.to_agent,
                entry_type=EntryType.RESULT,
                content=str(result)[:500] if result else "Task completed",
                metadata={"task_id": task_id, "success": success},
            )

    def get_pending_tasks(self, agent_name: str) -> List[DelegatedTask]:
        """Get all pending tasks for a specific agent."""
        return [
            t for t in self._tasks.values()
            if t.to_agent == agent_name and t.status == "pending"
        ]

    # ─────────────────────────────────────────────
    # RESULT AGGREGATION
    # ─────────────────────────────────────────────
    def aggregate_results(self, entry_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Aggregate results from multiple blackboard entries.
        Useful for combining outputs from multiple agents working on sub-tasks.
        """
        if entry_ids:
            entries = [self._entries[eid] for eid in entry_ids if eid in self._entries]
        else:
            entries = [
                e for e in self._entries.values()
                if e.entry_type == EntryType.RESULT
            ]

        if not entries:
            return {"results": [], "count": 0}

        return {
            "results": [
                {
                    "agent": e.source_agent,
                    "content": e.content,
                    "priority": e.priority.value,
                    "metadata": e.metadata,
                }
                for e in sorted(entries, key=lambda x: x.priority.value, reverse=True)
            ],
            "count": len(entries),
            "agents_contributing": list(set(e.source_agent for e in entries)),
        }

    # ─────────────────────────────────────────────
    # CONFLICT DETECTION
    # ─────────────────────────────────────────────
    def _check_conflicts(self, new_entry: BlackboardEntry):
        """Check if new entry conflicts with existing entries."""
        for existing in self._entries.values():
            if existing.entry_id == new_entry.entry_id:
                continue
            if existing.entry_type not in [EntryType.FACT, EntryType.HYPOTHESIS]:
                continue
            if existing.source_agent == new_entry.source_agent:
                continue

            # Simple conflict detection: same topic, different content
            # (In a production system, this would use semantic similarity)
            if (len(set(new_entry.content.lower().split()) &
                    set(existing.content.lower().split())) > 3 and
                new_entry.content != existing.content):

                conflict_id = self.post(
                    source_agent="system",
                    entry_type=EntryType.CONFLICT,
                    content=f"Potential conflict between {new_entry.source_agent} and {existing.source_agent}",
                    priority=Priority.HIGH,
                    references=[new_entry.entry_id, existing.entry_id],
                    metadata={
                        "entry_a": new_entry.entry_id,
                        "agent_a": new_entry.source_agent,
                        "entry_b": existing.entry_id,
                        "agent_b": existing.source_agent,
                    }
                )
                self._stats["total_conflicts"] += 1

    # ─────────────────────────────────────────────
    # SUBSCRIPTIONS
    # ─────────────────────────────────────────────
    def subscribe(self, agent_name: str, callback: Callable):
        """Subscribe an agent to receive notifications for new entries."""
        self._subscribers[agent_name].append(callback)

    def _notify_subscribers(self, entry: BlackboardEntry):
        """Notify all subscribers about a new entry."""
        for agent_name, callbacks in self._subscribers.items():
            if agent_name != entry.source_agent:
                for callback in callbacks:
                    try:
                        callback(entry)
                    except Exception as e:
                        logger.warning(f"Subscriber notification failed for {agent_name}: {e}")

    # ─────────────────────────────────────────────
    # CLEANUP & STATS
    # ─────────────────────────────────────────────
    def _cleanup_expired(self):
        """Remove entries that have exceeded their TTL."""
        now = time.time()
        expired = [
            eid for eid, entry in self._entries.items()
            if entry.ttl > 0 and (now - entry.timestamp) > entry.ttl
        ]
        for eid in expired:
            del self._entries[eid]

    def clear(self):
        """Clear all entries from the blackboard."""
        with self._lock:
            self._entries.clear()
            self._tasks.clear()

    def get_stats(self) -> Dict[str, Any]:
        """Get blackboard statistics."""
        stats = dict(self._stats)
        stats["entries_by_type"] = dict(stats["entries_by_type"])
        stats["entries_by_agent"] = dict(stats["entries_by_agent"])
        stats["active_entries"] = len(self._entries)
        stats["active_tasks"] = len([t for t in self._tasks.values() if t.status == "pending"])
        return stats

    def get_summary(self) -> str:
        """Get a human-readable summary of the blackboard state."""
        self._cleanup_expired()

        lines = [f"📋 Blackboard: {len(self._entries)} entries, {len(self._tasks)} tasks"]

        # Recent high-priority entries
        high_priority = [
            e for e in self._entries.values()
            if e.priority.value >= Priority.HIGH.value
        ]
        if high_priority:
            lines.append(f"  ⚠️ {len(high_priority)} high-priority entries")

        # Pending tasks
        pending = [t for t in self._tasks.values() if t.status == "pending"]
        if pending:
            lines.append(f"  📌 {len(pending)} pending tasks")

        # Conflicts
        conflicts = [e for e in self._entries.values() if e.entry_type == EntryType.CONFLICT]
        if conflicts:
            lines.append(f"  ⚡ {len(conflicts)} conflicts detected")

        return "\n".join(lines)
