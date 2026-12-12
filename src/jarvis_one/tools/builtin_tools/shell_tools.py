"""
Shell and Command Tools v2.0 — IRONMAN+ Production Suite
4 production-grade shell tools for autonomous system command execution.
"""
import os
import sys
import subprocess
import platform
from pathlib import Path
from jarvis_one.tools.tool_registry import jarvis_tool, ToolSafety


@jarvis_tool(category="shell", safety=ToolSafety.DANGEROUS)
def execute_command(command: str, cwd: str = ".", timeout: int = 300) -> str:
    """Execute a shell command and return its output.
    command: The shell command to execute
    cwd: Working directory for the command
    timeout: Max execution time in seconds
    """
    try:
        result = subprocess.run(
            command, shell=True, cwd=cwd, text=True,
            capture_output=True, timeout=timeout
        )
        output = result.stdout or ""
        if result.stderr:
            output += "\n--- STDERR ---\n" + result.stderr
        if result.returncode != 0:
            output = f"[Exit Code: {result.returncode}]\n{output}"
        if len(output) > 10000:
            output = output[:5000] + "\n...[TRUNCATED]...\n" + output[-3000:]
        return output.strip() or "Command executed successfully with no output."
    except subprocess.TimeoutExpired:
        return f"Error: Command timed out after {timeout} seconds."
    except Exception as e:
        return f"Error executing command: {e}"


@jarvis_tool(category="shell", safety=ToolSafety.DANGEROUS)
def execute_powershell(script: str, timeout: int = 300) -> str:
    """Execute a PowerShell script on Windows.
    script: The PowerShell script content
    timeout: Max execution time in seconds
    """
    if platform.system() != "Windows":
        return "Error: PowerShell is only available on Windows."
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            text=True, capture_output=True, timeout=timeout
        )
        output = result.stdout or ""
        if result.stderr:
            output += "\n--- STDERR ---\n" + result.stderr
        return output.strip() or "PowerShell script executed successfully."
    except subprocess.TimeoutExpired:
        return f"Error: Script timed out after {timeout} seconds."
    except Exception as e:
        return f"Error executing PowerShell: {e}"


@jarvis_tool(category="shell", safety=ToolSafety.SAFE)
def get_system_info() -> str:
    """Get system information: OS, CPU, memory, disk usage."""
    try:
        info = [
            f"OS: {platform.system()} {platform.version()}",
            f"Platform: {platform.platform()}",
            f"Arch: {platform.machine()}",
            f"Python: {sys.version.split()[0]}",
            f"CWD: {os.getcwd()}",
            f"User: {os.environ.get('USERNAME', os.environ.get('USER', 'unknown'))}",
        ]
        try:
            import psutil
            mem = psutil.virtual_memory()
            info.append(f"RAM: {mem.used/1024**3:.1f}/{mem.total/1024**3:.1f} GB ({mem.percent}%)")
            info.append(f"CPU: {psutil.cpu_count()} cores, {psutil.cpu_percent(interval=0.5)}%")
        except ImportError:
            pass
        return "\n".join(info)
    except Exception as e:
        return f"Error getting system info: {e}"


@jarvis_tool(category="shell", safety=ToolSafety.SAFE)
def get_environment_variable(name: str) -> str:
    """Get the value of an environment variable.
    name: Name of the environment variable
    """
    value = os.environ.get(name)
    if value is None:
        return f"'{name}' is not set."
    sensitive = ["key", "secret", "token", "password", "api"]
    if any(s in name.lower() for s in sensitive):
        return f"{name} = ***MASKED***"
    return f"{name} = {value}"
