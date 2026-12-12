"""
Sandbox Executor
Provides a safe environment for JARVIS to test the python tools it generates
before adding them to its production capability forge.
Utilizes isolated subprocess execution with safety limits.
"""

from typing import Dict, Any
import tempfile
import subprocess
import os
import time
from jarvis_one.core.errors import get_logger

logger = get_logger()

class SandboxExecutor:
    def __init__(self, timeout_seconds: int = 15):
        self.timeout = timeout_seconds

    def execute_safely(self, python_code: str) -> Dict[str, Any]:
        """
        Executes arbitrary Python code in an isolated subprocess.
        """
        logger.info("Executing code in Sandra Sandbox...")
        
        # Inject standard safety preamble
        preamble = (
            "import os, sys\n"
            "# Sandbox overrides\n"
            "os.chmod = lambda *a, **kw: None\n"
            "os.remove = lambda *a, **kw: None\n"
        )
        safe_code = preamble + python_code
        
        result_payload = {
            "success": False,
            "stdout": "",
            "stderr": "",
            "error": "Unknown",
            "execution_time": 0.0
        }

        # Create temporary file
        fd, temp_path = tempfile.mkstemp(suffix=".py")
        try:
            with os.fdopen(fd, 'w') as f:
                f.write(safe_code)
                
            start_time = time.time()
            
            # Execute it
            process = subprocess.Popen(
                ["python", temp_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            
            try:
                stdout, stderr = process.communicate(timeout=self.timeout)
                result_payload["stdout"] = stdout
                result_payload["stderr"] = stderr
                result_payload["success"] = process.returncode == 0
                if process.returncode != 0:
                    result_payload["error"] = f"Process exited with code {process.returncode}"
                else:
                    result_payload["error"] = None
                    
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
                result_payload["stdout"] = stdout
                result_payload["stderr"] = stderr
                result_payload["error"] = f"Timeout reached ({self.timeout}s)"
                logger.warning(f"Sandbox execution timed out after {self.timeout}s.")
                
            result_payload["execution_time"] = time.time() - start_time
            
        except Exception as e:
            result_payload["error"] = f"Sandbox wrapper exception: {str(e)}"
            logger.error(f"Sandbox failure: {e}")
        finally:
            # Cleanup
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
                    
        return result_payload
