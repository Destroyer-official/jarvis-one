"""
System Control Tools — IRONMAN+ Production Suite
6 production tools for OS-level control and monitoring.
"""
import os
import time
import json
import platform
import subprocess
from pathlib import Path
from datetime import datetime
from jarvis_one.tools.tool_registry import jarvis_tool, ToolSafety


@jarvis_tool(category="system", safety=ToolSafety.SAFE)
def get_running_processes(sort_by: str = "memory", limit: int = 15) -> str:
    """Get list of running processes sorted by resource usage.
    sort_by: Sort by 'memory' or 'cpu'
    limit: Max number of processes to show
    """
    try:
        import psutil
        procs = []
        for p in psutil.process_iter(['pid', 'name', 'memory_percent', 'cpu_percent']):
            try:
                info = p.info
                procs.append(info)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        key = 'memory_percent' if sort_by == 'memory' else 'cpu_percent'
        procs.sort(key=lambda x: x.get(key, 0) or 0, reverse=True)

        lines = [f"{'PID':<8} {'Name':<30} {'Memory%':<10} {'CPU%':<10}"]
        lines.append("-" * 58)
        for p in procs[:limit]:
            lines.append(
                f"{p.get('pid', 0):<8} {str(p.get('name', ''))[:28]:<30} "
                f"{p.get('memory_percent', 0) or 0:<10.1f} {p.get('cpu_percent', 0) or 0:<10.1f}"
            )
        return "\n".join(lines)
    except ImportError:
        return "Error: psutil not installed. Run: pip install psutil"
    except Exception as e:
        return f"Error getting processes: {e}"


@jarvis_tool(category="system", safety=ToolSafety.DANGEROUS)
def kill_process(pid: int) -> str:
    """Kill a process by its PID. Use with extreme caution.
    pid: Process ID to kill
    """
    try:
        import psutil
        proc = psutil.Process(pid)
        name = proc.name()
        proc.kill()
        return f"Killed process {name} (PID: {pid})"
    except ImportError:
        return "Error: psutil not installed."
    except Exception as e:
        return f"Error killing process {pid}: {e}"


@jarvis_tool(category="system", safety=ToolSafety.SAFE)
def get_gpu_info() -> str:
    """Get GPU information and VRAM usage (if available)."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            lines = ["=== GPU Info ==="]
            for line in result.stdout.strip().split("\n"):
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 5:
                    lines.append(f"GPU: {parts[0]}")
                    lines.append(f"VRAM Total: {parts[1]} MB")
                    lines.append(f"VRAM Used: {parts[2]} MB")
                    lines.append(f"VRAM Free: {parts[3]} MB")
                    lines.append(f"GPU Util: {parts[4]}%")
            return "\n".join(lines)
        return "nvidia-smi returned error. GPU info unavailable."
    except FileNotFoundError:
        return "NVIDIA GPU tools not found. No NVIDIA GPU detected."
    except Exception as e:
        return f"Error getting GPU info: {e}"


@jarvis_tool(category="system", safety=ToolSafety.SAFE)
def get_disk_usage(path: str = "/") -> str:
    """Get disk usage information for a specific path.
    path: Path to check disk usage for (default root)
    """
    try:
        import shutil
        if platform.system() == "Windows" and path == "/":
            path = "C:\\"
        total, used, free = shutil.disk_usage(path)
        return (
            f"Path: {path}\n"
            f"Total: {total / (1024**3):.1f} GB\n"
            f"Used: {used / (1024**3):.1f} GB ({used/total*100:.1f}%)\n"
            f"Free: {free / (1024**3):.1f} GB ({free/total*100:.1f}%)"
        )
    except Exception as e:
        return f"Error getting disk usage: {e}"


@jarvis_tool(category="system", safety=ToolSafety.SAFE)
def get_current_datetime() -> str:
    """Get the current date and time in multiple formats."""
    now = datetime.now()
    return (
        f"Date: {now.strftime('%Y-%m-%d')}\n"
        f"Time: {now.strftime('%H:%M:%S')}\n"
        f"Day: {now.strftime('%A')}\n"
        f"ISO: {now.isoformat()}\n"
        f"Timestamp: {time.time()}"
    )


@jarvis_tool(category="system", safety=ToolSafety.CAUTION)
def set_clipboard(content: str) -> str:
    """Copy text to the system clipboard.
    content: Text to copy to clipboard
    """
    try:
        if platform.system() == "Windows":
            process = subprocess.Popen(
                ['clip'], stdin=subprocess.PIPE, shell=True
            )
            process.communicate(content.encode('utf-16le'))
            return f"Copied {len(content)} chars to clipboard."
        else:
            return "Clipboard access only supported on Windows."
    except Exception as e:
        return f"Error setting clipboard: {e}"
