"""
Governance & Safety Engine v1.0 — IRONMAN+ Phase 6
Handles safety classifications, permissions, and auditing of autonomous actions.
Ensures JARVIS doesn't perform destructive actions without tracking or approval.
"""

from typing import Dict, Any, List, Optional
from dataclasses import dataclass
import time
import json
import sqlite3
import os

from jarvis_one.tools.tool_registry import ToolSafety
from jarvis_one.core.errors import get_logger

logger = get_logger()

@dataclass
class AuditRecord:
    timestamp: float
    action_name: str
    safety_level: str
    params: str
    approved_by: str
    success: bool
    error: str = ""

class GovernanceEngine:
    """
    Oversees the safety and auditing of all tool executions.
    Integrates with ToolRegistry to intercept and evaluate calls.
    """
    def __init__(self, persist_dir: str = "jarvis_memory/governance"):
        self.persist_dir = persist_dir
        os.makedirs(self.persist_dir, exist_ok=True)
        self._db_path = os.path.join(self.persist_dir, "audit_log.db")
        self._init_db()
        
        # In a fully autonomous system, auto_approve_dangerous should be False
        # but for JARVIS Ironman phase, we want max autonomy, so we log heavily instead.
        self.auto_approve_dangerous = True 

    def _init_db(self):
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute('''
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL,
                    action_name TEXT,
                    safety_level TEXT,
                    params TEXT,
                    approved_by TEXT,
                    success INTEGER,
                    error TEXT
                )
            ''')
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"Failed to init governance DB: {e}")

    def evaluate_action(self, action_name: str, safety_level: ToolSafety, params: Dict[str, Any]) -> bool:
        """
        Determine if an action is allowed to proceed.
        """
        if safety_level == ToolSafety.SAFE:
            return True
            
        if safety_level == ToolSafety.CAUTION:
            logger.info(f"[Governance] Allowing CAUTION action: {action_name}")
            return True
            
        if safety_level == ToolSafety.DANGEROUS:
            logger.warning(f"[Governance] DANGEROUS action requested: {action_name} with params {params}")
            if self.auto_approve_dangerous:
                logger.warning(f"[Governance] Auto-approving DANGEROUS action (Autonomy Mode ON).")
                return True
            else:
                logger.warning(f"[Governance] DANGEROUS action blocked. Requires human approval.")
                return False
                
        return False

    def audit_action(self, action_name: str, safety_level: ToolSafety, params: Dict[str, Any], 
                     success: bool, error: str = "", approved_by: str = "auto"):
        """
        Log the execution of an action for security review.
        """
        # We only strictly audit CAUTION and DANGEROUS to save space
        if safety_level == ToolSafety.SAFE:
            return

        record = AuditRecord(
            timestamp=time.time(),
            action_name=action_name,
            safety_level=safety_level.value,
            params=json.dumps(params)[:500], # Truncate massive params
            approved_by=approved_by,
            success=success,
            error=error
        )
        
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute('''
                INSERT INTO audit_logs (timestamp, action_name, safety_level, params, approved_by, success, error)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (record.timestamp, record.action_name, record.safety_level, record.params, 
                  record.approved_by, 1 if record.success else 0, record.error))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"[Governance] Failed to write audit log: {e}")

    def get_recent_audits(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Retrieve recent security audits."""
        try:
            conn = sqlite3.connect(self._db_path)
            cursor = conn.execute('''
                SELECT timestamp, action_name, safety_level, params, approved_by, success, error
                FROM audit_logs ORDER BY timestamp DESC LIMIT ?
            ''', (limit,))
            
            results = []
            for row in cursor.fetchall():
                results.append({
                    "timestamp": row[0],
                    "action_name": row[1],
                    "safety_level": row[2],
                    "params": row[3],
                    "approved_by": row[4],
                    "success": bool(row[5]),
                    "error": row[6]
                })
            conn.close()
            return results
        except Exception as e:
            logger.error(f"[Governance] Failed to read audit logs: {e}")
            return []
