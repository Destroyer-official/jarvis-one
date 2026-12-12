"""
Code Execution Sandbox for JARVIS
Safely executes Python code with resource limits and security restrictions.

This module provides secure code execution capabilities with:
- Sandboxed execution environment
- Resource limits (timeout, output size)
- Security validation (restricted imports, dangerous patterns)
- Self-debugging with automatic error fixing

**Production-Ready Features:**
- Comprehensive logging
- Type hints throughout
- Detailed docstrings
- Error handling
- Security validation

**Validates: Requirements 10.1, 10.4, 10.5**
"""

import subprocess
import sys
import os
import tempfile
import time
import signal
import logging
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
import threading

# Configure logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


@dataclass
class ExecutionResult:
    """Result of code execution."""
    success: bool
    stdout: str
    stderr: str
    exit_code: int
    execution_time: float
    error_message: Optional[str] = None
    memory_used: Optional[int] = None  # Memory in bytes
    cpu_percent: Optional[float] = None  # CPU usage percentage
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert result to dictionary for serialization."""
        return {
            'success': self.success,
            'stdout': self.stdout,
            'stderr': self.stderr,
            'exit_code': self.exit_code,
            'execution_time': self.execution_time,
            'error_message': self.error_message,
            'memory_used': self.memory_used,
            'cpu_percent': self.cpu_percent
        }


class CodeExecutor:
    """Executes Python code in a sandboxed environment with resource limits."""
    
    # Restricted imports that pose security risks
    RESTRICTED_IMPORTS = {
        'os.system', 'import subprocess', 'from subprocess', 'eval(', 'exec(', 'compile(',
        '__import__(', 'open(', 'file(', 'input(', 'raw_input(',
        'execfile(', 'reload(', 'import importlib', 'from importlib', ' imp.',
        'import ctypes', 'from ctypes', 'import multiprocessing', 'from multiprocessing',
        'import threading', 'from threading', 'import socket', 'from socket',
        'import urllib', 'from urllib', 'import requests', 'from requests',
        'import http', 'from http', 'import ftplib', 'from ftplib',
        'import telnetlib', 'from telnetlib',
        'shutil.rmtree', 'os.remove', 'os.rmdir', 'os.unlink',
        'pathlib.Path.unlink', 'pathlib.Path.rmdir'
    }
    
    # Allowed safe imports
    ALLOWED_IMPORTS = {
        'math', 'random', 'datetime', 'time', 'json', 'csv',
        'collections', 'itertools', 'functools', 're', 'string',
        'decimal', 'fractions', 'statistics', 'copy', 'pprint',
        'enum', 'dataclasses', 'typing', 'abc'
    }
    
    def __init__(self, timeout: int = 30, max_output_size: int = 10000) -> None:
        """
        Initialize the code executor.
        
        Args:
            timeout: Maximum execution time in seconds (default: 30)
            max_output_size: Maximum size of stdout/stderr in characters (default: 10000)
        
        Raises:
            ValueError: If timeout or max_output_size are invalid
        """
        if timeout <= 0:
            raise ValueError("Timeout must be positive")
        if max_output_size <= 0:
            raise ValueError("Max output size must be positive")
            
        self.timeout = timeout
        self.max_output_size = max_output_size
        self.temp_dir = tempfile.gettempdir()
        
        # Execution statistics
        self.total_executions = 0
        self.successful_executions = 0
        self.failed_executions = 0
        self.total_execution_time = 0.0
        self.security_violations = 0
        
        logger.info(f"CodeExecutor initialized (timeout={timeout}s, max_output={max_output_size})")
    
    def execute_python(self, code: str, timeout: Optional[int] = None) -> ExecutionResult:
        """
        Execute Python code in a subprocess with timeout and resource limits.
        
        This method provides secure code execution with:
        - Security validation before execution
        - Timeout enforcement
        - Output size limits
        - Automatic cleanup
        
        Args:
            code: Python code to execute
            timeout: Optional timeout override in seconds (uses default if None)
            
        Returns:
            ExecutionResult with execution details including:
            - success: Whether execution completed successfully
            - stdout: Standard output from execution
            - stderr: Standard error from execution
            - exit_code: Process exit code
            - execution_time: Time taken to execute
            - error_message: Error description if failed
        
        Example:
            >>> executor = CodeExecutor()
            >>> result = executor.execute_python("print('Hello')")
            >>> print(result.stdout)
            Hello
        """
        if timeout is None:
            timeout = self.timeout
        
        logger.debug(f"Executing Python code (timeout={timeout}s)")
        
        # Track execution
        self.total_executions += 1
        
        # Validate code for security issues
        validation_error = self._validate_code(code)
        if validation_error:
            self.security_violations += 1
            self.failed_executions += 1
            logger.warning(f"Security validation failed: {validation_error}")
            return ExecutionResult(
                success=False,
                stdout="",
                stderr="",
                exit_code=-1,
                execution_time=0.0,
                error_message=f"Security validation failed: {validation_error}"
            )
        
        # Create temporary file for code
        temp_file = None
        try:
            temp_file = self._create_temp_file(code)
            
            # Execute in subprocess
            start_time = time.time()
            result = self._run_subprocess(temp_file, timeout)
            execution_time = time.time() - start_time
            
            # Truncate output if too large
            stdout = result['stdout'][:self.max_output_size]
            stderr = result['stderr'][:self.max_output_size]
            
            if len(result['stdout']) > self.max_output_size:
                stdout += "\n[Output truncated...]"
            if len(result['stderr']) > self.max_output_size:
                stderr += "\n[Error output truncated...]"
            
            # Track statistics
            self.total_execution_time += execution_time
            if result['exit_code'] == 0:
                self.successful_executions += 1
            else:
                self.failed_executions += 1
            
            return ExecutionResult(
                success=result['exit_code'] == 0,
                stdout=stdout,
                stderr=stderr,
                exit_code=result['exit_code'],
                execution_time=execution_time,
                error_message=result.get('error_message')
            )
            
        except Exception as e:
            self.failed_executions += 1
            logger.error(f"Execution error: {e}")
            return ExecutionResult(
                success=False,
                stdout="",
                stderr="",
                exit_code=-1,
                execution_time=0.0,
                error_message=f"Execution error: {str(e)}"
            )
        finally:
            # Cleanup temporary file
            if temp_file and os.path.exists(temp_file):
                try:
                    os.remove(temp_file)
                except Exception:
                    pass
    
    def execute_in_venv(self, code: str, requirements: List[str]) -> ExecutionResult:
        """
        Execute code in a virtual environment with specific requirements.
        
        Args:
            code: Python code to execute
            requirements: List of package requirements (e.g., ['numpy', 'pandas'])
            
        Returns:
            ExecutionResult with execution details
        """
        # For now, execute in current environment
        # Full venv creation would be more complex and time-consuming
        # This is a simplified version that checks if packages are available
        
        missing_packages = []
        for req in requirements:
            try:
                __import__(req)
            except ImportError:
                missing_packages.append(req)
        
        if missing_packages:
            return ExecutionResult(
                success=False,
                stdout="",
                stderr="",
                exit_code=-1,
                execution_time=0.0,
                error_message=f"Missing required packages: {', '.join(missing_packages)}"
            )
        
        return self.execute_python(code)
    
    def capture_output(self) -> str:
        """
        Capture current output buffer.
        This is a placeholder for compatibility.
        
        Returns:
            Empty string (output is captured in execute_python)
        """
        return ""
    
    def get_statistics(self) -> Dict[str, Any]:
        """
        Get execution statistics.
        
        Returns:
            Dictionary containing execution statistics
        """
        avg_execution_time = (
            self.total_execution_time / self.total_executions 
            if self.total_executions > 0 else 0.0
        )
        
        success_rate = (
            self.successful_executions / self.total_executions 
            if self.total_executions > 0 else 0.0
        )
        
        return {
            'total_executions': self.total_executions,
            'successful_executions': self.successful_executions,
            'failed_executions': self.failed_executions,
            'security_violations': self.security_violations,
            'success_rate': success_rate,
            'average_execution_time': avg_execution_time,
            'total_execution_time': self.total_execution_time
        }
    
    def reset_statistics(self) -> None:
        """Reset execution statistics."""
        self.total_executions = 0
        self.successful_executions = 0
        self.failed_executions = 0
        self.total_execution_time = 0.0
        self.security_violations = 0
        logger.info("Execution statistics reset")
    
    def _validate_code(self, code: str) -> Optional[str]:
        """
        Validate code for security issues.
        
        Args:
            code: Code to validate
            
        Returns:
            Error message if validation fails, None if valid
        """
        # Check for restricted imports
        for restricted in self.RESTRICTED_IMPORTS:
            if restricted in code:
                return f"Restricted import or function detected: {restricted}"
        
        # Check for dangerous patterns
        dangerous_patterns = [
            '__builtins__',
            'globals()',
            'locals()',
            'vars(',
            'dir(',
            'getattr',
            'setattr',
            'delattr',
            'hasattr',
        ]
        
        for pattern in dangerous_patterns:
            if pattern in code:
                return f"Potentially dangerous pattern detected: {pattern}"
        
        return None
    
    def _create_temp_file(self, code: str) -> str:
        """
        Create a temporary file with the code.
        
        Args:
            code: Code to write to file
            
        Returns:
            Path to temporary file
        """
        fd, temp_path = tempfile.mkstemp(suffix='.py', dir=self.temp_dir)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(code)
            return temp_path
        except Exception:
            os.close(fd)
            raise
    
    def _run_subprocess(self, script_path: str, timeout: int) -> dict:
        """
        Run Python script in subprocess with timeout.
        
        Args:
            script_path: Path to Python script
            timeout: Timeout in seconds
            
        Returns:
            Dictionary with stdout, stderr, exit_code, and optional error_message
        """
        try:
            # Use current Python interpreter
            python_executable = sys.executable
            
            # Run subprocess with timeout
            kwargs = {
                'stdout': subprocess.PIPE,
                'stderr': subprocess.PIPE,
                'text': True
            }
            
            # Add Windows-specific flags
            if sys.platform == 'win32':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            
            process = subprocess.Popen([python_executable, script_path], **kwargs)
            
            try:
                stdout, stderr = process.communicate(timeout=timeout)
                return {
                    'stdout': stdout,
                    'stderr': stderr,
                    'exit_code': process.returncode
                }
            except subprocess.TimeoutExpired:
                # Kill the process if it times out
                process.kill()
                try:
                    stdout, stderr = process.communicate(timeout=1)
                except subprocess.TimeoutExpired:
                    # Force terminate if still running
                    process.terminate()
                    stdout, stderr = "", ""
                return {
                    'stdout': stdout,
                    'stderr': stderr,
                    'exit_code': -1,
                    'error_message': f"Execution timed out after {timeout} seconds"
                }
                
        except Exception as e:
            return {
                'stdout': '',
                'stderr': '',
                'exit_code': -1,
                'error_message': str(e)
            }


class SelfDebuggingExecutor:
    """
    Wrapper around CodeExecutor that implements self-debugging loop.
    Works with the Coder agent to automatically fix errors.
    """
    
    def __init__(self, coder_agent, max_retries: int = 3):
        """
        Initialize self-debugging executor.
        
        Args:
            coder_agent: LLMAgent instance loaded with 'coder' role
            max_retries: Maximum number of retry attempts
        """
        self.executor = CodeExecutor()
        self.coder_agent = coder_agent
        self.max_retries = max_retries
    
    def execute_with_debugging(self, code: str, context: str = "") -> ExecutionResult:
        """
        Execute code with automatic debugging on failure.
        
        Args:
            code: Python code to execute
            context: Optional context about what the code should do
            
        Returns:
            Final ExecutionResult after retries
        """
        current_code = code
        
        for attempt in range(self.max_retries):
            print(f"\n🔧 Execution attempt {attempt + 1}/{self.max_retries}...")
            
            # Execute the code
            result = self.executor.execute_python(current_code)
            
            # If successful, return immediately
            if result.success:
                print(f"✅ Execution successful!")
                return result
            
            # If this was the last attempt, return the failed result
            if attempt == self.max_retries - 1:
                print(f"❌ Max retries reached. Execution failed.")
                return result
            
            # Try to fix the error using the Coder agent
            print(f"⚠️ Error detected: {result.stderr or result.error_message}")
            print(f"🤔 Attempting to fix...")
            
            current_code = self._generate_fix(current_code, result, context)
            
            if not current_code:
                print(f"❌ Could not generate fix.")
                return result
        
        return result
    
    def _generate_fix(self, original_code: str, error_result: ExecutionResult, context: str) -> Optional[str]:
        """
        Use Coder agent to generate a fixed version of the code.
        
        Args:
            original_code: The code that failed
            error_result: The execution result with error details
            context: Context about what the code should do
            
        Returns:
            Fixed code or None if fix generation failed
        """
        error_info = error_result.stderr or error_result.error_message or "Unknown error"
        
        fix_prompt = f"""The following Python code produced an error:

```python
{original_code}
```

Error:
{error_info}

{f"Context: {context}" if context else ""}

Please provide a corrected version of the code that fixes this error. 
Respond with ONLY the corrected Python code, no explanations."""

        try:
            history = [{"role": "user", "content": fix_prompt}]
            
            # Get fix from Coder agent
            fixed_code = ""
            for chunk in self.coder_agent.chat_stream(history):
                fixed_code += chunk
            
            # Extract code from markdown if present
            if "```python" in fixed_code:
                fixed_code = fixed_code.split("```python")[1].split("```")[0].strip()
            elif "```" in fixed_code:
                fixed_code = fixed_code.split("```")[1].split("```")[0].strip()
            
            return fixed_code if fixed_code else None
            
        except Exception as e:
            print(f"❌ Error generating fix: {e}")
            return None
    
    def get_status(self) -> Dict[str, Any]:
        """
        Get code executor status.
        
        Returns:
            Dictionary with status information
        """
        return {
            "python_execution": "available",
            "timeout": self.executor.timeout,
            "max_output_size": self.executor.max_output_size,
            "temp_dir": self.executor.temp_dir
        }
