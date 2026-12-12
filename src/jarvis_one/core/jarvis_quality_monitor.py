"""
JARVIS Quality Monitoring and Diagnostics System

This module implements comprehensive monitoring and diagnostics for JARVIS AI
response quality, conversation flow, model performance, memory system health,
and task execution success rates.

Validates: Requirements 7.4, 7.5 (Monitoring and Diagnostics)
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, asdict
from collections import defaultdict, deque
import threading
import psutil

logger = logging.getLogger(__name__)


@dataclass
class ConversationFlowMetrics:
    """Metrics for conversation flow analysis"""
    conversation_id: str
    start_time: datetime
    end_time: Optional[datetime]
    user_input: str
    response_type: str  # simple, complex, delegated, etc.
    model_used: Optional[str]
    processing_time: float
    quality_score: float
    success: bool
    error_details: Optional[str] = None


@dataclass
class ModelPerformanceSnapshot:
    """Snapshot of model performance at a point in time"""
    timestamp: datetime
    model_name: str
    health_score: float
    response_time: float
    success_rate: float
    memory_usage_mb: float
    cpu_usage_percent: float
    active_requests: int


@dataclass
class MemorySystemHealth:
    """Memory system health metrics"""
    timestamp: datetime
    total_memories: int
    recent_operations: int
    operation_success_rate: float
    average_retrieval_time: float
    storage_size_mb: float
    error_count: int
    last_error: Optional[str] = None


@dataclass
class TaskExecutionMetrics:
    """Task execution success metrics"""
    timestamp: datetime
    task_type: str
    execution_method: str
    success: bool
    validation_score: float
    execution_time: float
    error_details: Optional[str] = None


class JarvisQualityMonitor:
    """
    Comprehensive monitoring and diagnostics system for JARVIS quality.
    
    Features:
    - Real-time response quality monitoring
    - Conversation flow logging and analysis
    - Model performance tracking with health monitoring
    - Memory system health monitoring
    - Task execution success rate tracking
    - Automated alerting for quality degradation
    - Performance trend analysis
    """
    
    def __init__(self, log_dir: str = "jarvis_monitoring", alert_thresholds: Dict[str, float] = None):
        """
        Initialize the quality monitor.
        
        Args:
            log_dir: Directory for storing monitoring logs and data
            alert_thresholds: Thresholds for triggering alerts
        """
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(exist_ok=True)
        
        # Alert thresholds
        self.alert_thresholds = alert_thresholds or {
            'min_quality_score': 0.7,
            'max_response_time': 10.0,
            'min_success_rate': 0.8,
            'max_error_rate': 0.2,
            'min_model_health': 0.6
        }
        
        # Monitoring data storage
        self.conversation_flows: deque = deque(maxlen=1000)
        self.model_performance: Dict[str, deque] = defaultdict(lambda: deque(maxlen=100))
        self.memory_health: deque = deque(maxlen=100)
        self.task_executions: deque = deque(maxlen=500)
        
        # Real-time metrics
        self.current_metrics = {
            'active_conversations': 0,
            'total_conversations': 0,
            'average_quality_score': 0.0,
            'average_response_time': 0.0,
            'success_rate': 1.0,
            'error_rate': 0.0,
            'alerts_triggered': 0
        }
        
        # Monitoring state
        self.monitoring_active = False
        self.monitoring_thread = None
        self.last_health_check = datetime.now()
        self.health_check_interval = timedelta(minutes=5)
        
        # Alert history
        self.alert_history: List[Dict[str, Any]] = []
        
        logger.info(f"JarvisQualityMonitor initialized with log directory: {self.log_dir}")
    
    def start_monitoring(self):
        """Start the monitoring system"""
        if self.monitoring_active:
            logger.warning("Monitoring already active")
            return
        
        self.monitoring_active = True
        self.monitoring_thread = threading.Thread(target=self._monitoring_loop, daemon=True)
        self.monitoring_thread.start()
        
        logger.info("JARVIS quality monitoring started")
    
    def stop_monitoring(self):
        """Stop the monitoring system"""
        self.monitoring_active = False
        if self.monitoring_thread:
            self.monitoring_thread.join(timeout=5)
        
        logger.info("JARVIS quality monitoring stopped")
    
    def _monitoring_loop(self):
        """Main monitoring loop"""
        while self.monitoring_active:
            try:
                # Perform periodic health checks
                if datetime.now() - self.last_health_check > self.health_check_interval:
                    self._perform_health_check()
                    self.last_health_check = datetime.now()
                
                # Update real-time metrics
                self._update_real_time_metrics()
                
                # Check for alerts
                self._check_alerts()
                
                # Save monitoring data periodically
                self._save_monitoring_data()
                
                time.sleep(30)  # Check every 30 seconds
                
            except Exception as e:
                logger.error(f"Error in monitoring loop: {e}")
                time.sleep(60)  # Wait longer on error
    
    def log_conversation_flow(
        self,
        conversation_id: str,
        user_input: str,
        response_type: str,
        model_used: Optional[str],
        processing_time: float,
        quality_score: float,
        success: bool,
        error_details: Optional[str] = None
    ):
        """
        Log conversation flow metrics.
        
        Args:
            conversation_id: Unique identifier for the conversation
            user_input: User's input text
            response_type: Type of response (simple, complex, delegated, etc.)
            model_used: Name of the model used
            processing_time: Time taken to process the request
            quality_score: Quality score of the response
            success: Whether the conversation was successful
            error_details: Error details if unsuccessful
        """
        metrics = ConversationFlowMetrics(
            conversation_id=conversation_id,
            start_time=datetime.now(),
            end_time=datetime.now(),
            user_input=user_input[:100],  # Truncate for privacy
            response_type=response_type,
            model_used=model_used,
            processing_time=processing_time,
            quality_score=quality_score,
            success=success,
            error_details=error_details
        )
        
        self.conversation_flows.append(metrics)
        self.current_metrics['total_conversations'] += 1
        
        logger.info(f"Logged conversation flow: {conversation_id}, "
                   f"quality={quality_score:.3f}, time={processing_time:.3f}s")
    
    def log_model_performance(
        self,
        model_name: str,
        health_score: float,
        response_time: float,
        success_rate: float,
        memory_usage_mb: float = 0.0,
        cpu_usage_percent: float = 0.0,
        active_requests: int = 0
    ):
        """
        Log model performance metrics.
        
        Args:
            model_name: Name of the model
            health_score: Current health score (0.0 to 1.0)
            response_time: Average response time
            success_rate: Success rate (0.0 to 1.0)
            memory_usage_mb: Memory usage in MB
            cpu_usage_percent: CPU usage percentage
            active_requests: Number of active requests
        """
        snapshot = ModelPerformanceSnapshot(
            timestamp=datetime.now(),
            model_name=model_name,
            health_score=health_score,
            response_time=response_time,
            success_rate=success_rate,
            memory_usage_mb=memory_usage_mb,
            cpu_usage_percent=cpu_usage_percent,
            active_requests=active_requests
        )
        
        self.model_performance[model_name].append(snapshot)
        
        logger.debug(f"Logged model performance: {model_name}, "
                    f"health={health_score:.3f}, time={response_time:.3f}s")
    
    def log_memory_system_health(
        self,
        total_memories: int,
        recent_operations: int,
        operation_success_rate: float,
        average_retrieval_time: float,
        storage_size_mb: float,
        error_count: int,
        last_error: Optional[str] = None
    ):
        """
        Log memory system health metrics.
        
        Args:
            total_memories: Total number of stored memories
            recent_operations: Number of recent operations
            operation_success_rate: Success rate of operations
            average_retrieval_time: Average time to retrieve memories
            storage_size_mb: Storage size in MB
            error_count: Number of errors
            last_error: Last error message
        """
        health = MemorySystemHealth(
            timestamp=datetime.now(),
            total_memories=total_memories,
            recent_operations=recent_operations,
            operation_success_rate=operation_success_rate,
            average_retrieval_time=average_retrieval_time,
            storage_size_mb=storage_size_mb,
            error_count=error_count,
            last_error=last_error
        )
        
        self.memory_health.append(health)
        
        logger.debug(f"Logged memory system health: {total_memories} memories, "
                    f"success_rate={operation_success_rate:.3f}")
    
    def log_task_execution(
        self,
        task_type: str,
        execution_method: str,
        success: bool,
        validation_score: float,
        execution_time: float,
        error_details: Optional[str] = None
    ):
        """
        Log task execution metrics.
        
        Args:
            task_type: Type of task executed
            execution_method: Method used for execution
            success: Whether execution was successful
            validation_score: Validation score (0.0 to 1.0)
            execution_time: Time taken for execution
            error_details: Error details if unsuccessful
        """
        metrics = TaskExecutionMetrics(
            timestamp=datetime.now(),
            task_type=task_type,
            execution_method=execution_method,
            success=success,
            validation_score=validation_score,
            execution_time=execution_time,
            error_details=error_details
        )
        
        self.task_executions.append(metrics)
        
        logger.debug(f"Logged task execution: {task_type}, "
                    f"success={success}, validation={validation_score:.3f}")
    
    def _perform_health_check(self):
        """Perform comprehensive health check"""
        try:
            # Check system resources
            cpu_percent = psutil.cpu_percent(interval=1)
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage('/')
            
            # Log system health
            logger.info(f"System health check: CPU={cpu_percent}%, "
                       f"Memory={memory.percent}%, Disk={disk.percent}%")
            
            # Check for resource alerts
            if cpu_percent > 90:
                self._trigger_alert("high_cpu_usage", f"CPU usage at {cpu_percent}%")
            
            if memory.percent > 90:
                self._trigger_alert("high_memory_usage", f"Memory usage at {memory.percent}%")
            
            if disk.percent > 90:
                self._trigger_alert("high_disk_usage", f"Disk usage at {disk.percent}%")
            
        except Exception as e:
            logger.error(f"Health check failed: {e}")
    
    def _update_real_time_metrics(self):
        """Update real-time metrics"""
        try:
            # Update conversation metrics
            if self.conversation_flows:
                recent_flows = [f for f in self.conversation_flows 
                              if datetime.now() - f.start_time < timedelta(hours=1)]
                
                if recent_flows:
                    self.current_metrics['average_quality_score'] = sum(
                        f.quality_score for f in recent_flows
                    ) / len(recent_flows)
                    
                    self.current_metrics['average_response_time'] = sum(
                        f.processing_time for f in recent_flows
                    ) / len(recent_flows)
                    
                    self.current_metrics['success_rate'] = sum(
                        1 for f in recent_flows if f.success
                    ) / len(recent_flows)
                    
                    self.current_metrics['error_rate'] = 1 - self.current_metrics['success_rate']
            
            # Update active conversations (simplified)
            self.current_metrics['active_conversations'] = 0  # Would need actual tracking
            
        except Exception as e:
            logger.error(f"Error updating real-time metrics: {e}")
    
    def _check_alerts(self):
        """Check for alert conditions"""
        try:
            # Check quality score alert
            if (self.current_metrics['average_quality_score'] < 
                self.alert_thresholds['min_quality_score']):
                self._trigger_alert(
                    "low_quality_score",
                    f"Average quality score {self.current_metrics['average_quality_score']:.3f} "
                    f"below threshold {self.alert_thresholds['min_quality_score']}"
                )
            
            # Check response time alert
            if (self.current_metrics['average_response_time'] > 
                self.alert_thresholds['max_response_time']):
                self._trigger_alert(
                    "high_response_time",
                    f"Average response time {self.current_metrics['average_response_time']:.3f}s "
                    f"above threshold {self.alert_thresholds['max_response_time']}s"
                )
            
            # Check success rate alert
            if (self.current_metrics['success_rate'] < 
                self.alert_thresholds['min_success_rate']):
                self._trigger_alert(
                    "low_success_rate",
                    f"Success rate {self.current_metrics['success_rate']:.3f} "
                    f"below threshold {self.alert_thresholds['min_success_rate']}"
                )
            
            # Check model health alerts
            for model_name, snapshots in self.model_performance.items():
                if snapshots:
                    latest = snapshots[-1]
                    if latest.health_score < self.alert_thresholds['min_model_health']:
                        self._trigger_alert(
                            "low_model_health",
                            f"Model {model_name} health score {latest.health_score:.3f} "
                            f"below threshold {self.alert_thresholds['min_model_health']}"
                        )
            
        except Exception as e:
            logger.error(f"Error checking alerts: {e}")
    
    def _trigger_alert(self, alert_type: str, message: str):
        """Trigger an alert"""
        alert = {
            'timestamp': datetime.now().isoformat(),
            'type': alert_type,
            'message': message,
            'severity': self._get_alert_severity(alert_type)
        }
        
        self.alert_history.append(alert)
        self.current_metrics['alerts_triggered'] += 1
        
        logger.warning(f"ALERT [{alert_type}]: {message}")
        
        # Save alert to file
        alert_file = self.log_dir / "alerts.json"
        try:
            alerts = []
            if alert_file.exists():
                with open(alert_file, 'r') as f:
                    alerts = json.load(f)
            
            alerts.append(alert)
            
            # Keep only last 100 alerts
            alerts = alerts[-100:]
            
            with open(alert_file, 'w') as f:
                json.dump(alerts, f, indent=2)
                
        except Exception as e:
            logger.error(f"Failed to save alert: {e}")
    
    def _get_alert_severity(self, alert_type: str) -> str:
        """Get alert severity level"""
        severity_map = {
            'low_quality_score': 'high',
            'high_response_time': 'medium',
            'low_success_rate': 'high',
            'low_model_health': 'high',
            'high_cpu_usage': 'medium',
            'high_memory_usage': 'high',
            'high_disk_usage': 'medium'
        }
        return severity_map.get(alert_type, 'low')
    
    def _save_monitoring_data(self):
        """Save monitoring data to files"""
        try:
            # Save conversation flows
            if self.conversation_flows:
                flows_file = self.log_dir / f"conversation_flows_{datetime.now().strftime('%Y%m%d')}.json"
                flows_data = [asdict(flow) for flow in list(self.conversation_flows)[-100:]]
                
                # Convert datetime objects to strings
                for flow in flows_data:
                    flow['start_time'] = flow['start_time'].isoformat() if flow['start_time'] else None
                    flow['end_time'] = flow['end_time'].isoformat() if flow['end_time'] else None
                
                with open(flows_file, 'w') as f:
                    json.dump(flows_data, f, indent=2)
            
            # Save model performance
            for model_name, snapshots in self.model_performance.items():
                if snapshots:
                    perf_file = self.log_dir / f"model_performance_{model_name}_{datetime.now().strftime('%Y%m%d')}.json"
                    perf_data = [asdict(snapshot) for snapshot in list(snapshots)[-50:]]
                    
                    # Convert datetime objects to strings
                    for snapshot in perf_data:
                        snapshot['timestamp'] = snapshot['timestamp'].isoformat()
                    
                    with open(perf_file, 'w') as f:
                        json.dump(perf_data, f, indent=2)
            
            # Save current metrics
            metrics_file = self.log_dir / "current_metrics.json"
            with open(metrics_file, 'w') as f:
                json.dump(self.current_metrics, f, indent=2)
                
        except Exception as e:
            logger.error(f"Failed to save monitoring data: {e}")
    
    def get_quality_dashboard_data(self) -> Dict[str, Any]:
        """
        Get comprehensive data for quality monitoring dashboard.
        
        Returns:
            Dictionary with dashboard data
        """
        # Recent conversation flows (last 24 hours)
        recent_flows = [
            f for f in self.conversation_flows 
            if datetime.now() - f.start_time < timedelta(hours=24)
        ]
        
        # Model performance summary
        model_summary = {}
        for model_name, snapshots in self.model_performance.items():
            if snapshots:
                latest = snapshots[-1]
                model_summary[model_name] = {
                    'health_score': latest.health_score,
                    'response_time': latest.response_time,
                    'success_rate': latest.success_rate,
                    'memory_usage_mb': latest.memory_usage_mb,
                    'last_update': latest.timestamp.isoformat()
                }
        
        # Memory system status
        memory_status = None
        if self.memory_health:
            latest_memory = self.memory_health[-1]
            memory_status = {
                'total_memories': latest_memory.total_memories,
                'operation_success_rate': latest_memory.operation_success_rate,
                'average_retrieval_time': latest_memory.average_retrieval_time,
                'storage_size_mb': latest_memory.storage_size_mb,
                'error_count': latest_memory.error_count,
                'last_update': latest_memory.timestamp.isoformat()
            }
        
        # Task execution summary
        recent_tasks = [
            t for t in self.task_executions 
            if datetime.now() - t.timestamp < timedelta(hours=24)
        ]
        
        task_summary = {
            'total_tasks': len(recent_tasks),
            'success_rate': sum(1 for t in recent_tasks if t.success) / len(recent_tasks) if recent_tasks else 0,
            'average_validation_score': sum(t.validation_score for t in recent_tasks) / len(recent_tasks) if recent_tasks else 0,
            'average_execution_time': sum(t.execution_time for t in recent_tasks) / len(recent_tasks) if recent_tasks else 0
        }
        
        # Recent alerts
        recent_alerts = [
            alert for alert in self.alert_history[-10:]  # Last 10 alerts
        ]
        
        return {
            'timestamp': datetime.now().isoformat(),
            'current_metrics': self.current_metrics,
            'conversation_summary': {
                'total_conversations_24h': len(recent_flows),
                'average_quality_score': sum(f.quality_score for f in recent_flows) / len(recent_flows) if recent_flows else 0,
                'average_processing_time': sum(f.processing_time for f in recent_flows) / len(recent_flows) if recent_flows else 0,
                'success_rate': sum(1 for f in recent_flows if f.success) / len(recent_flows) if recent_flows else 0
            },
            'model_performance': model_summary,
            'memory_system': memory_status,
            'task_execution': task_summary,
            'recent_alerts': recent_alerts,
            'system_health': {
                'monitoring_active': self.monitoring_active,
                'last_health_check': self.last_health_check.isoformat(),
                'total_alerts': len(self.alert_history)
            }
        }
    
    def generate_quality_report(self, hours: int = 24) -> str:
        """
        Generate a comprehensive quality report.
        
        Args:
            hours: Number of hours to include in the report
            
        Returns:
            Formatted quality report string
        """
        cutoff_time = datetime.now() - timedelta(hours=hours)
        
        # Filter data by time range
        recent_flows = [f for f in self.conversation_flows if f.start_time > cutoff_time]
        recent_tasks = [t for t in self.task_executions if t.timestamp > cutoff_time]
        recent_alerts = [a for a in self.alert_history if datetime.fromisoformat(a['timestamp']) > cutoff_time]
        
        report = f"""
JARVIS Quality Monitoring Report
===============================
Report Period: Last {hours} hours
Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

CONVERSATION QUALITY
-------------------
Total Conversations: {len(recent_flows)}
Average Quality Score: {sum(f.quality_score for f in recent_flows) / len(recent_flows) if recent_flows else 0:.3f}
Average Response Time: {sum(f.processing_time for f in recent_flows) / len(recent_flows) if recent_flows else 0:.3f}s
Success Rate: {sum(1 for f in recent_flows if f.success) / len(recent_flows) * 100 if recent_flows else 0:.1f}%

MODEL PERFORMANCE
----------------
"""
        
        for model_name, snapshots in self.model_performance.items():
            if snapshots:
                latest = snapshots[-1]
                report += f"{model_name}: Health={latest.health_score:.3f}, Response Time={latest.response_time:.3f}s\n"
        
        report += f"""
TASK EXECUTION
-------------
Total Tasks: {len(recent_tasks)}
Success Rate: {sum(1 for t in recent_tasks if t.success) / len(recent_tasks) * 100 if recent_tasks else 0:.1f}%
Average Validation Score: {sum(t.validation_score for t in recent_tasks) / len(recent_tasks) if recent_tasks else 0:.3f}
Average Execution Time: {sum(t.execution_time for t in recent_tasks) / len(recent_tasks) if recent_tasks else 0:.3f}s

ALERTS
------
Total Alerts: {len(recent_alerts)}
"""
        
        if recent_alerts:
            report += "Recent Alerts:\n"
            for alert in recent_alerts[-5:]:  # Last 5 alerts
                report += f"- [{alert['severity'].upper()}] {alert['type']}: {alert['message']}\n"
        else:
            report += "No alerts in the reporting period.\n"
        
        report += f"""
SYSTEM STATUS
------------
Monitoring Active: {self.monitoring_active}
Last Health Check: {self.last_health_check.strftime('%Y-%m-%d %H:%M:%S')}
Current Metrics: {self.current_metrics}
"""
        
        return report


# Global monitor instance
_global_monitor: Optional[JarvisQualityMonitor] = None


def get_quality_monitor() -> JarvisQualityMonitor:
    """Get the global quality monitor instance"""
    global _global_monitor
    if _global_monitor is None:
        _global_monitor = JarvisQualityMonitor()
    return _global_monitor


def start_quality_monitoring():
    """Start quality monitoring"""
    monitor = get_quality_monitor()
    monitor.start_monitoring()


def stop_quality_monitoring():
    """Stop quality monitoring"""
    monitor = get_quality_monitor()
    monitor.stop_monitoring()


if __name__ == "__main__":
    # Demo usage
    monitor = JarvisQualityMonitor()
    monitor.start_monitoring()
    
    # Simulate some monitoring data
    import time
    import random
    
    for i in range(10):
        monitor.log_conversation_flow(
            conversation_id=f"conv_{i}",
            user_input=f"Test conversation {i}",
            response_type="simple",
            model_used="friend",
            processing_time=random.uniform(0.5, 3.0),
            quality_score=random.uniform(0.7, 1.0),
            success=random.choice([True, True, True, False])  # 75% success rate
        )
        
        monitor.log_model_performance(
            model_name="friend",
            health_score=random.uniform(0.8, 1.0),
            response_time=random.uniform(0.5, 2.0),
            success_rate=random.uniform(0.8, 1.0),
            memory_usage_mb=random.uniform(1000, 1500),
            cpu_usage_percent=random.uniform(10, 50)
        )
        
        time.sleep(1)
    
    # Generate report
    print(monitor.generate_quality_report())
    
    monitor.stop_monitoring()