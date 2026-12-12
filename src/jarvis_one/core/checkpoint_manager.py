"""
Checkpoint Manager (IRONMAN+ Phase 4)
Provides crash recovery by saving intermediate states of complex tasks.
If JARVIS crashes due to memory limits, it can resume from the last checkpoint.
"""
import os
import json
import time
from typing import Dict, Any
from jarvis_one.core.errors import get_logger

logger = get_logger()

class CheckpointManager:
    def __init__(self, persist_dir: str = "jarvis_memory/checkpoints"):
        self.persist_dir = persist_dir
        os.makedirs(self.persist_dir, exist_ok=True)

    def save_checkpoint(self, task_id: str, state: Dict[str, Any]):
        """Save the current execution state."""
        filepath = os.path.join(self.persist_dir, f"{task_id}.json")
        try:
            state['last_updated'] = time.time()
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
            logger.debug(f"[Checkpoint] State saved for task {task_id}")
            return True
        except Exception as e:
            logger.error(f"[Checkpoint] Failed to save state: {e}")
            return False

    def load_checkpoint(self, task_id: str) -> Dict[str, Any]:
        """Load the last execution state to resume."""
        filepath = os.path.join(self.persist_dir, f"{task_id}.json")
        if not os.path.exists(filepath):
            return {}
            
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"[Checkpoint] Failed to load state: {e}")
            return {}

    def clear_checkpoint(self, task_id: str):
        """Remove checkpoint after successful completion."""
        filepath = os.path.join(self.persist_dir, f"{task_id}.json")
        if os.path.exists(filepath):
            try:
                os.remove(filepath)
            except:
                pass
