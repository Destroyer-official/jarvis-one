"""
Task Queue Manager for JARVIS Iron Man Level Multi-Tasking

This module implements a sophisticated task queue system that enables
true parallel execution of multiple tasks simultaneously, with priority
scheduling, resource management, and intelligent load balancing.
"""

import asyncio
import logging
import uuid
import time
from typing import Dict, List, Optional, Any, Callable, Union
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from enum import Enum
import heapq
from pathlib import Path
import json

logger = logging.getLogger(__name__)


class TaskPriority(Enum):
    """Task priority levels."""
    CRITICAL = 1
    HIGH = 2
    NORMAL = 3
    LOW = 4
    BACKGROUND = 5


class TaskStatus(Enum):
    """Task execution status."""
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"


@dataclass
class QueuedTask:
    """Represents a task in the queue."""
    task_id: str
    description: str
    priority: TaskPriority
    execute_func: Callable
    params: Dict[str, Any] = field(default_factory=dict)
    callback: Optional[Callable] = None
    timeout: float = 300.0  # 5 minutes default
    retry_count: int = 0
    max_retries: int = 3
    created_at: datetime = field(default_factory=datetime.now)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    status: TaskStatus = TaskStatus.QUEUED
    result: Any = None
    error: Optional[str] = None
    resource_requirements: Dict[str, float] = field(default_factory=dict)
    dependencies: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    
    def __lt__(self, other):
        """For priority queue ordering."""
        if self.priority.value != other.priority.value:
            return self.priority.value < other.priority.value
        return self.created_at < other.created_at


@dataclass
class WorkerStats:
    """Statistics for a worker."""
    worker_id: int
    tasks_completed: int = 0
    tasks_failed: int = 0
    total_execution_time: float = 0.0
    current_task: Optional[str] = None
    is_busy: bool = False
    last_activity: datetime = field(default_factory=datetime.now)


@dataclass
class QueueStats:
    """Statistics for the task queue."""
    total_tasks_processed: int = 0
    tasks_completed: int = 0
    tasks_failed: int = 0
    tasks_cancelled: int = 0
    average_execution_time: float = 0.0
    queue_length: int = 0
    active_workers: int = 0
    system_load: float = 0.0
    uptime: timedelta = field(default_factory=lambda: timedelta(0))


class TaskQueueManager:
    """
    Advanced task queue manager for parallel execution.
    
    Features:
    - Priority-based task scheduling
    - Parallel execution with configurable worker count
    - Resource management and load balancing
    - Task dependencies and retry logic
    - Comprehensive monitoring and statistics
    - Automatic scaling based on load
    - Task persistence and recovery
    """
    
    def __init__(
        self,
        max_workers: int = 10,
        enable_auto_scaling: bool = True,
        max_queue_size: int = 1000,
        stats_file: Optional[str] = "jarvis_task_stats.json"
    ):
        """
        Initialize task queue manager.
        
        Args:
            max_workers: Maximum number of worker tasks
            enable_auto_scaling: Whether to automatically scale workers
            max_queue_size: Maximum queue size
            stats_file: File to persist statistics
        """
        self.max_workers = max_workers
        self.enable_auto_scaling = enable_auto_scaling
        self.max_queue_size = max_queue_size
        self.stats_file = Path(stats_file) if stats_file else None
        
        # Task management
        self.task_queue = asyncio.PriorityQueue(maxsize=max_queue_size)
        self.active_tasks: Dict[str, QueuedTask] = {}
        self.completed_tasks: Dict[str, QueuedTask] = {}
        self.task_history: List[QueuedTask] = []
        
        # Worker management
        self.workers: List[asyncio.Task] = []
        self.worker_stats: Dict[int, WorkerStats] = {}
        self.current_workers = 0
        
        # System state
        self.is_running = False
        self.start_time = None
        self.stats = QueueStats()
        
        # Resource management
        self.resource_limits = {
            'cpu': 80.0,  # Max CPU usage percentage
            'memory': 80.0,  # Max memory usage percentage
            'concurrent_tasks': max_workers
        }
        
        # Task dependencies
        self.dependency_graph: Dict[str, List[str]] = {}
        self.completed_dependencies: set = set()
        
        logger.info(f"Task Queue Manager initialized with {max_workers} max workers")
    
    async def start(self) -> bool:
        """
        Start the task queue manager.
        
        Returns:
            True if started successfully
        """
        if self.is_running:
            logger.warning("Task queue manager is already running")
            return True
        
        try:
            logger.info("🚀 Starting Task Queue Manager...")
            
            self.is_running = True
            self.start_time = datetime.now()
            
            # Start initial workers
            initial_workers = min(3, self.max_workers)  # Start with 3 workers
            for i in range(initial_workers):
                await self._start_worker(i)
            
            # Start monitoring task
            self.monitor_task = asyncio.create_task(self._monitor_system())
            
            # Load persisted stats if available
            await self._load_stats()
            
            logger.info(f"✅ Task Queue Manager started with {initial_workers} workers")
            return True
            
        except Exception as e:
            logger.error(f"❌ Failed to start Task Queue Manager: {e}")
            self.is_running = False
            return False
    
    async def stop(self):
        """Stop the task queue manager gracefully."""
        if not self.is_running:
            return
        
        logger.info("🛑 Stopping Task Queue Manager...")
        
        self.is_running = False
        
        # Cancel all workers
        for worker in self.workers:
            worker.cancel()
        
        # Wait for workers to finish
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
        
        # Cancel monitoring
        if hasattr(self, 'monitor_task'):
            self.monitor_task.cancel()
            try:
                await self.monitor_task
            except asyncio.CancelledError:
                pass
        
        # Save stats
        await self._save_stats()
        
        logger.info("✅ Task Queue Manager stopped")
    
    async def submit_task(
        self,
        description: str,
        execute_func: Callable,
        priority: TaskPriority = TaskPriority.NORMAL,
        params: Optional[Dict[str, Any]] = None,
        callback: Optional[Callable] = None,
        timeout: float = 300.0,
        max_retries: int = 3,
        dependencies: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        resource_requirements: Optional[Dict[str, float]] = None
    ) -> str:
        """
        Submit a task to the queue.
        
        Args:
            description: Task description
            execute_func: Function to execute
            priority: Task priority
            params: Parameters for the function
            callback: Callback function for completion
            timeout: Task timeout in seconds
            max_retries: Maximum retry attempts
            dependencies: List of task IDs this task depends on
            tags: Tags for task categorization
            resource_requirements: Resource requirements
            
        Returns:
            Task ID
        """
        task_id = str(uuid.uuid4())
        
        task = QueuedTask(
            task_id=task_id,
            description=description,
            priority=priority,
            execute_func=execute_func,
            params=params or {},
            callback=callback,
            timeout=timeout,
            max_retries=max_retries,
            dependencies=dependencies or [],
            tags=tags or [],
            resource_requirements=resource_requirements or {}
        )
        
        # Check dependencies
        if dependencies:
            self.dependency_graph[task_id] = dependencies
            
            # Check if dependencies are met
            if not all(dep in self.completed_dependencies for dep in dependencies):
                logger.info(f"Task {task_id} waiting for dependencies: {dependencies}")
                # Store task but don't queue it yet
                self.active_tasks[task_id] = task
                return task_id
        
        # Queue the task
        try:
            await self.task_queue.put(task)
            self.active_tasks[task_id] = task
            self.stats.queue_length = self.task_queue.qsize()
            
            logger.info(f"✅ Task queued: {task_id} - {description[:50]}...")
            
            # Auto-scale if needed
            if self.enable_auto_scaling:
                await self._check_auto_scaling()
            
            return task_id
            
        except asyncio.QueueFull:
            logger.error(f"❌ Task queue is full, cannot submit task: {description}")
            raise Exception("Task queue is full")
    
    async def cancel_task(self, task_id: str) -> bool:
        """
        Cancel a task.
        
        Args:
            task_id: Task ID to cancel
            
        Returns:
            True if cancelled successfully
        """
        if task_id in self.active_tasks:
            task = self.active_tasks[task_id]
            task.status = TaskStatus.CANCELLED
            
            # Remove from active tasks
            del self.active_tasks[task_id]
            
            # Add to completed tasks
            task.completed_at = datetime.now()
            self.completed_tasks[task_id] = task
            self.stats.tasks_cancelled += 1
            
            logger.info(f"✅ Task cancelled: {task_id}")
            return True
        
        logger.warning(f"⚠️ Task not found for cancellation: {task_id}")
        return False
    
    async def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """
        Get status of a specific task.
        
        Args:
            task_id: Task ID
            
        Returns:
            Task status information
        """
        # Check active tasks
        if task_id in self.active_tasks:
            task = self.active_tasks[task_id]
            return self._task_to_dict(task)
        
        # Check completed tasks
        if task_id in self.completed_tasks:
            task = self.completed_tasks[task_id]
            return self._task_to_dict(task)
        
        return None
    
    def get_queue_status(self) -> Dict[str, Any]:
        """Get comprehensive queue status."""
        # Update stats
        self.stats.queue_length = self.task_queue.qsize()
        self.stats.active_workers = len([w for w in self.worker_stats.values() if w.is_busy])
        
        if self.start_time:
            self.stats.uptime = datetime.now() - self.start_time
        
        # Calculate system load
        try:
            import psutil
            self.stats.system_load = psutil.cpu_percent()
        except ImportError:
            self.stats.system_load = 0.0
        
        return {
            'is_running': self.is_running,
            'queue_length': self.stats.queue_length,
            'active_tasks': len(self.active_tasks),
            'completed_tasks': len(self.completed_tasks),
            'total_workers': len(self.workers),
            'active_workers': self.stats.active_workers,
            'stats': {
                'total_processed': self.stats.total_tasks_processed,
                'completed': self.stats.tasks_completed,
                'failed': self.stats.tasks_failed,
                'cancelled': self.stats.tasks_cancelled,
                'average_execution_time': self.stats.average_execution_time,
                'system_load': self.stats.system_load,
                'uptime': str(self.stats.uptime)
            },
            'worker_stats': {
                worker_id: {
                    'tasks_completed': stats.tasks_completed,
                    'tasks_failed': stats.tasks_failed,
                    'is_busy': stats.is_busy,
                    'current_task': stats.current_task,
                    'avg_execution_time': (
                        stats.total_execution_time / max(stats.tasks_completed, 1)
                    )
                }
                for worker_id, stats in self.worker_stats.items()
            }
        }
    
    async def _start_worker(self, worker_id: int):
        """Start a worker task."""
        worker_task = asyncio.create_task(self._worker(worker_id))
        self.workers.append(worker_task)
        self.worker_stats[worker_id] = WorkerStats(worker_id=worker_id)
        self.current_workers += 1
        
        logger.info(f"✅ Started worker {worker_id}")
    
    async def _worker(self, worker_id: int):
        """Worker task that processes queued tasks."""
        worker_stats = self.worker_stats[worker_id]
        
        logger.info(f"Worker {worker_id} started")
        
        while self.is_running:
            try:
                # Get task from queue with timeout
                try:
                    task = await asyncio.wait_for(self.task_queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                
                # Update worker status
                worker_stats.is_busy = True
                worker_stats.current_task = task.task_id
                worker_stats.last_activity = datetime.now()
                
                # Update task status
                task.status = TaskStatus.RUNNING
                task.started_at = datetime.now()
                
                logger.info(f"Worker {worker_id} executing task: {task.task_id}")
                
                # Execute task
                await self._execute_task(task, worker_stats)
                
                # Mark task as done in queue
                self.task_queue.task_done()
                
            except asyncio.CancelledError:
                logger.info(f"Worker {worker_id} cancelled")
                break
            except Exception as e:
                logger.error(f"Worker {worker_id} error: {e}")
                continue
            finally:
                # Reset worker status
                worker_stats.is_busy = False
                worker_stats.current_task = None
        
        logger.info(f"Worker {worker_id} stopped")
    
    async def _execute_task(self, task: QueuedTask, worker_stats: WorkerStats):
        """Execute a single task."""
        start_time = time.time()
        
        try:
            # Check resource constraints
            if not await self._check_resource_constraints(task):
                logger.warning(f"Task {task.task_id} delayed due to resource constraints")
                # Put task back in queue
                await self.task_queue.put(task)
                return
            
            # Execute the task function
            if asyncio.iscoroutinefunction(task.execute_func):
                result = await asyncio.wait_for(
                    task.execute_func(**task.params),
                    timeout=task.timeout
                )
            else:
                result = await asyncio.wait_for(
                    asyncio.to_thread(task.execute_func, **task.params),
                    timeout=task.timeout
                )
            
            # Task completed successfully
            execution_time = time.time() - start_time
            
            task.status = TaskStatus.COMPLETED
            task.result = result
            task.completed_at = datetime.now()
            
            # Update statistics
            worker_stats.tasks_completed += 1
            worker_stats.total_execution_time += execution_time
            
            self.stats.total_tasks_processed += 1
            self.stats.tasks_completed += 1
            
            # Update average execution time
            if self.stats.tasks_completed > 0:
                total_time = (self.stats.average_execution_time * (self.stats.tasks_completed - 1) + execution_time)
                self.stats.average_execution_time = total_time / self.stats.tasks_completed
            
            # Move to completed tasks
            self.completed_tasks[task.task_id] = task
            if task.task_id in self.active_tasks:
                del self.active_tasks[task.task_id]
            
            # Mark as completed dependency
            self.completed_dependencies.add(task.task_id)
            
            # Check for dependent tasks
            await self._check_dependent_tasks(task.task_id)
            
            # Call callback if provided
            if task.callback:
                try:
                    if asyncio.iscoroutinefunction(task.callback):
                        await task.callback(task.result)
                    else:
                        task.callback(task.result)
                except Exception as e:
                    logger.error(f"Task callback error: {e}")
            
            logger.info(f"✅ Task completed: {task.task_id} in {execution_time:.2f}s")
            
        except asyncio.TimeoutError:
            # Task timed out
            execution_time = time.time() - start_time
            
            task.status = TaskStatus.FAILED
            task.error = f"Task timed out after {task.timeout}s"
            task.completed_at = datetime.now()
            
            await self._handle_task_failure(task, worker_stats, execution_time)
            
        except Exception as e:
            # Task failed
            execution_time = time.time() - start_time
            
            task.status = TaskStatus.FAILED
            task.error = str(e)
            task.completed_at = datetime.now()
            
            await self._handle_task_failure(task, worker_stats, execution_time)
    
    async def _handle_task_failure(self, task: QueuedTask, worker_stats: WorkerStats, execution_time: float):
        """Handle task failure with retry logic."""
        logger.error(f"❌ Task failed: {task.task_id} - {task.error}")
        
        # Update statistics
        worker_stats.tasks_failed += 1
        self.stats.total_tasks_processed += 1
        self.stats.tasks_failed += 1
        
        # Check if we should retry
        if task.retry_count < task.max_retries:
            task.retry_count += 1
            task.status = TaskStatus.QUEUED
            task.started_at = None
            task.completed_at = None
            
            # Add delay before retry
            await asyncio.sleep(min(2 ** task.retry_count, 30))  # Exponential backoff, max 30s
            
            # Put back in queue
            await self.task_queue.put(task)
            
            logger.info(f"🔄 Retrying task: {task.task_id} (attempt {task.retry_count + 1}/{task.max_retries + 1})")
        else:
            # Max retries reached, mark as permanently failed
            self.completed_tasks[task.task_id] = task
            if task.task_id in self.active_tasks:
                del self.active_tasks[task.task_id]
            
            logger.error(f"💀 Task permanently failed: {task.task_id} after {task.max_retries} retries")
    
    async def _check_resource_constraints(self, task: QueuedTask) -> bool:
        """Check if task can run within resource constraints."""
        try:
            import psutil
            
            # Check CPU usage
            cpu_usage = psutil.cpu_percent(interval=0.1)
            if cpu_usage > self.resource_limits['cpu']:
                return False
            
            # Check memory usage
            memory_usage = psutil.virtual_memory().percent
            if memory_usage > self.resource_limits['memory']:
                return False
            
            # Check concurrent task limit
            active_count = len([t for t in self.active_tasks.values() if t.status == TaskStatus.RUNNING])
            if active_count >= self.resource_limits['concurrent_tasks']:
                return False
            
            return True
            
        except ImportError:
            # psutil not available, allow task to run
            return True
        except Exception as e:
            logger.warning(f"Resource check error: {e}")
            return True
    
    async def _check_dependent_tasks(self, completed_task_id: str):
        """Check for tasks waiting on this dependency."""
        waiting_tasks = []
        
        for task_id, task in self.active_tasks.items():
            if (task.status == TaskStatus.QUEUED and 
                completed_task_id in task.dependencies and
                task_id not in [t.task_id for t in waiting_tasks]):
                
                # Check if all dependencies are now met
                if all(dep in self.completed_dependencies for dep in task.dependencies):
                    waiting_tasks.append(task)
        
        # Queue waiting tasks
        for task in waiting_tasks:
            await self.task_queue.put(task)
            logger.info(f"✅ Queued dependent task: {task.task_id}")
    
    async def _check_auto_scaling(self):
        """Check if we need to scale workers up or down."""
        if not self.enable_auto_scaling:
            return
        
        queue_size = self.task_queue.qsize()
        active_workers = len([w for w in self.worker_stats.values() if w.is_busy])
        
        # Scale up if queue is building up and we have capacity
        if (queue_size > active_workers * 2 and 
            len(self.workers) < self.max_workers):
            
            new_worker_id = len(self.workers)
            await self._start_worker(new_worker_id)
            logger.info(f"📈 Scaled up: Added worker {new_worker_id}")
        
        # Scale down if we have too many idle workers
        elif (queue_size == 0 and 
              len(self.workers) > 3 and  # Keep minimum 3 workers
              active_workers < len(self.workers) * 0.3):  # Less than 30% utilization
            
            # Cancel the last worker
            if self.workers:
                worker_to_remove = self.workers.pop()
                worker_to_remove.cancel()
                self.current_workers -= 1
                logger.info(f"📉 Scaled down: Removed worker")
    
    async def _monitor_system(self):
        """Monitor system health and performance."""
        while self.is_running:
            try:
                # Update system metrics
                await self._update_system_metrics()
                
                # Check for stuck tasks
                await self._check_stuck_tasks()
                
                # Clean up old completed tasks
                await self._cleanup_old_tasks()
                
                # Save stats periodically
                if self.stats_file and self.stats.total_tasks_processed % 10 == 0:
                    await self._save_stats()
                
                # Sleep for monitoring interval
                await asyncio.sleep(30)  # Monitor every 30 seconds
                
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Monitoring error: {e}")
                await asyncio.sleep(30)
    
    async def _update_system_metrics(self):
        """Update system performance metrics."""
        try:
            import psutil
            
            # Update resource usage
            self.stats.system_load = psutil.cpu_percent()
            
            # Update queue length
            self.stats.queue_length = self.task_queue.qsize()
            
            # Update active workers
            self.stats.active_workers = len([w for w in self.worker_stats.values() if w.is_busy])
            
        except ImportError:
            pass
        except Exception as e:
            logger.warning(f"Metrics update error: {e}")
    
    async def _check_stuck_tasks(self):
        """Check for tasks that might be stuck."""
        current_time = datetime.now()
        stuck_threshold = timedelta(minutes=10)  # 10 minutes
        
        for task_id, task in self.active_tasks.items():
            if (task.status == TaskStatus.RUNNING and 
                task.started_at and 
                current_time - task.started_at > stuck_threshold):
                
                logger.warning(f"⚠️ Potentially stuck task detected: {task_id}")
                # Could implement automatic task cancellation here
    
    async def _cleanup_old_tasks(self):
        """Clean up old completed tasks to prevent memory leaks."""
        if len(self.completed_tasks) > 1000:  # Keep last 1000 completed tasks
            # Sort by completion time and keep the most recent
            sorted_tasks = sorted(
                self.completed_tasks.items(),
                key=lambda x: x[1].completed_at or datetime.min,
                reverse=True
            )
            
            # Keep only the most recent 1000
            self.completed_tasks = dict(sorted_tasks[:1000])
            
            logger.info(f"🧹 Cleaned up old completed tasks, kept {len(self.completed_tasks)}")
    
    def _task_to_dict(self, task: QueuedTask) -> Dict[str, Any]:
        """Convert task to dictionary for serialization."""
        return {
            'task_id': task.task_id,
            'description': task.description,
            'priority': task.priority.name,
            'status': task.status.value,
            'created_at': task.created_at.isoformat(),
            'started_at': task.started_at.isoformat() if task.started_at else None,
            'completed_at': task.completed_at.isoformat() if task.completed_at else None,
            'retry_count': task.retry_count,
            'max_retries': task.max_retries,
            'error': task.error,
            'dependencies': task.dependencies,
            'tags': task.tags,
            'execution_time': (
                (task.completed_at - task.started_at).total_seconds()
                if task.started_at and task.completed_at else None
            )
        }
    
    async def _save_stats(self):
        """Save statistics to file."""
        if not self.stats_file:
            return
        
        try:
            stats_data = {
                'timestamp': datetime.now().isoformat(),
                'stats': {
                    'total_tasks_processed': self.stats.total_tasks_processed,
                    'tasks_completed': self.stats.tasks_completed,
                    'tasks_failed': self.stats.tasks_failed,
                    'tasks_cancelled': self.stats.tasks_cancelled,
                    'average_execution_time': self.stats.average_execution_time,
                    'uptime': str(self.stats.uptime)
                },
                'worker_stats': {
                    str(worker_id): {
                        'tasks_completed': stats.tasks_completed,
                        'tasks_failed': stats.tasks_failed,
                        'total_execution_time': stats.total_execution_time
                    }
                    for worker_id, stats in self.worker_stats.items()
                }
            }
            
            self.stats_file.write_text(json.dumps(stats_data, indent=2))
            
        except Exception as e:
            logger.error(f"Failed to save stats: {e}")
    
    async def _load_stats(self):
        """Load statistics from file."""
        if not self.stats_file or not self.stats_file.exists():
            return
        
        try:
            stats_data = json.loads(self.stats_file.read_text())
            
            # Restore stats
            if 'stats' in stats_data:
                stats = stats_data['stats']
                self.stats.total_tasks_processed = stats.get('total_tasks_processed', 0)
                self.stats.tasks_completed = stats.get('tasks_completed', 0)
                self.stats.tasks_failed = stats.get('tasks_failed', 0)
                self.stats.tasks_cancelled = stats.get('tasks_cancelled', 0)
                self.stats.average_execution_time = stats.get('average_execution_time', 0.0)
            
            logger.info("✅ Statistics loaded from file")
            
        except Exception as e:
            logger.error(f"Failed to load stats: {e}")


# Convenience functions
async def create_task_queue_manager(max_workers: int = 10) -> TaskQueueManager:
    """Create and start a task queue manager."""
    manager = TaskQueueManager(max_workers=max_workers)
    success = await manager.start()
    
    if success:
        logger.info("✅ Task Queue Manager ready for Iron Man level multi-tasking!")
        return manager
    else:
        logger.error("❌ Task Queue Manager failed to start")
        return None