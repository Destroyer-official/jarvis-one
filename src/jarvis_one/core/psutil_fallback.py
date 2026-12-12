"""
Fallback utilities for psutil functionality when psutil is not available.
"""

import logging

logger = logging.getLogger(__name__)

class FallbackPsutil:
    """Fallback class that provides basic psutil-like functionality."""
    
    @staticmethod
    def cpu_percent(interval=None):
        """Fallback CPU percentage."""
        return 0.0
    
    @staticmethod
    def virtual_memory():
        """Fallback virtual memory info."""
        class MemInfo:
            percent = 0.0
            total = 0
            available = 0
            used = 0
        return MemInfo()
    
    @staticmethod
    def disk_usage(path):
        """Fallback disk usage info."""
        class DiskInfo:
            percent = 0.0
            total = 0
            free = 0
            used = 0
        return DiskInfo()
    
    @staticmethod
    def Process(pid=None):
        """Fallback process info."""
        class ProcessInfo:
            def memory_info(self):
                class MemInfo:
                    rss = 0
                return MemInfo()
            
            def cpu_percent(self):
                return 0.0
        return ProcessInfo()

def get_psutil():
    """Get psutil module or fallback."""
    try:
        import psutil
        return psutil
    except (ImportError, ModuleNotFoundError) as e:
        logger.warning(f"psutil not available ({e}), using fallback implementation")
        return FallbackPsutil()