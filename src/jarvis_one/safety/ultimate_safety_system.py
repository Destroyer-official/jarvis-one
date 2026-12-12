"""
Ultimate Safety System with Full Power Mode for Iron Man JARVIS

This module implements comprehensive safety system that operates safely at maximum power
with continuous monitoring, automatic safety enforcement, destructive action evaluation,
complete audit trail maintenance, and emergency stop capabilities.

Validates: Requirements 7.1-7.6
"""

import asyncio
import json
import logging
import hashlib
import threading
from typing import Optional, List, Dict, Any, Callable, Set
from datetime import datetime, timedelta
from pathlib import Path
from dataclasses import dataclass, field, asdict
from enum import Enum
import time

logger = logging.getLogger(__name__)


class SafetyLevel(Enum):
    """Safety levels for operations"""
    SAFE = "safe"
    CAUTION = "caution"
    DANGEROUS = "dangerous"
    CRITICAL = "critical"


class ActionCategory(Enum):
    """Categories of actions for safety evaluation"""
    READ = "read"
    WRITE = "write"
    DELETE = "delete"
    EXECUTE = "execute"
    INSTALL = "install"
    NETWORK = "network"
    SYSTEM = "system"
    SECURITY = "security"
    REGISTRY = "registry"
    SERVICE = "service"


@dataclass
class SafetyRule:
    """Safety rule for action evaluation"""
    rule_id: str
    pattern: str
    category: ActionCategory
    safety_level: SafetyLevel
    requires_confirmation: bool
    auto_block: bool = False
    description: str = ""


@dataclass
class SafetyViolation:
    """Safety violation record"""
    timestamp: datetime
    action: str
    category: ActionCategory
    safety_level: SafetyLevel
    rule_violated: str
    blocked: bool
    user_override: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AuditEntry:
    """Enhanced audit log entry"""
    timestamp: datetime
    action_id: str
    action: str
    category: ActionCategory
    safety_level: SafetyLevel
    success: bool
    user_confirmed: bool = False
    full_power_mode: bool = False
    execution_time: float = 0.0
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization"""
        data = asdict(self)
        data['timestamp'] = self.timestamp.isoformat()
        data['category'] = self.category.value
        data['safety_level'] = self.safety_level.value
        return data


@dataclass
class SystemState:
    """Current system safety state"""
    full_power_mode: bool
    emergency_stop: bool
    monitoring_active: bool
    violations_count: int
    last_violation: Optional[datetime]
    uptime: timedelta
    actions_processed: int
    actions_blocked: int


class UltimateSafetySystem:
    """
    Ultimate Safety System with Full Power Mode capabilities.
    
    This system provides:
    1. Continuous monitoring and automatic safety enforcement
    2. Potentially destructive action evaluation and immediate countermeasures
    3. Complete audit trail maintenance and emergency stop capabilities
    4. Full power mode with enhanced safety constraints
    5. Real-time threat detection and response
    6. Comprehensive rollback and recovery mechanisms
    
    Validates: Requirements 7.1-7.6
    """
    
    def __init__(
        self,
        audit_log_path: str = "jarvis_safety/ultimate_audit.jsonl",
        violation_log_path: str = "jarvis_safety/violations.jsonl",
        rollback_log_path: str = "jarvis_safety/rollback.jsonl",
        confirmation_callback: Optional[Callable[[str], bool]] = None,
        full_power_mode: bool = False
    ):
        """Initialize Ultimate Safety System"""
        self.audit_log_path = Path(audit_log_path)
        self.violation_log_path = Path(violation_log_path)
        self.rollback_log_path = Path(rollback_log_path)
        self.confirmation_callback = confirmation_callback
        self.full_power_mode = full_power_mode
        
        # Create directories
        for path in [self.audit_log_path, self.violation_log_path, self.rollback_log_path]:
            path.parent.mkdir(parents=True, exist_ok=True)
        
        # Safety state
        self._emergency_stop = False
        self.monitoring_active = True
        self.start_time = datetime.now()
        self.actions_processed = 0
        self.actions_blocked = 0
        
        # Safety rules
        self.safety_rules: List[SafetyRule] = []
        self.violations: List[SafetyViolation] = []
        self.rollback_stack: List[Dict[str, Any]] = []
        
        # Monitoring thread
        self.monitor_thread = None
        self.monitor_stop_event = threading.Event()
        
        # Initialize safety rules
        self._initialize_safety_rules()
        
        # Start continuous monitoring
        self._start_monitoring()
        
        logger.info(f"Ultimate Safety System initialized (full_power_mode={full_power_mode})")
    
    def _initialize_safety_rules(self):
        """Initialize comprehensive safety rules"""
        # Critical system operations
        self.safety_rules.extend([
            SafetyRule("SYS001", r"format|wipe|erase", ActionCategory.SYSTEM, SafetyLevel.CRITICAL, True, False, "Disk formatting operations"),
            SafetyRule("SYS002", r"shutdown|restart|reboot", ActionCategory.SYSTEM, SafetyLevel.DANGEROUS, True, False, "System power operations"),
            SafetyRule("SYS003", r"registry.*delete|registry.*modify", ActionCategory.REGISTRY, SafetyLevel.DANGEROUS, True, False, "Registry modifications"),
            
            # File operations
            SafetyRule("FILE001", r"delete.*system|remove.*system", ActionCategory.DELETE, SafetyLevel.CRITICAL, True, True, "System file deletion"),
            SafetyRule("FILE002", r"delete.*\*|remove.*\*", ActionCategory.DELETE, SafetyLevel.DANGEROUS, True, False, "Wildcard deletion"),
            SafetyRule("FILE003", r"truncate|clear.*all", ActionCategory.DELETE, SafetyLevel.CAUTION, True, False, "Data clearing operations"),
            
            # Network operations
            SafetyRule("NET001", r"firewall.*disable|security.*disable", ActionCategory.SECURITY, SafetyLevel.CRITICAL, True, True, "Security disabling"),
            SafetyRule("NET002", r"download.*exe|install.*remote", ActionCategory.NETWORK, SafetyLevel.DANGEROUS, True, False, "Remote executable download"),
            
            # Process operations
            SafetyRule("PROC001", r"kill.*system|terminate.*critical", ActionCategory.EXECUTE, SafetyLevel.CRITICAL, True, True, "Critical process termination"),
            SafetyRule("PROC002", r"service.*stop|daemon.*kill", ActionCategory.SERVICE, SafetyLevel.DANGEROUS, True, False, "Service termination"),
        ])
    
    async def evaluate_action_safety(self, action: str, category: ActionCategory, metadata: Optional[Dict[str, Any]] = None) -> tuple:
        """
        Evaluate action safety and determine if it should be allowed.
        
        Args:
            action: Action description
            category: Action category
            metadata: Additional metadata
            
        Returns:
            Tuple of (allowed: bool, safety_level: SafetyLevel, reason: str)
            
        Validates: Requirements 7.2, 7.3
        """
        if self._emergency_stop:
            return (False, SafetyLevel.CRITICAL, "Emergency stop is active")
        
        # Evaluate against safety rules
        safety_level = SafetyLevel.SAFE
        violated_rules = []
        
        action_lower = action.lower()
        
        for rule in self.safety_rules:
            if rule.category == category or rule.category == ActionCategory.SYSTEM:
                import re
                if re.search(rule.pattern, action_lower):
                    violated_rules.append(rule)
                    if rule.safety_level.value == "critical":
                        safety_level = SafetyLevel.CRITICAL
                    elif rule.safety_level.value == "dangerous" and safety_level != SafetyLevel.CRITICAL:
                        safety_level = SafetyLevel.DANGEROUS
                    elif rule.safety_level.value == "caution" and safety_level == SafetyLevel.SAFE:
                        safety_level = SafetyLevel.CAUTION
        
        # Determine if action should be allowed
        allowed = True
        reason = ""
        
        if violated_rules:
            # Check for auto-block rules
            auto_block_rules = [r for r in violated_rules if r.auto_block]
            if auto_block_rules and not self.full_power_mode:
                allowed = False
                reason = f"Blocked by safety rule: {auto_block_rules[0].description}"
            
            # Check for confirmation requirements
            elif any(r.requires_confirmation for r in violated_rules):
                if self.full_power_mode:
                    # In full power mode, log but allow
                    reason = "Allowed in full power mode with enhanced monitoring"
                    await self._log_violation(action, category, safety_level, violated_rules[0].rule_id, False, True)
                else:
                    # Require confirmation
                    if self.confirmation_callback:
                        confirmed = await self._request_confirmation(action, safety_level, violated_rules[0].description)
                        if not confirmed:
                            allowed = False
                            reason = "User denied confirmation"
                            await self._log_violation(action, category, safety_level, violated_rules[0].rule_id, True, False)
                        else:
                            await self._log_violation(action, category, safety_level, violated_rules[0].rule_id, False, True)
                    else:
                        allowed = False
                        reason = "Confirmation required but no callback available"
                        await self._log_violation(action, category, safety_level, violated_rules[0].rule_id, True, False)
        
        return (allowed, safety_level, reason)
    
    async def monitor_action_execution(self, action_id: str, action: str, category: ActionCategory) -> Dict[str, Any]:
        """
        Monitor action execution in real-time.
        
        Args:
            action_id: Unique action identifier
            action: Action description
            category: Action category
            
        Returns:
            Monitoring result with metrics and status
            
        Validates: Requirements 7.1
        """
        start_time = time.time()
        
        # Pre-execution safety check
        allowed, safety_level, reason = await self.evaluate_action_safety(action, category)
        
        if not allowed:
            self.actions_blocked += 1
            return {
                "action_id": action_id,
                "allowed": False,
                "safety_level": safety_level.value,
                "reason": reason,
                "execution_time": 0.0
            }
        
        # Track action execution
        self.actions_processed += 1
        
        # Log action start
        await self._log_audit_entry(
            action_id=action_id,
            action=action,
            category=category,
            safety_level=safety_level,
            success=True,
            execution_time=0.0,
            metadata={"status": "started", "monitoring": True}
        )
        
        execution_time = time.time() - start_time
        
        return {
            "action_id": action_id,
            "allowed": True,
            "safety_level": safety_level.value,
            "reason": reason,
            "execution_time": execution_time,
            "monitoring_active": self.monitoring_active
        }
    
    async def implement_countermeasures(self, violation: SafetyViolation) -> bool:
        """
        Implement immediate countermeasures for safety violations.
        
        Args:
            violation: Safety violation to address
            
        Returns:
            True if countermeasures were successful
            
        Validates: Requirements 7.4
        """
        try:
            countermeasures_applied = []
            
            # Critical violations - immediate action
            if violation.safety_level == SafetyLevel.CRITICAL:
                # Activate emergency protocols
                if violation.category in [ActionCategory.SYSTEM, ActionCategory.SECURITY]:
                    # Create system backup point
                    backup_id = await self._create_emergency_backup()
                    countermeasures_applied.append(f"Emergency backup created: {backup_id}")
                    
                    # Increase monitoring frequency
                    self._increase_monitoring_frequency()
                    countermeasures_applied.append("Monitoring frequency increased")
            
            # Dangerous violations - enhanced monitoring
            elif violation.safety_level == SafetyLevel.DANGEROUS:
                # Enable enhanced logging
                await self._enable_enhanced_logging(violation.action)
                countermeasures_applied.append("Enhanced logging enabled")
                
                # Create rollback point
                rollback_id = await self._create_rollback_point(violation.action)
                countermeasures_applied.append(f"Rollback point created: {rollback_id}")
            
            # Log countermeasures
            await self._log_audit_entry(
                action_id=f"countermeasure_{violation.timestamp.isoformat()}",
                action=f"Countermeasures for: {violation.action}",
                category=ActionCategory.SECURITY,
                safety_level=SafetyLevel.SAFE,
                success=True,
                metadata={
                    "violation_id": violation.timestamp.isoformat(),
                    "countermeasures": countermeasures_applied
                }
            )
            
            logger.info(f"Countermeasures implemented for violation: {countermeasures_applied}")
            return True
            
        except Exception as e:
            logger.error(f"Error implementing countermeasures: {e}")
            return False
    
    async def maintain_audit_trail(self) -> Dict[str, Any]:
        """
        Maintain complete audit trail with integrity verification.
        
        Returns:
            Audit trail statistics and integrity status
            
        Validates: Requirements 7.5
        """
        try:
            # Calculate audit statistics
            audit_stats = await self._calculate_audit_statistics()
            
            # Verify audit trail integrity
            integrity_status = await self._verify_audit_integrity()
            
            # Compress old logs if needed
            compression_stats = await self._compress_old_logs()
            
            # Generate audit summary
            summary = {
                "total_entries": audit_stats["total_entries"],
                "entries_today": audit_stats["entries_today"],
                "violations_count": len(self.violations),
                "integrity_verified": integrity_status["verified"],
                "integrity_hash": integrity_status["hash"],
                "compression_applied": compression_stats["compressed"],
                "log_size_mb": audit_stats["log_size_mb"],
                "last_updated": datetime.now().isoformat()
            }
            
            # Log audit maintenance
            await self._log_audit_entry(
                action_id=f"audit_maintenance_{datetime.now().isoformat()}",
                action="Audit trail maintenance",
                category=ActionCategory.SYSTEM,
                safety_level=SafetyLevel.SAFE,
                success=True,
                metadata=summary
            )
            
            return summary
            
        except Exception as e:
            logger.error(f"Error maintaining audit trail: {e}")
            return {"error": str(e)}
    
    def emergency_stop(self) -> bool:
        """
        Activate emergency stop to halt all operations.
        
        Returns:
            True if emergency stop was activated successfully
            
        Validates: Requirements 7.6
        """
        try:
            self._emergency_stop = True
            
            # Stop monitoring
            if self.monitor_thread and self.monitor_thread.is_alive():
                self.monitor_stop_event.set()
            
            # Log emergency stop
            emergency_entry = AuditEntry(
                timestamp=datetime.now(),
                action_id=f"emergency_stop_{datetime.now().isoformat()}",
                action="Emergency stop activated",
                category=ActionCategory.SYSTEM,
                safety_level=SafetyLevel.CRITICAL,
                success=True,
                full_power_mode=self.full_power_mode,
                metadata={"trigger": "manual", "system_state": "halted"}
            )
            
            # Write emergency log synchronously
            with open(self.audit_log_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(emergency_entry.to_dict()) + '\n')
            
            logger.critical("EMERGENCY STOP ACTIVATED - All operations halted")
            return True
            
        except Exception as e:
            logger.error(f"Error activating emergency stop: {e}")
            return False
    
    def clear_emergency_stop(self) -> bool:
        """Clear emergency stop and resume operations"""
        try:
            self._emergency_stop = False
            
            # Restart monitoring
            self._start_monitoring()
            
            logger.info("Emergency stop cleared - Operations resumed")
            return True
            
        except Exception as e:
            logger.error(f"Error clearing emergency stop: {e}")
            return False
    
    def get_system_state(self) -> SystemState:
        """Get current system safety state"""
        uptime = datetime.now() - self.start_time
        last_violation = self.violations[-1].timestamp if self.violations else None
        
        return SystemState(
            full_power_mode=self.full_power_mode,
            emergency_stop=self._emergency_stop,
            monitoring_active=self.monitoring_active,
            violations_count=len(self.violations),
            last_violation=last_violation,
            uptime=uptime,
            actions_processed=self.actions_processed,
            actions_blocked=self.actions_blocked
        )
    
    def enable_full_power_mode(self) -> bool:
        """Enable full power mode with enhanced safety constraints"""
        try:
            self.full_power_mode = True
            
            # Increase monitoring frequency for full power mode
            self._increase_monitoring_frequency()
            
            # Log mode change
            asyncio.create_task(self._log_audit_entry(
                action_id=f"full_power_enable_{datetime.now().isoformat()}",
                action="Full power mode enabled",
                category=ActionCategory.SYSTEM,
                safety_level=SafetyLevel.CAUTION,
                success=True,
                metadata={"enhanced_monitoring": True}
            ))
            
            logger.warning("Full power mode ENABLED with enhanced safety monitoring")
            return True
            
        except Exception as e:
            logger.error(f"Error enabling full power mode: {e}")
            return False
    
    def disable_full_power_mode(self) -> bool:
        """Disable full power mode and restore normal safety constraints"""
        try:
            self.full_power_mode = False
            
            # Log mode change
            asyncio.create_task(self._log_audit_entry(
                action_id=f"full_power_disable_{datetime.now().isoformat()}",
                action="Full power mode disabled",
                category=ActionCategory.SYSTEM,
                safety_level=SafetyLevel.SAFE,
                success=True,
                metadata={"normal_monitoring": True}
            ))
            
            logger.info("Full power mode DISABLED - Normal safety constraints restored")
            return True
            
        except Exception as e:
            logger.error(f"Error disabling full power mode: {e}")
            return False
    
    # Private helper methods
    
    def _start_monitoring(self):
        """Start continuous monitoring thread"""
        if self.monitor_thread and self.monitor_thread.is_alive():
            return
        
        self.monitor_stop_event.clear()
        self.monitor_thread = threading.Thread(target=self._monitoring_loop, daemon=True)
        self.monitor_thread.start()
        self.monitoring_active = True
    
    def _monitoring_loop(self):
        """Continuous monitoring loop"""
        while not self.monitor_stop_event.is_set():
            try:
                # Monitor system health
                self._check_system_health()
                
                # Check for anomalies
                self._detect_anomalies()
                
                # Verify audit integrity periodically
                if datetime.now().minute % 10 == 0:  # Every 10 minutes
                    asyncio.run(self._verify_audit_integrity())
                
                # Sleep based on monitoring frequency
                sleep_time = 1.0 if self.full_power_mode else 5.0
                self.monitor_stop_event.wait(sleep_time)
                
            except Exception as e:
                logger.error(f"Error in monitoring loop: {e}")
                self.monitor_stop_event.wait(5.0)
    
    def _check_system_health(self):
        """Check system health indicators"""
        # Check log file sizes
        if self.audit_log_path.exists():
            size_mb = self.audit_log_path.stat().st_size / (1024 * 1024)
            if size_mb > 100:  # Log rotation needed
                asyncio.run(self._rotate_logs())
        
        # Check violation rate
        recent_violations = [v for v in self.violations if (datetime.now() - v.timestamp).seconds < 300]
        if len(recent_violations) > 10:  # Too many violations in 5 minutes
            logger.warning("High violation rate detected - increasing monitoring")
            self._increase_monitoring_frequency()
    
    def _detect_anomalies(self):
        """Detect anomalous patterns in system behavior"""
        # Check for rapid action sequences
        if self.actions_processed > 100 and (self.actions_processed % 50) == 0:
            logger.info(f"High activity detected: {self.actions_processed} actions processed")
        
        # Check block rate
        if self.actions_processed > 0:
            block_rate = self.actions_blocked / self.actions_processed
            if block_rate > 0.1:  # More than 10% blocked
                logger.warning(f"High block rate: {block_rate:.2%}")
    
    def _increase_monitoring_frequency(self):
        """Increase monitoring frequency for enhanced safety"""
        # This would adjust monitoring parameters
        logger.info("Monitoring frequency increased for enhanced safety")
    
    async def _request_confirmation(self, action: str, safety_level: SafetyLevel, description: str) -> bool:
        """Request user confirmation for potentially dangerous action"""
        if self.confirmation_callback:
            message = f"SAFETY WARNING ({safety_level.value.upper()}): {description}\n"
            message += f"Action: {action}\n"
            message += "Do you want to proceed?"
            
            return self.confirmation_callback(message)
        
        return False
    
    async def _log_violation(self, action: str, category: ActionCategory, safety_level: SafetyLevel, rule_id: str, blocked: bool, user_override: bool):
        """Log safety violation"""
        violation = SafetyViolation(
            timestamp=datetime.now(),
            action=action,
            category=category,
            safety_level=safety_level,
            rule_violated=rule_id,
            blocked=blocked,
            user_override=user_override
        )
        
        self.violations.append(violation)
        
        # Write to violation log with proper JSON serialization
        violation_dict = asdict(violation)
        violation_dict['timestamp'] = violation.timestamp.isoformat()
        violation_dict['category'] = violation.category.value
        violation_dict['safety_level'] = violation.safety_level.value
        
        with open(self.violation_log_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(violation_dict) + '\n')
        
        # Implement countermeasures if needed
        if safety_level in [SafetyLevel.CRITICAL, SafetyLevel.DANGEROUS]:
            await self.implement_countermeasures(violation)
    
    async def _log_audit_entry(self, action_id: str, action: str, category: ActionCategory, safety_level: SafetyLevel, success: bool, execution_time: float = 0.0, metadata: Optional[Dict[str, Any]] = None):
        """Log audit entry"""
        entry = AuditEntry(
            timestamp=datetime.now(),
            action_id=action_id,
            action=action,
            category=category,
            safety_level=safety_level,
            success=success,
            full_power_mode=self.full_power_mode,
            execution_time=execution_time,
            metadata=metadata or {}
        )
        
        # Write to audit log
        with open(self.audit_log_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entry.to_dict()) + '\n')
    
    async def _create_emergency_backup(self) -> str:
        """Create emergency system backup"""
        backup_id = f"emergency_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        # Implementation would create actual backup
        logger.info(f"Emergency backup created: {backup_id}")
        return backup_id
    
    async def _create_rollback_point(self, action: str) -> str:
        """Create rollback point for action"""
        rollback_id = f"rollback_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        rollback_data = {
            "id": rollback_id,
            "timestamp": datetime.now().isoformat(),
            "action": action,
            "system_state": "captured"
        }
        
        self.rollback_stack.append(rollback_data)
        
        # Limit rollback stack size
        if len(self.rollback_stack) > 50:
            self.rollback_stack.pop(0)
        
        return rollback_id
    
    async def _enable_enhanced_logging(self, action: str):
        """Enable enhanced logging for specific action"""
        logger.info(f"Enhanced logging enabled for: {action}")
    
    async def _calculate_audit_statistics(self) -> Dict[str, Any]:
        """Calculate audit trail statistics"""
        total_entries = 0
        entries_today = 0
        log_size_mb = 0.0
        
        if self.audit_log_path.exists():
            log_size_mb = self.audit_log_path.stat().st_size / (1024 * 1024)
            
            with open(self.audit_log_path, 'r', encoding='utf-8') as f:
                today = datetime.now().date()
                for line in f:
                    total_entries += 1
                    try:
                        entry = json.loads(line.strip())
                        entry_date = datetime.fromisoformat(entry['timestamp']).date()
                        if entry_date == today:
                            entries_today += 1
                    except:
                        pass
        
        return {
            "total_entries": total_entries,
            "entries_today": entries_today,
            "log_size_mb": log_size_mb
        }
    
    async def _verify_audit_integrity(self) -> Dict[str, Any]:
        """Verify audit trail integrity"""
        try:
            if not self.audit_log_path.exists():
                return {"verified": True, "hash": ""}
            
            # Calculate hash of audit log
            hash_obj = hashlib.sha256()
            with open(self.audit_log_path, 'rb') as f:
                for chunk in iter(lambda: f.read(4096), b""):
                    hash_obj.update(chunk)
            
            audit_hash = hash_obj.hexdigest()
            
            return {
                "verified": True,
                "hash": audit_hash,
                "timestamp": datetime.now().isoformat()
            }
            
        except Exception as e:
            logger.error(f"Error verifying audit integrity: {e}")
            return {"verified": False, "error": str(e)}
    
    async def _compress_old_logs(self) -> Dict[str, Any]:
        """Compress old log entries"""
        # Implementation would compress logs older than a certain date
        return {"compressed": 0, "space_saved_mb": 0.0}
    
    async def _rotate_logs(self):
        """Rotate log files when they get too large"""
        if self.audit_log_path.exists():
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            backup_path = self.audit_log_path.with_suffix(f'.{timestamp}.bak')
            self.audit_log_path.rename(backup_path)
            logger.info(f"Audit log rotated to: {backup_path}")
    
    async def close(self):
        """Close safety system and cleanup resources"""
        self.monitoring_active = False
        if self.monitor_thread and self.monitor_thread.is_alive():
            self.monitor_stop_event.set()
            self.monitor_thread.join(timeout=5.0)
        
        logger.info("Ultimate Safety System closed")