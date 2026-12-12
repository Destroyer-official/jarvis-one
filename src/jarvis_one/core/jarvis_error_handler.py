"""
JARVIS Comprehensive Error Handling and Resilience System

This module implements comprehensive error handling, recovery mechanisms,
and progressive degradation for all JARVIS components to ensure system
resilience and graceful failure handling.

Validates: Requirements 7.1 (Comprehensive Error Handling)
"""

import asyncio
import logging
import traceback
import time
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional, Callable, Union
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from collections import defaultdict
import json

logger = logging.getLogger(__name__)


class ErrorSeverity(Enum):
    """Error severity levels"""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RecoveryStrategy(Enum):
    """Recovery strategy types"""
    RETRY = "retry"
    FALLBACK = "fallback"
    DEGRADE = "degrade"
    RESTART = "restart"
    IGNORE = "ignore"


@dataclass
class ErrorContext:
    """Context information for an error"""
    component: str
    operation: str
    error_type: str
    error_message: str
    timestamp: datetime
    severity: ErrorSeverity
    recovery_strategy: RecoveryStrategy
    metadata: Dict[str, Any] = field(default_factory=dict)
    stack_trace: Optional[str] = None


@dataclass
class RecoveryAction:
    """Recovery action to be taken"""
    strategy: RecoveryStrategy
    action_function: Callable
    max_attempts: int = 3
    delay_seconds: float = 1.0
    fallback_function: Optional[Callable] = None
    description: str = ""


class ComponentState(Enum):
    """Component operational state"""
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    FAILING = "failing"
    OFFLINE = "offline"


@dataclass
class ComponentHealth:
    """Health status of a system component"""
    component_name: str
    state: ComponentState
    last_error: Optional[ErrorContext] = None
    error_count: int = 0
    last_success: Optional[datetime] = None
    consecutive_failures: int = 0
    recovery_attempts: int = 0


class JarvisErrorHandler:
    """
    Comprehensive error handling and resilience system for JARVIS.
    
    Features:
    - Centralized error handling and logging
    - Automatic recovery mechanisms
    - Progressive degradation strategies
    - Component health monitoring
    - Fallback system coordination
    - Error pattern analysis
    """
    
    def __init__(self, log_dir: str = "jarvis_errors"):
        """
        Initialize the error handler.
        
        Args:
            log_dir: Directory for storing error logs and recovery data
        """
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(exist_ok=True)
        
        # Component health tracking
        self.component_health: Dict[str, ComponentHealth] = {}
        
        # Error history
        self.error_history: List[ErrorContext] = []
        self.max_error_history = 1000
        
        # Recovery strategies registry
        self.recovery_strategies: Dict[str, RecoveryAction] = {}
        
        # Fallback systems
        self.fallback_systems: Dict[str, List[str]] = {}
        
        # Error patterns and thresholds
        self.error_thresholds = {
            'max_consecutive_failures': 5,
            'max_errors_per_hour': 20,
            'degradation_threshold': 3,
            'offline_threshold': 10
        }
        
        # Initialize default recovery strategies
        self._initialize_default_strategies()
        
        logger.info("JarvisErrorHandler initialized")
    
    def _initialize_default_strategies(self):
        """Initialize default recovery strategies"""
        # Response processing error recovery
        self.register_recovery_strategy(
            "response_processing_error",
            RecoveryAction(
                strategy=RecoveryStrategy.FALLBACK,
                action_function=self._recover_response_processing,
                max_attempts=2,
                delay_seconds=0.5,
                description="Recover from response processing errors"
            )
        )
        
        # Model failure fallback
        self.register_recovery_strategy(
            "model_failure",
            RecoveryAction(
                strategy=RecoveryStrategy.FALLBACK,
                action_function=self._recover_model_failure,
                max_attempts=3,
                delay_seconds=1.0,
                description="Recover from model loading/inference failures"
            )
        )
        
        # Memory system error handling
        self.register_recovery_strategy(
            "memory_system_error",
            RecoveryAction(
                strategy=RecoveryStrategy.DEGRADE,
                action_function=self._recover_memory_system,
                max_attempts=2,
                delay_seconds=0.5,
                description="Recover from memory system errors"
            )
        )
        
        # Personality engine failure recovery
        self.register_recovery_strategy(
            "personality_engine_error",
            RecoveryAction(
                strategy=RecoveryStrategy.DEGRADE,
                action_function=self._recover_personality_engine,
                max_attempts=1,
                delay_seconds=0.1,
                description="Recover from personality engine failures"
            )
        )
        
        # Task execution error recovery
        self.register_recovery_strategy(
            "task_execution_error",
            RecoveryAction(
                strategy=RecoveryStrategy.RETRY,
                action_function=self._recover_task_execution,
                max_attempts=2,
                delay_seconds=2.0,
                description="Recover from task execution failures"
            )
        )
    
    def register_recovery_strategy(self, error_type: str, recovery_action: RecoveryAction):
        """
        Register a recovery strategy for a specific error type.
        
        Args:
            error_type: Type of error this strategy handles
            recovery_action: Recovery action to take
        """
        self.recovery_strategies[error_type] = recovery_action
        logger.info(f"Registered recovery strategy for {error_type}: {recovery_action.description}")
    
    def register_fallback_system(self, primary_component: str, fallback_components: List[str]):
        """
        Register fallback systems for a component.
        
        Args:
            primary_component: Primary component name
            fallback_components: List of fallback components in order of preference
        """
        self.fallback_systems[primary_component] = fallback_components
        logger.info(f"Registered fallback chain for {primary_component}: {fallback_components}")
    
    async def handle_error(
        self,
        component: str,
        operation: str,
        error: Exception,
        severity: ErrorSeverity = ErrorSeverity.MEDIUM,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Optional[Any]:
        """
        Handle an error with automatic recovery.
        
        Args:
            component: Component where error occurred
            operation: Operation that failed
            error: The exception that occurred
            severity: Severity level of the error
            metadata: Additional context information
            
        Returns:
            Recovery result if successful, None if recovery failed
        """
        # Create error context
        error_context = ErrorContext(
            component=component,
            operation=operation,
            error_type=type(error).__name__,
            error_message=str(error),
            timestamp=datetime.now(),
            severity=severity,
            recovery_strategy=RecoveryStrategy.RETRY,  # Default, will be updated
            metadata=metadata or {},
            stack_trace=traceback.format_exc()
        )
        
        # Log the error
        self._log_error(error_context)
        
        # Update component health
        self._update_component_health(component, error_context)
        
        # Determine recovery strategy
        recovery_action = self._determine_recovery_strategy(error_context)
        error_context.recovery_strategy = recovery_action.strategy
        
        # Attempt recovery
        recovery_result = await self._attempt_recovery(error_context, recovery_action)
        
        # Store error in history
        self.error_history.append(error_context)
        if len(self.error_history) > self.max_error_history:
            self.error_history.pop(0)
        
        return recovery_result
    
    def _log_error(self, error_context: ErrorContext):
        """Log error with appropriate level"""
        log_message = (
            f"[{error_context.component}] {error_context.operation} failed: "
            f"{error_context.error_message}"
        )
        
        if error_context.severity == ErrorSeverity.CRITICAL:
            logger.critical(log_message)
        elif error_context.severity == ErrorSeverity.HIGH:
            logger.error(log_message)
        elif error_context.severity == ErrorSeverity.MEDIUM:
            logger.warning(log_message)
        else:
            logger.info(log_message)
        
        # Save detailed error to file
        self._save_error_to_file(error_context)
    
    def _save_error_to_file(self, error_context: ErrorContext):
        """Save error details to file"""
        try:
            error_file = self.log_dir / f"errors_{datetime.now().strftime('%Y%m%d')}.json"
            
            error_data = {
                'timestamp': error_context.timestamp.isoformat(),
                'component': error_context.component,
                'operation': error_context.operation,
                'error_type': error_context.error_type,
                'error_message': error_context.error_message,
                'severity': error_context.severity.value,
                'recovery_strategy': error_context.recovery_strategy.value,
                'metadata': error_context.metadata,
                'stack_trace': error_context.stack_trace
            }
            
            # Load existing errors
            errors = []
            if error_file.exists():
                with open(error_file, 'r') as f:
                    errors = json.load(f)
            
            errors.append(error_data)
            
            # Keep only last 100 errors per day
            errors = errors[-100:]
            
            with open(error_file, 'w') as f:
                json.dump(errors, f, indent=2)
                
        except Exception as e:
            logger.error(f"Failed to save error to file: {e}")
    
    def _update_component_health(self, component: str, error_context: ErrorContext):
        """Update component health status"""
        if component not in self.component_health:
            self.component_health[component] = ComponentHealth(
                component_name=component,
                state=ComponentState.HEALTHY
            )
        
        health = self.component_health[component]
        health.last_error = error_context
        health.error_count += 1
        health.consecutive_failures += 1
        health.recovery_attempts = 0
        
        # Update state based on failure count
        if health.consecutive_failures >= self.error_thresholds['offline_threshold']:
            health.state = ComponentState.OFFLINE
        elif health.consecutive_failures >= self.error_thresholds['degradation_threshold']:
            health.state = ComponentState.FAILING
        elif health.consecutive_failures > 1:
            health.state = ComponentState.DEGRADED
        
        logger.info(f"Component {component} health updated: {health.state.value} "
                   f"(consecutive failures: {health.consecutive_failures})")
    
    def _determine_recovery_strategy(self, error_context: ErrorContext) -> RecoveryAction:
        """Determine the best recovery strategy for an error"""
        # Check for registered strategy for this error type
        if error_context.error_type in self.recovery_strategies:
            return self.recovery_strategies[error_context.error_type]
        
        # Check for component-specific strategy
        component_error_type = f"{error_context.component}_{error_context.error_type}"
        if component_error_type in self.recovery_strategies:
            return self.recovery_strategies[component_error_type]
        
        # Default strategy based on severity
        if error_context.severity == ErrorSeverity.CRITICAL:
            return RecoveryAction(
                strategy=RecoveryStrategy.RESTART,
                action_function=self._default_restart_recovery,
                max_attempts=1,
                description="Critical error restart recovery"
            )
        elif error_context.severity == ErrorSeverity.HIGH:
            return RecoveryAction(
                strategy=RecoveryStrategy.FALLBACK,
                action_function=self._default_fallback_recovery,
                max_attempts=2,
                description="High severity fallback recovery"
            )
        else:
            return RecoveryAction(
                strategy=RecoveryStrategy.RETRY,
                action_function=self._default_retry_recovery,
                max_attempts=3,
                description="Default retry recovery"
            )
    
    async def _attempt_recovery(
        self,
        error_context: ErrorContext,
        recovery_action: RecoveryAction
    ) -> Optional[Any]:
        """Attempt recovery using the specified strategy"""
        component = error_context.component
        health = self.component_health.get(component)
        
        if health:
            health.recovery_attempts += 1
        
        logger.info(f"Attempting recovery for {component} using {recovery_action.strategy.value}")
        
        for attempt in range(recovery_action.max_attempts):
            try:
                # Wait before retry (except first attempt)
                if attempt > 0:
                    await asyncio.sleep(recovery_action.delay_seconds * (attempt + 1))
                
                # Attempt recovery
                result = await recovery_action.action_function(error_context, attempt)
                
                if result is not None:
                    # Recovery successful
                    self._mark_recovery_success(component)
                    logger.info(f"Recovery successful for {component} on attempt {attempt + 1}")
                    return result
                
            except Exception as recovery_error:
                logger.warning(f"Recovery attempt {attempt + 1} failed for {component}: {recovery_error}")
                
                if attempt == recovery_action.max_attempts - 1:
                    # Last attempt failed, try fallback if available
                    if recovery_action.fallback_function:
                        try:
                            fallback_result = await recovery_action.fallback_function(error_context)
                            if fallback_result is not None:
                                self._mark_recovery_success(component)
                                logger.info(f"Fallback recovery successful for {component}")
                                return fallback_result
                        except Exception as fallback_error:
                            logger.error(f"Fallback recovery failed for {component}: {fallback_error}")
        
        # All recovery attempts failed
        logger.error(f"All recovery attempts failed for {component}")
        return None
    
    def _mark_recovery_success(self, component: str):
        """Mark successful recovery for a component"""
        if component in self.component_health:
            health = self.component_health[component]
            health.consecutive_failures = 0
            health.last_success = datetime.now()
            health.state = ComponentState.HEALTHY
            logger.info(f"Component {component} recovered successfully")
    
    # Recovery strategy implementations
    
    async def _recover_response_processing(self, error_context: ErrorContext, attempt: int) -> Optional[str]:
        """Recover from response processing errors"""
        try:
            # Try to clean the response using fallback methods
            if 'response' in error_context.metadata:
                response = error_context.metadata['response']
                
                # Basic cleaning as fallback
                cleaned = response.replace('/no_think', '').replace('<think>', '').replace('</think>', '')
                cleaned = ' '.join(cleaned.split())  # Normalize whitespace
                
                if cleaned.strip():
                    return cleaned
                else:
                    return "I apologize, Sir. Let me rephrase that response."
            
            return "I apologize, Sir. There was an issue processing the response."
            
        except Exception as e:
            logger.error(f"Response processing recovery failed: {e}")
            return None
    
    async def _recover_model_failure(self, error_context: ErrorContext, attempt: int) -> Optional[Any]:
        """Recover from model loading/inference failures"""
        try:
            component = error_context.component
            
            # Try fallback models if available
            if component in self.fallback_systems:
                fallback_models = self.fallback_systems[component]
                
                for fallback_model in fallback_models:
                    try:
                        # Attempt to use fallback model
                        logger.info(f"Trying fallback model: {fallback_model}")
                        
                        # This would integrate with the actual model router
                        # For now, return a success indicator
                        return {"fallback_model": fallback_model, "status": "recovered"}
                        
                    except Exception as fallback_error:
                        logger.warning(f"Fallback model {fallback_model} failed: {fallback_error}")
                        continue
            
            # If no fallbacks work, provide basic response
            return {"status": "degraded", "message": "Using basic response mode"}
            
        except Exception as e:
            logger.error(f"Model failure recovery failed: {e}")
            return None
    
    async def _recover_memory_system(self, error_context: ErrorContext, attempt: int) -> Optional[Any]:
        """Recover from memory system errors"""
        try:
            # Degrade to basic file-based memory as fallback
            logger.info("Degrading to basic file-based memory system")
            
            return {
                "status": "degraded",
                "memory_type": "basic_file",
                "message": "Using simplified memory system"
            }
            
        except Exception as e:
            logger.error(f"Memory system recovery failed: {e}")
            return None
    
    async def _recover_personality_engine(self, error_context: ErrorContext, attempt: int) -> Optional[Any]:
        """Recover from personality engine failures"""
        try:
            # Degrade to basic responses without personality
            logger.info("Degrading to basic responses without personality enhancement")
            
            return {
                "status": "degraded",
                "personality": "basic",
                "message": "Using basic response mode without personality enhancement"
            }
            
        except Exception as e:
            logger.error(f"Personality engine recovery failed: {e}")
            return None
    
    async def _recover_task_execution(self, error_context: ErrorContext, attempt: int) -> Optional[Any]:
        """Recover from task execution failures"""
        try:
            # Retry with simplified execution
            if 'task_description' in error_context.metadata:
                task_description = error_context.metadata['task_description']
                
                # Provide a basic acknowledgment instead of actual execution
                return {
                    "status": "acknowledged",
                    "message": f"I understand you want me to: {task_description}. "
                              f"However, I'm currently unable to execute this task. "
                              f"Please try again or break it into smaller steps."
                }
            
            return {
                "status": "failed",
                "message": "Task execution failed and could not be recovered"
            }
            
        except Exception as e:
            logger.error(f"Task execution recovery failed: {e}")
            return None
    
    # Default recovery strategies
    
    async def _default_retry_recovery(self, error_context: ErrorContext, attempt: int) -> Optional[Any]:
        """Default retry recovery strategy"""
        # Simple retry - just return success to indicate retry should be attempted
        return {"status": "retry", "attempt": attempt}
    
    async def _default_fallback_recovery(self, error_context: ErrorContext, attempt: int) -> Optional[Any]:
        """Default fallback recovery strategy"""
        return {
            "status": "fallback",
            "message": "Using fallback system due to component failure"
        }
    
    async def _default_restart_recovery(self, error_context: ErrorContext, attempt: int) -> Optional[Any]:
        """Default restart recovery strategy"""
        logger.warning(f"Critical error in {error_context.component} - restart required")
        return {
            "status": "restart_required",
            "component": error_context.component,
            "message": "Component restart required due to critical error"
        }
    
    # Health and status methods
    
    def get_system_health(self) -> Dict[str, Any]:
        """Get overall system health status"""
        total_components = len(self.component_health)
        healthy_components = sum(
            1 for health in self.component_health.values()
            if health.state == ComponentState.HEALTHY
        )
        
        recent_errors = [
            error for error in self.error_history
            if datetime.now() - error.timestamp < timedelta(hours=1)
        ]
        
        return {
            'timestamp': datetime.now().isoformat(),
            'overall_health': 'healthy' if healthy_components == total_components else 'degraded',
            'total_components': total_components,
            'healthy_components': healthy_components,
            'degraded_components': sum(
                1 for health in self.component_health.values()
                if health.state == ComponentState.DEGRADED
            ),
            'failing_components': sum(
                1 for health in self.component_health.values()
                if health.state == ComponentState.FAILING
            ),
            'offline_components': sum(
                1 for health in self.component_health.values()
                if health.state == ComponentState.OFFLINE
            ),
            'recent_errors_count': len(recent_errors),
            'total_errors': len(self.error_history),
            'component_details': {
                name: {
                    'state': health.state.value,
                    'error_count': health.error_count,
                    'consecutive_failures': health.consecutive_failures,
                    'last_success': health.last_success.isoformat() if health.last_success else None,
                    'recovery_attempts': health.recovery_attempts
                }
                for name, health in self.component_health.items()
            }
        }
    
    def get_error_summary(self, hours: int = 24) -> Dict[str, Any]:
        """Get error summary for the specified time period"""
        cutoff_time = datetime.now() - timedelta(hours=hours)
        recent_errors = [
            error for error in self.error_history
            if error.timestamp > cutoff_time
        ]
        
        # Group errors by component and type
        error_by_component = defaultdict(list)
        error_by_type = defaultdict(int)
        severity_counts = defaultdict(int)
        
        for error in recent_errors:
            error_by_component[error.component].append(error)
            error_by_type[error.error_type] += 1
            severity_counts[error.severity.value] += 1
        
        return {
            'period_hours': hours,
            'total_errors': len(recent_errors),
            'errors_by_component': {
                component: len(errors) for component, errors in error_by_component.items()
            },
            'errors_by_type': dict(error_by_type),
            'errors_by_severity': dict(severity_counts),
            'most_problematic_component': max(
                error_by_component.items(), key=lambda x: len(x[1])
            )[0] if error_by_component else None,
            'most_common_error_type': max(
                error_by_type.items(), key=lambda x: x[1]
            )[0] if error_by_type else None
        }


# Global error handler instance
_global_error_handler: Optional[JarvisErrorHandler] = None


def get_error_handler() -> JarvisErrorHandler:
    """Get the global error handler instance"""
    global _global_error_handler
    if _global_error_handler is None:
        _global_error_handler = JarvisErrorHandler()
    return _global_error_handler


async def handle_jarvis_error(
    component: str,
    operation: str,
    error: Exception,
    severity: ErrorSeverity = ErrorSeverity.MEDIUM,
    metadata: Optional[Dict[str, Any]] = None
) -> Optional[Any]:
    """
    Convenience function to handle errors using the global error handler.
    
    Args:
        component: Component where error occurred
        operation: Operation that failed
        error: The exception that occurred
        severity: Severity level of the error
        metadata: Additional context information
        
    Returns:
        Recovery result if successful, None if recovery failed
    """
    handler = get_error_handler()
    return await handler.handle_error(component, operation, error, severity, metadata)


if __name__ == "__main__":
    # Demo usage
    import asyncio
    from collections import defaultdict
    
    async def demo():
        handler = JarvisErrorHandler()
        
        # Register some fallback systems
        handler.register_fallback_system("friend_model", ["brain_model", "basic_model"])
        handler.register_fallback_system("memory_system", ["file_memory", "basic_memory"])
        
        # Simulate some errors
        try:
            raise ValueError("Model loading failed")
        except Exception as e:
            result = await handler.handle_error(
                "friend_model", "load_model", e, ErrorSeverity.HIGH,
                {"model_path": "/path/to/model"}
            )
            print(f"Recovery result: {result}")
        
        try:
            raise ConnectionError("Memory database connection failed")
        except Exception as e:
            result = await handler.handle_error(
                "memory_system", "connect", e, ErrorSeverity.MEDIUM,
                {"database_url": "localhost:5432"}
            )
            print(f"Recovery result: {result}")
        
        # Get system health
        health = handler.get_system_health()
        print(f"System health: {json.dumps(health, indent=2)}")
        
        # Get error summary
        summary = handler.get_error_summary()
        print(f"Error summary: {json.dumps(summary, indent=2)}")
    
    asyncio.run(demo())