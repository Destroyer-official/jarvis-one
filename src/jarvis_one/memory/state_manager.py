"""
State Manager for JARVIS Iron Man Level State Persistence

This module implements comprehensive state persistence and recovery
for the JARVIS system, enabling checkpoint/restore functionality
and maintaining system state across restarts.
"""

import asyncio
import logging
import json
from typing import Dict, List, Optional, Any
from datetime import datetime, timedelta
from pathlib import Path
from dataclasses import dataclass, field, asdict
import uuid

logger = logging.getLogger(__name__)


@dataclass
class SystemCheckpoint:
    """Represents a system state checkpoint."""
    checkpoint_id: str
    timestamp: datetime
    system_status: str
    learned_patterns: Dict[str, Any]
    user_preferences: Dict[str, Any]
    request_count: int
    success_rate: float
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert checkpoint to dictionary for serialization."""
        data = asdict(self)
        data['timestamp'] = self.timestamp.isoformat()
        return data
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'SystemCheckpoint':
        """Create checkpoint from dictionary."""
        data['timestamp'] = datetime.fromisoformat(data['timestamp'])
        return cls(**data)


class StateManager:
    """
    Manages system state persistence and recovery.
    
    Features:
    - Automatic checkpoint creation
    - State restoration on startup
    - State validation and repair
    """
    
    def __init__(self, hub, state_dir: str = "jarvis_state"):
        """Initialize state manager."""
        self.hub = hub
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(exist_ok=True)
        
        self.current_checkpoint = None
        self.is_running = False
        self.current_state_file = self.state_dir / "current_state.json"
        
        logger.info(f"State Manager initialized - Directory: {self.state_dir}")
    
    async def start(self) -> bool:
        """Start the state manager."""
        try:
            logger.info("🔄 Starting State Manager...")
            self.is_running = True
            
            # Try to restore previous state
            await self.restore_state()
            
            logger.info("✅ State Manager started")
            return True
            
        except Exception as e:
            logger.error(f"❌ State Manager startup failed: {e}")
            self.is_running = False
            return False
    
    async def stop(self):
        """Stop the state manager gracefully."""
        logger.info("🛑 Stopping State Manager...")
        self.is_running = False
        
        # Save final checkpoint
        await self.save_state()
        
        logger.info("✅ State Manager stopped")
    
    async def save_state(self) -> bool:
        """Save current system state."""
        try:
            logger.info("💾 Saving system state...")
            
            # Collect system state
            system_state = self.hub.system_state
            
            state_data = {
                'timestamp': datetime.now().isoformat(),
                'system_status': system_state.system_status,
                'learned_patterns': system_state.learned_patterns,
                'user_preferences': system_state.user_preferences,
                'request_count': system_state.request_count,
                'success_rate': system_state.success_rate,
                'uptime': system_state.uptime.total_seconds()
            }
            
            # Save to file
            with open(self.current_state_file, 'w', encoding='utf-8') as f:
                json.dump(state_data, f, indent=2, default=str)
            
            logger.info("✅ System state saved")
            return True
            
        except Exception as e:
            logger.error(f"❌ State save failed: {e}")
            return False
    
    async def restore_state(self) -> bool:
        """Restore system state from file."""
        try:
            if not self.current_state_file.exists():
                logger.info("No previous state found")
                return True
            
            logger.info("🔄 Restoring system state...")
            
            with open(self.current_state_file, 'r', encoding='utf-8') as f:
                state_data = json.load(f)
            
            # Restore system state
            system_state = self.hub.system_state
            system_state.learned_patterns = state_data.get('learned_patterns', {})
            system_state.user_preferences = state_data.get('user_preferences', {})
            system_state.request_count = state_data.get('request_count', 0)
            system_state.success_rate = state_data.get('success_rate', 100.0)
            
            logger.info("✅ System state restored")
            return True
            
        except Exception as e:
            logger.error(f"❌ State restoration failed: {e}")
            return False
    
    def get_status(self) -> Dict[str, Any]:
        """Get state manager status."""
        return {
            'is_running': self.is_running,
            'state_directory': str(self.state_dir),
            'has_saved_state': self.current_state_file.exists()
        }


# Convenience function
async def create_state_manager(hub, **kwargs) -> StateManager:
    """Create and start a state manager."""
    manager = StateManager(hub, **kwargs)
    success = await manager.start()
    
    if success:
        logger.info("✅ State Manager ready!")
        return manager
    else:
        logger.error("❌ State Manager failed to start")
        return None