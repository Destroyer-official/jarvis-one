"""
State Persistence v1.0 — Crash Recovery & Session Management.

IRONMAN+ Phase 2: Provides automatic state checkpointing so JARVIS can
recover from crashes, resume interrupted tasks, and maintain session
continuity across restarts.

Architecture:
  - AgentState: Complete snapshot of agent state at any point
  - TaskQueue: Persistent queue of pending/in-progress tasks
  - SessionManager: Session lifecycle management
  - CrashRecoveryManager: Detects and resumes from interrupted states
"""

import os
import json
import time
import sqlite3
import threading
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field, asdict
from enum import Enum

from jarvis_one.core.errors import get_logger, log_info, log_warning

logger = get_logger()


class TaskState(Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"  # System crashed while processing


class SessionState(Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    ENDED = "ended"
    CRASHED = "crashed"


@dataclass
class PersistentTask:
    """A task that survives system restarts."""
    task_id: str
    description: str
    state: TaskState
    created_at: float
    updated_at: float
    priority: int = 5          # 1=highest, 10=lowest
    category: str = ""
    sub_tasks: List[str] = field(default_factory=list)
    result: str = ""
    error: str = ""
    retry_count: int = 0
    max_retries: int = 3
    checkpoint_data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'PersistentTask':
        d["state"] = TaskState(d["state"])
        return cls(**d)


@dataclass
class SessionInfo:
    """Information about a JARVIS session."""
    session_id: str
    state: SessionState
    start_time: float
    end_time: float = 0.0
    interactions: int = 0
    tasks_completed: int = 0
    tasks_failed: int = 0
    last_user_input: str = ""
    crash_data: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d


class StatePersistence:
    """
    State persistence and crash recovery manager.
    
    Provides:
      1. Automatic state checkpointing after every significant action
      2. Persistent task queue (survives restarts)
      3. Crash detection and recovery
      4. Session management
    """

    def __init__(self, persist_dir: str = "jarvis_memory"):
        self.persist_dir = persist_dir
        os.makedirs(persist_dir, exist_ok=True)

        self._db_path = os.path.join(persist_dir, "state_persistence.db")
        self._lock = threading.Lock()

        # Initialize database
        self._init_db()

        # Current session
        self._current_session: Optional[SessionInfo] = None

        # In-memory task cache
        self._task_cache: Dict[str, PersistentTask] = {}

        # Check for crashed session
        self._check_crash_recovery()

    def _init_db(self):
        """Initialize SQLite database for state persistence."""
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        cursor = conn.cursor()

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                state TEXT,
                start_time REAL,
                end_time REAL DEFAULT 0,
                interactions INTEGER DEFAULT 0,
                tasks_completed INTEGER DEFAULT 0,
                tasks_failed INTEGER DEFAULT 0,
                last_user_input TEXT DEFAULT '',
                crash_data TEXT DEFAULT ''
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                session_id TEXT,
                description TEXT,
                state TEXT,
                created_at REAL,
                updated_at REAL,
                priority INTEGER DEFAULT 5,
                category TEXT DEFAULT '',
                result TEXT DEFAULT '',
                error TEXT DEFAULT '',
                retry_count INTEGER DEFAULT 0,
                max_retries INTEGER DEFAULT 3,
                checkpoint_data TEXT DEFAULT '{}'
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS checkpoints (
                checkpoint_id TEXT PRIMARY KEY,
                session_id TEXT,
                timestamp REAL,
                state_json TEXT,
                description TEXT DEFAULT ''
            )
        ''')

        conn.commit()
        conn.close()

    # ─────────────────────────────────────────────
    # SESSION MANAGEMENT
    # ─────────────────────────────────────────────
    def start_session(self) -> SessionInfo:
        """Start a new JARVIS session."""
        import uuid
        session_id = str(uuid.uuid4())[:12]

        session = SessionInfo(
            session_id=session_id,
            state=SessionState.ACTIVE,
            start_time=time.time()
        )

        with self._lock:
            self._current_session = session
            self._save_session(session)

        log_info(f"[State] Session started: {session_id}")
        return session

    def end_session(self):
        """Gracefully end the current session."""
        if not self._current_session:
            return

        with self._lock:
            self._current_session.state = SessionState.ENDED
            self._current_session.end_time = time.time()
            self._save_session(self._current_session)

        log_info(f"[State] Session ended: {self._current_session.session_id}")

    def record_interaction(self, user_input: str):
        """Record a user interaction in the current session."""
        if not self._current_session:
            return

        with self._lock:
            self._current_session.interactions += 1
            self._current_session.last_user_input = user_input[:500]
            self._save_session(self._current_session)

    def _save_session(self, session: SessionInfo):
        """Save session to database."""
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR REPLACE INTO sessions 
                (session_id, state, start_time, end_time, interactions,
                 tasks_completed, tasks_failed, last_user_input, crash_data)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                session.session_id,
                session.state.value,
                session.start_time,
                session.end_time,
                session.interactions,
                session.tasks_completed,
                session.tasks_failed,
                session.last_user_input,
                session.crash_data
            ))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Failed to save session: {e}")

    # ─────────────────────────────────────────────
    # TASK QUEUE
    # ─────────────────────────────────────────────
    def add_task(self, task_id: str, description: str, priority: int = 5,
                 category: str = "") -> PersistentTask:
        """Add a task to the persistent queue."""
        task = PersistentTask(
            task_id=task_id,
            description=description,
            state=TaskState.PENDING,
            created_at=time.time(),
            updated_at=time.time(),
            priority=priority,
            category=category
        )

        with self._lock:
            self._task_cache[task_id] = task
            self._save_task(task)

        return task

    def update_task_state(self, task_id: str, state: TaskState,
                          result: str = "", error: str = "",
                          checkpoint_data: Optional[Dict] = None):
        """Update a task's state."""
        with self._lock:
            task = self._task_cache.get(task_id)
            if not task:
                return

            task.state = state
            task.updated_at = time.time()
            if result:
                task.result = result
            if error:
                task.error = error
            if checkpoint_data:
                task.checkpoint_data = checkpoint_data

            self._save_task(task)

            # Update session counters
            if self._current_session:
                if state == TaskState.COMPLETED:
                    self._current_session.tasks_completed += 1
                elif state == TaskState.FAILED:
                    self._current_session.tasks_failed += 1
                self._save_session(self._current_session)

    def get_pending_tasks(self) -> List[PersistentTask]:
        """Get all pending tasks ordered by priority."""
        tasks = []
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                SELECT task_id, description, state, created_at, updated_at,
                       priority, category, result, error, retry_count, 
                       max_retries, checkpoint_data
                FROM tasks
                WHERE state IN ('pending', 'interrupted')
                ORDER BY priority ASC, created_at ASC
            ''')

            for row in cursor.fetchall():
                task = PersistentTask(
                    task_id=row[0],
                    description=row[1],
                    state=TaskState(row[2]),
                    created_at=row[3],
                    updated_at=row[4],
                    priority=row[5],
                    category=row[6],
                    result=row[7],
                    error=row[8],
                    retry_count=row[9],
                    max_retries=row[10],
                    checkpoint_data=json.loads(row[11]) if row[11] else {}
                )
                tasks.append(task)

            conn.close()
        except Exception as e:
            logger.warning(f"Failed to get pending tasks: {e}")

        return tasks

    def _save_task(self, task: PersistentTask):
        """Save task to database."""
        try:
            session_id = self._current_session.session_id if self._current_session else ""
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR REPLACE INTO tasks
                (task_id, session_id, description, state, created_at, updated_at,
                 priority, category, result, error, retry_count, max_retries, checkpoint_data)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                task.task_id,
                session_id,
                task.description,
                task.state.value,
                task.created_at,
                task.updated_at,
                task.priority,
                task.category,
                task.result,
                task.error,
                task.retry_count,
                task.max_retries,
                json.dumps(task.checkpoint_data)
            ))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Failed to save task: {e}")

    # ─────────────────────────────────────────────
    # CHECKPOINTING
    # ─────────────────────────────────────────────
    def save_checkpoint(self, state_data: Dict[str, Any], description: str = ""):
        """Save an agent state checkpoint."""
        import uuid
        checkpoint_id = str(uuid.uuid4())[:12]
        session_id = self._current_session.session_id if self._current_session else ""

        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO checkpoints (checkpoint_id, session_id, timestamp, state_json, description)
                VALUES (?, ?, ?, ?, ?)
            ''', (
                checkpoint_id,
                session_id,
                time.time(),
                json.dumps(state_data),
                description
            ))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Failed to save checkpoint: {e}")

    def get_latest_checkpoint(self) -> Optional[Dict[str, Any]]:
        """Get the most recent checkpoint."""
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                SELECT state_json FROM checkpoints
                ORDER BY timestamp DESC LIMIT 1
            ''')
            row = cursor.fetchone()
            conn.close()

            if row:
                return json.loads(row[0])
        except Exception as e:
            logger.warning(f"Failed to get checkpoint: {e}")

        return None

    # ─────────────────────────────────────────────
    # CRASH RECOVERY
    # ─────────────────────────────────────────────
    def _check_crash_recovery(self):
        """Check if the last session crashed and handle recovery."""
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()

            # Find the most recent session
            cursor.execute('''
                SELECT session_id, state, start_time, last_user_input, interactions
                FROM sessions
                ORDER BY start_time DESC LIMIT 1
            ''')
            row = cursor.fetchone()

            if row:
                last_state = row[1]
                if last_state == "active":
                    # Session was active when system stopped — likely a crash
                    crashed_session_id = row[0]
                    last_input = row[3]
                    interactions = row[4]

                    logger.warning(
                        f"[Recovery] Detected crashed session: {crashed_session_id} "
                        f"({interactions} interactions, last input: '{last_input[:50]}')"
                    )

                    # Mark crashed session
                    cursor.execute('''
                        UPDATE sessions SET state = 'crashed', end_time = ?
                        WHERE session_id = ?
                    ''', (time.time(), crashed_session_id))

                    # Mark any in-progress tasks as interrupted
                    cursor.execute('''
                        UPDATE tasks SET state = 'interrupted', updated_at = ?
                        WHERE session_id = ? AND state = 'in_progress'
                    ''', (time.time(), crashed_session_id))

                    conn.commit()

                    # Log interrupted tasks
                    cursor.execute('''
                        SELECT task_id, description FROM tasks
                        WHERE session_id = ? AND state = 'interrupted'
                    ''', (crashed_session_id,))
                    interrupted = cursor.fetchall()
                    if interrupted:
                        for task_id, desc in interrupted:
                            logger.warning(f"[Recovery] Interrupted task: {task_id} — {desc[:80]}")

            conn.close()
        except Exception as e:
            logger.warning(f"Crash recovery check failed: {e}")

    def get_interrupted_tasks(self) -> List[PersistentTask]:
        """Get tasks that were interrupted by a crash."""
        tasks = []
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                SELECT task_id, description, state, created_at, updated_at,
                       priority, category, result, error, retry_count, 
                       max_retries, checkpoint_data
                FROM tasks
                WHERE state = 'interrupted'
                ORDER BY updated_at DESC
            ''')

            for row in cursor.fetchall():
                task = PersistentTask(
                    task_id=row[0],
                    description=row[1],
                    state=TaskState(row[2]),
                    created_at=row[3],
                    updated_at=row[4],
                    priority=row[5],
                    category=row[6],
                    result=row[7],
                    error=row[8],
                    retry_count=row[9],
                    max_retries=row[10],
                    checkpoint_data=json.loads(row[11]) if row[11] else {}
                )
                tasks.append(task)

            conn.close()
        except Exception as e:
            logger.warning(f"Failed to get interrupted tasks: {e}")

        return tasks

    def get_session_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Get recent session history."""
        sessions = []
        try:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                SELECT session_id, state, start_time, end_time, interactions,
                       tasks_completed, tasks_failed
                FROM sessions
                ORDER BY start_time DESC LIMIT ?
            ''', (limit,))

            for row in cursor.fetchall():
                sessions.append({
                    "session_id": row[0],
                    "state": row[1],
                    "start_time": row[2],
                    "end_time": row[3],
                    "duration_min": round((row[3] - row[2]) / 60, 1) if row[3] > 0 else 0,
                    "interactions": row[4],
                    "tasks_completed": row[5],
                    "tasks_failed": row[6],
                })

            conn.close()
        except Exception as e:
            logger.warning(f"Failed to get session history: {e}")

        return sessions
