"""
Skill Analytics and Monitoring

Tracks skill usage, performance, and provides analytics.

Requirements: 23.23, 23.24
"""

import time
import logging
from typing import Dict, List, Any
from dataclasses import dataclass, asdict
from collections import defaultdict

logger = logging.getLogger(__name__)


@dataclass
class SkillInvocation:
    """Skill invocation record"""
    skill_name: str
    timestamp: float
    execution_time: float
    status: str
    params: Dict[str, Any]
    result: Any = None
    error: str = None


class SkillAnalytics:
    """
    Skill analytics and monitoring system.
    
    Requirements: 23.23, 23.24
    """
    
    def __init__(self):
        """Initialize analytics."""
        self.invocations: List[SkillInvocation] = []
        self.skill_stats: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
            "count": 0,
            "total_time": 0.0,
            "successes": 0,
            "failures": 0
        })
        
        logger.info("Skill Analytics initialized")
    
    def record_invocation(self, skill_name: str, execution_time: float,
                         status: str, params: Dict[str, Any],
                         result: Any = None, error: str = None):
        """Record a skill invocation."""
        invocation = SkillInvocation(
            skill_name=skill_name,
            timestamp=time.time(),
            execution_time=execution_time,
            status=status,
            params=params,
            result=result,
            error=error
        )
        
        self.invocations.append(invocation)
        
        # Update stats
        stats = self.skill_stats[skill_name]
        stats["count"] += 1
        stats["total_time"] += execution_time
        
        if status == "completed":
            stats["successes"] += 1
        else:
            stats["failures"] += 1
        
        logger.debug(f"Recorded invocation for skill: {skill_name}")
    
    def get_most_used_skills(self, n: int = 10) -> List[Dict[str, Any]]:
        """Get most frequently used skills."""
        sorted_skills = sorted(
            self.skill_stats.items(),
            key=lambda x: x[1]["count"],
            reverse=True
        )
        
        return [
            {"skill": name, **stats}
            for name, stats in sorted_skills[:n]
        ]
    
    def get_skill_performance(self, skill_name: str) -> Dict[str, Any]:
        """Get performance metrics for a skill."""
        if skill_name not in self.skill_stats:
            return {"error": f"No data for skill: {skill_name}"}
        
        stats = self.skill_stats[skill_name]
        
        return {
            "skill": skill_name,
            "invocations": stats["count"],
            "average_time": stats["total_time"] / stats["count"] if stats["count"] > 0 else 0,
            "success_rate": stats["successes"] / stats["count"] if stats["count"] > 0 else 0,
            "total_time": stats["total_time"]
        }
    
    def get_dashboard_data(self) -> Dict[str, Any]:
        """Get analytics dashboard data."""
        return {
            "total_invocations": len(self.invocations),
            "unique_skills": len(self.skill_stats),
            "most_used": self.get_most_used_skills(5),
            "overall_success_rate": self._calculate_overall_success_rate()
        }
    
    def _calculate_overall_success_rate(self) -> float:
        """Calculate overall success rate."""
        total_successes = sum(s["successes"] for s in self.skill_stats.values())
        total_count = sum(s["count"] for s in self.skill_stats.values())
        
        return total_successes / total_count if total_count > 0 else 0.0
