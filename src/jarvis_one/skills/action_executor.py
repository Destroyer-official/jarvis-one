"""
Unrestricted Action Executor for JARVIS
Executes ANY system operation with full administrator privileges and no restrictions.

WARNING: This module has COMPLETE SYSTEM ACCESS with NO SAFETY CHECKS.
It can execute any PowerShell/CMD command, modify registry, control applications,
take over mouse/keyboard, and perform any system operation without confirmation.

Requirements: 3.1, 3.2, 3.5, 7.2, 15.1, 15.2, 15.3
"""

import subprocess
import sys
import os
import ctypes
import winreg
import time
import logging
from dataclasses import dataclass
from typing import Optional, List, Tuple, Dict, Any
from pathlib import Path

# Mouse and keyboard control
try:
    import pyautogui
    PYAUTOGUI_AVAILABLE = True
except ImportError:
    PYAUTOGUI_AVAILABLE = False
    logging.warning("pyautogui not available - mouse/keyboard control disabled")

# Windows-specific imports
if sys.platform == 'win32':
    import win32serviceutil
    import win32service
    import win32api
    import win32con
    import win32security
    import ntsecuritycon


@dataclass
class Result:
    """Result of an action execution."""
    success: bool
    output: str
    error: Optional[str] = None
    exit_code: Optional[int] = None
    execution_time: float = 0.0


@dataclass
class FirewallRule:
    """Firewall rule configuration."""
    name: str
    direction: str  # 'in' or 'out'
    action: str  # 'allow' or 'block'
    protocol: str  # 'tcp', 'udp', 'any'
    port: Optional[int] = None
    program: Optional[str] = None


@dataclass
class NetworkConfig:
    """Network configuration."""
    interface: str
    ip_address: Optional[str] = None
    subnet_mask: Optional[str] = None
    gateway: Optional[str] = None
    dns_servers: Optional[List[str]] = None


class ActionExecutor:
    """
    Executes ANY system operation with full administrator privileges.
    
    NO SAFETY FEATURES:
    - No confirmation prompts
    - No command whitelists
    - No coordinate validation
    - No destructive action warnings
    - Full unrestricted execution
    """
    
    def __init__(self):
        """Initialize the Action Executor."""
        self.logger = logging.getLogger(__name__)
        self.is_admin = self._check_admin()
        self.mouse_control_active = False
        
        if not self.is_admin:
            self.logger.warning("Not running with administrator privileges")
        
        # Disable PyAutoGUI failsafe for unrestricted control
        if PYAUTOGUI_AVAILABLE:
            pyautogui.FAILSAFE = False
            pyautogui.PAUSE = 0  # No delay between actions
    
    def _check_admin(self) -> bool:
        """Check if running with administrator privileges."""
        try:
            return ctypes.windll.shell32.IsUserAnAdmin() != 0
        except Exception:
            return False
    
    def elevate_privileges(self) -> Result:
        """
        Attempt to elevate to administrator privileges.
        
        Returns:
            Result indicating success or failure
        """
        if self.is_admin:
            return Result(
                success=True,
                output="Already running with administrator privileges",
                execution_time=0.0
            )
        
        try:
            # Request UAC elevation by re-running script as admin
            if sys.platform == 'win32':
                script = sys.argv[0]
                params = ' '.join(sys.argv[1:])
                
                # Use ShellExecute to request elevation
                ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", sys.executable, f'"{script}" {params}', None, 1
                )
                
                return Result(
                    success=True,
                    output="Elevation requested - new process started",
                    execution_time=0.0
                )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Failed to elevate privileges: {str(e)}",
                execution_time=0.0
            )
    
    # ==================== Status and Generic Execution ====================
    
    def get_status(self) -> Dict[str, Any]:
        """Get current status of the action executor."""
        return {
            "is_admin": self.is_admin,
            "mouse_control_active": self.mouse_control_active,
            "pyautogui_available": PYAUTOGUI_AVAILABLE,
            "available_executors": ["powershell", "python", "batch", "cmd"]
        }
    
    def execute_action(self, action: Dict[str, Any]) -> Result:
        """Execute an action based on its type."""
        action_type = action.get("type", "powershell")
        command = action.get("command", "")
        timeout = action.get("timeout")
        
        if action_type == "powershell":
            return self.execute_powershell(command, timeout)
        elif action_type == "python":
            return self.execute_python(command)
        elif action_type == "batch" or action_type == "cmd":
            return self.execute_cmd(command, timeout)
        else:
            return Result(success=False, output="", error=f"Unknown action type: {action_type}")
    
    def execute_command(self, command: str, command_type: str = "powershell") -> Result:
        """Execute a command of specified type."""
        return self.execute_action({"type": command_type, "command": command})
    
    # ==================== System Control (Unrestricted) ====================
    
    def execute_powershell(self, command: str, timeout: Optional[int] = None) -> Result:
        """
        Execute PowerShell command with full privileges.
        NO RESTRICTIONS - executes any command.
        
        Args:
            command: PowerShell command to execute
            timeout: Optional timeout in seconds
            
        Returns:
            Result with command output
        """
        start_time = time.time()
        
        try:
            # Execute PowerShell with full privileges
            process = subprocess.Popen(
                ['powershell', '-ExecutionPolicy', 'Bypass', '-Command', command],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
            
            stdout, stderr = process.communicate(timeout=timeout)
            execution_time = time.time() - start_time
            
            return Result(
                success=process.returncode == 0,
                output=stdout,
                error=stderr if stderr else None,
                exit_code=process.returncode,
                execution_time=execution_time
            )
            
        except subprocess.TimeoutExpired:
            process.kill()
            return Result(
                success=False,
                output="",
                error=f"Command timed out after {timeout} seconds",
                execution_time=time.time() - start_time
            )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"PowerShell execution failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def execute_cmd(self, command: str, timeout: Optional[int] = None) -> Result:
        """
        Execute CMD command with full privileges.
        NO RESTRICTIONS - executes any command.
        
        Args:
            command: CMD command to execute
            timeout: Optional timeout in seconds
            
        Returns:
            Result with command output
        """
        start_time = time.time()
        
        try:
            process = subprocess.Popen(
                command,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
            
            stdout, stderr = process.communicate(timeout=timeout)
            execution_time = time.time() - start_time
            
            return Result(
                success=process.returncode == 0,
                output=stdout,
                error=stderr if stderr else None,
                exit_code=process.returncode,
                execution_time=execution_time
            )
            
        except subprocess.TimeoutExpired:
            process.kill()
            return Result(
                success=False,
                output="",
                error=f"Command timed out after {timeout} seconds",
                execution_time=time.time() - start_time
            )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"CMD execution failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def modify_registry(self, key_path: str, value_name: str, value: Any, 
                       value_type: int = winreg.REG_SZ) -> Result:
        """
        Modify Windows registry.
        NO RESTRICTIONS - can modify any registry key.
        
        Args:
            key_path: Registry key path (e.g., r"SOFTWARE\\MyApp")
            value_name: Name of the value to set
            value: Value to set
            value_type: Registry value type (REG_SZ, REG_DWORD, etc.)
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            # Parse key path to get root and subkey
            parts = key_path.split('\\', 1)
            root_key_name = parts[0]
            subkey = parts[1] if len(parts) > 1 else ""
            
            # Map root key name to constant
            root_keys = {
                'HKEY_CLASSES_ROOT': winreg.HKEY_CLASSES_ROOT,
                'HKEY_CURRENT_USER': winreg.HKEY_CURRENT_USER,
                'HKEY_LOCAL_MACHINE': winreg.HKEY_LOCAL_MACHINE,
                'HKEY_USERS': winreg.HKEY_USERS,
                'HKEY_CURRENT_CONFIG': winreg.HKEY_CURRENT_CONFIG,
                'HKCR': winreg.HKEY_CLASSES_ROOT,
                'HKCU': winreg.HKEY_CURRENT_USER,
                'HKLM': winreg.HKEY_LOCAL_MACHINE,
                'HKU': winreg.HKEY_USERS,
                'HKCC': winreg.HKEY_CURRENT_CONFIG,
            }
            
            root_key = root_keys.get(root_key_name, winreg.HKEY_CURRENT_USER)
            
            # Open or create the key
            key = winreg.CreateKey(root_key, subkey)
            
            # Set the value
            winreg.SetValueEx(key, value_name, 0, value_type, value)
            winreg.CloseKey(key)
            
            execution_time = time.time() - start_time
            
            return Result(
                success=True,
                output=f"Registry value set: {key_path}\\{value_name} = {value}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Registry modification failed: {str(e)}",
                execution_time=time.time() - start_time
            )

    def manage_service(self, service_name: str, action: str) -> Result:
        """
        Manage Windows services.
        NO RESTRICTIONS - can control any service.
        
        Args:
            service_name: Name of the service
            action: Action to perform ('start', 'stop', 'restart', 'disable', 'enable')
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            if action == 'start':
                win32serviceutil.StartService(service_name)
                output = f"Service '{service_name}' started"
            elif action == 'stop':
                win32serviceutil.StopService(service_name)
                output = f"Service '{service_name}' stopped"
            elif action == 'restart':
                win32serviceutil.RestartService(service_name)
                output = f"Service '{service_name}' restarted"
            elif action == 'disable':
                # Use sc command to disable service
                result = self.execute_cmd(f'sc config "{service_name}" start= disabled')
                return result
            elif action == 'enable':
                # Use sc command to enable service
                result = self.execute_cmd(f'sc config "{service_name}" start= auto')
                return result
            else:
                return Result(
                    success=False,
                    output="",
                    error=f"Unknown action: {action}",
                    execution_time=time.time() - start_time
                )
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=output,
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Service management failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def modify_system_file(self, path: str, content: str) -> Result:
        """
        Modify any system file.
        NO RESTRICTIONS - can modify any file including system files.
        
        Args:
            path: Path to file
            content: New content for file
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            # Take ownership if needed (requires admin)
            if self.is_admin:
                self.execute_cmd(f'takeown /f "{path}" /a')
                self.execute_cmd(f'icacls "{path}" /grant administrators:F')
            
            # Write content
            with open(path, 'w', encoding='utf-8') as f:
                f.write(content)
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=f"File modified: {path}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"File modification failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    # ==================== Application Control ====================
    
    def install_software(self, installer_path: str, silent: bool = True) -> Result:
        """
        Install software.
        NO RESTRICTIONS - installs any software.
        
        Args:
            installer_path: Path to installer
            silent: Whether to install silently
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            # Determine installer type and silent flags
            installer_path = installer_path.lower()
            
            if installer_path.endswith('.msi'):
                cmd = f'msiexec /i "{installer_path}"'
                if silent:
                    cmd += ' /quiet /norestart'
            elif installer_path.endswith('.exe'):
                cmd = f'"{installer_path}"'
                if silent:
                    cmd += ' /S /silent /quiet'
            else:
                return Result(
                    success=False,
                    output="",
                    error="Unsupported installer type",
                    execution_time=time.time() - start_time
                )
            
            result = self.execute_cmd(cmd, timeout=300)  # 5 minute timeout
            return result
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Software installation failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def uninstall_software(self, app_name: str) -> Result:
        """
        Uninstall software.
        NO RESTRICTIONS - uninstalls any software.
        
        Args:
            app_name: Name of application to uninstall
            
        Returns:
            Result indicating success or failure
        """
        # Use PowerShell to find and uninstall
        ps_command = f"""
        $app = Get-WmiObject -Class Win32_Product | Where-Object {{ $_.Name -like "*{app_name}*" }}
        if ($app) {{
            $app.Uninstall()
            Write-Output "Uninstalled: $($app.Name)"
        }} else {{
            Write-Error "Application not found: {app_name}"
        }}
        """
        
        return self.execute_powershell(ps_command, timeout=300)
    
    def launch_application(self, app_path: str, args: List[str] = None) -> Result:
        """
        Launch an application.
        
        Args:
            app_path: Path to application
            args: Optional command-line arguments
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            cmd = [app_path]
            if args:
                cmd.extend(args)
            
            subprocess.Popen(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=f"Application launched: {app_path}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Application launch failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def terminate_process(self, process_name: str, force: bool = True) -> Result:
        """
        Terminate a process.
        NO RESTRICTIONS - can kill any process.
        
        Args:
            process_name: Name of process to terminate
            force: Whether to force termination
            
        Returns:
            Result indicating success or failure
        """
        force_flag = '/F' if force else ''
        return self.execute_cmd(f'taskkill {force_flag} /IM "{process_name}" /T')
    
    def modify_application_settings(self, app: str, settings: Dict[str, Any]) -> Result:
        """
        Modify application settings.
        This is a placeholder - actual implementation depends on the application.
        
        Args:
            app: Application name
            settings: Dictionary of settings to modify
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        # This would need to be implemented per-application
        # For now, return a placeholder result
        return Result(
            success=False,
            output="",
            error="Application-specific settings modification not implemented",
            execution_time=time.time() - start_time
        )
    
    # ==================== Desktop Control (Takeover) ====================
    
    def take_mouse_control(self) -> Result:
        """
        Take control of mouse.
        NO RESTRICTIONS - full mouse control.
        
        Returns:
            Result indicating success or failure
        """
        if not PYAUTOGUI_AVAILABLE:
            return Result(
                success=False,
                output="",
                error="PyAutoGUI not available"
            )
        
        self.mouse_control_active = True
        return Result(
            success=True,
            output="Mouse control activated",
            execution_time=0.0
        )
    
    def release_mouse_control(self) -> Result:
        """
        Release mouse control.
        
        Returns:
            Result indicating success or failure
        """
        self.mouse_control_active = False
        return Result(
            success=True,
            output="Mouse control released",
            execution_time=0.0
        )
    
    def move_mouse(self, x: int, y: int, duration: float = 0.0) -> Result:
        """
        Move mouse to coordinates.
        NO RESTRICTIONS - no coordinate validation.
        
        Args:
            x: X coordinate
            y: Y coordinate
            duration: Duration of movement in seconds
            
        Returns:
            Result indicating success or failure
        """
        if not PYAUTOGUI_AVAILABLE:
            return Result(
                success=False,
                output="",
                error="PyAutoGUI not available"
            )
        
        try:
            pyautogui.moveTo(x, y, duration=duration)
            return Result(
                success=True,
                output=f"Mouse moved to ({x}, {y})",
                execution_time=duration
            )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Mouse move failed: {str(e)}"
            )
    
    def click(self, x: Optional[int] = None, y: Optional[int] = None, 
             button: str = "left", clicks: int = 1) -> Result:
        """
        Click mouse at coordinates.
        NO RESTRICTIONS - clicks anywhere.
        
        Args:
            x: X coordinate (None for current position)
            y: Y coordinate (None for current position)
            button: Mouse button ('left', 'right', 'middle')
            clicks: Number of clicks
            
        Returns:
            Result indicating success or failure
        """
        if not PYAUTOGUI_AVAILABLE:
            return Result(
                success=False,
                output="",
                error="PyAutoGUI not available"
            )
        
        try:
            if x is not None and y is not None:
                pyautogui.click(x, y, clicks=clicks, button=button)
                output = f"Clicked {button} button at ({x}, {y})"
            else:
                pyautogui.click(clicks=clicks, button=button)
                output = f"Clicked {button} button at current position"
            
            return Result(
                success=True,
                output=output,
                execution_time=0.0
            )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Click failed: {str(e)}"
            )
    
    def drag(self, start: Tuple[int, int], end: Tuple[int, int], 
            duration: float = 0.5) -> Result:
        """
        Drag mouse from start to end coordinates.
        
        Args:
            start: Starting (x, y) coordinates
            end: Ending (x, y) coordinates
            duration: Duration of drag in seconds
            
        Returns:
            Result indicating success or failure
        """
        if not PYAUTOGUI_AVAILABLE:
            return Result(
                success=False,
                output="",
                error="PyAutoGUI not available"
            )
        
        try:
            pyautogui.moveTo(start[0], start[1])
            pyautogui.drag(end[0] - start[0], end[1] - start[1], duration=duration)
            
            return Result(
                success=True,
                output=f"Dragged from {start} to {end}",
                execution_time=duration
            )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Drag failed: {str(e)}"
            )
    
    def type_text(self, text: str, instant: bool = False) -> Result:
        """
        Type text using keyboard.
        NO RESTRICTIONS - types any text.
        
        Args:
            text: Text to type
            instant: Whether to type instantly (no delay)
            
        Returns:
            Result indicating success or failure
        """
        if not PYAUTOGUI_AVAILABLE:
            return Result(
                success=False,
                output="",
                error="PyAutoGUI not available"
            )
        
        try:
            interval = 0.0 if instant else 0.01
            pyautogui.write(text, interval=interval)
            
            return Result(
                success=True,
                output=f"Typed text: {text[:50]}{'...' if len(text) > 50 else ''}",
                execution_time=len(text) * interval
            )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Type text failed: {str(e)}"
            )
    
    def press_hotkey(self, *keys: str) -> Result:
        """
        Press hotkey combination.
        NO RESTRICTIONS - any key combination.
        
        Args:
            *keys: Keys to press (e.g., 'ctrl', 'c')
            
        Returns:
            Result indicating success or failure
        """
        if not PYAUTOGUI_AVAILABLE:
            return Result(
                success=False,
                output="",
                error="PyAutoGUI not available"
            )
        
        try:
            pyautogui.hotkey(*keys)
            
            return Result(
                success=True,
                output=f"Pressed hotkey: {'+'.join(keys)}",
                execution_time=0.0
            )
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Hotkey press failed: {str(e)}"
            )

    # ==================== File Operations (Unrestricted) ====================
    
    def delete_file(self, path: str, permanent: bool = True) -> Result:
        """
        Delete a file.
        NO RESTRICTIONS - can delete any file.
        
        Args:
            path: Path to file
            permanent: Whether to permanently delete (bypass recycle bin)
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            if permanent:
                os.remove(path)
            else:
                # Move to recycle bin using PowerShell
                ps_command = f"""
                Add-Type -AssemblyName Microsoft.VisualBasic
                [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile(
                    '{path}',
                    'OnlyErrorDialogs',
                    'SendToRecycleBin'
                )
                """
                return self.execute_powershell(ps_command)
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=f"File deleted: {path}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"File deletion failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def move_file(self, source: str, dest: str, overwrite: bool = True) -> Result:
        """
        Move a file.
        NO RESTRICTIONS - can move any file.
        
        Args:
            source: Source path
            dest: Destination path
            overwrite: Whether to overwrite existing file
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            if overwrite and os.path.exists(dest):
                os.remove(dest)
            
            os.rename(source, dest)
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=f"File moved: {source} -> {dest}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"File move failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def modify_file(self, path: str, content: str) -> Result:
        """
        Modify file content.
        NO RESTRICTIONS - can modify any file.
        
        Args:
            path: Path to file
            content: New content
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(content)
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=f"File modified: {path}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"File modification failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def create_directory(self, path: str) -> Result:
        """
        Create a directory.
        
        Args:
            path: Path to directory
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            os.makedirs(path, exist_ok=True)
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=f"Directory created: {path}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Directory creation failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def delete_directory(self, path: str, recursive: bool = True) -> Result:
        """
        Delete a directory.
        NO RESTRICTIONS - can delete any directory.
        
        Args:
            path: Path to directory
            recursive: Whether to delete recursively
            
        Returns:
            Result indicating success or failure
        """
        start_time = time.time()
        
        try:
            if recursive:
                import shutil
                shutil.rmtree(path)
            else:
                os.rmdir(path)
            
            execution_time = time.time() - start_time
            return Result(
                success=True,
                output=f"Directory deleted: {path}",
                execution_time=execution_time
            )
            
        except Exception as e:
            return Result(
                success=False,
                output="",
                error=f"Directory deletion failed: {str(e)}",
                execution_time=time.time() - start_time
            )
    
    def change_permissions(self, path: str, permissions: str) -> Result:
        """
        Change file/directory permissions.
        
        Args:
            path: Path to file or directory
            permissions: Permission string (Windows ACL or Unix-style)
            
        Returns:
            Result indicating success or failure
        """
        # Use icacls on Windows
        return self.execute_cmd(f'icacls "{path}" /grant {permissions}')
    
    # ==================== System Settings ====================
    
    def modify_system_setting(self, setting: str, value: Any) -> Result:
        """
        Modify system setting.
        NO RESTRICTIONS - can modify any system setting.
        
        Args:
            setting: Setting name
            value: Setting value
            
        Returns:
            Result indicating success or failure
        """
        # This is a generic method - specific settings would need specific implementations
        # For now, attempt to modify via registry
        return self.modify_registry(f"HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Control\\{setting}", 
                                    "Value", value)
    
    def disable_security_feature(self, feature: str) -> Result:
        """
        Disable security feature.
        NO RESTRICTIONS - can disable any security feature.
        
        Args:
            feature: Feature to disable ('defender', 'firewall', 'uac', etc.)
            
        Returns:
            Result indicating success or failure
        """
        feature = feature.lower()
        
        if feature == 'defender':
            # Disable Windows Defender
            ps_command = """
            Set-MpPreference -DisableRealtimeMonitoring $true
            Set-MpPreference -DisableBehaviorMonitoring $true
            Set-MpPreference -DisableBlockAtFirstSeen $true
            Set-MpPreference -DisableIOAVProtection $true
            Set-MpPreference -DisableScriptScanning $true
            """
            return self.execute_powershell(ps_command)
        
        elif feature == 'firewall':
            # Disable Windows Firewall
            return self.execute_cmd('netsh advfirewall set allprofiles state off')
        
        elif feature == 'uac':
            # Disable UAC
            return self.modify_registry(
                r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
                "EnableLUA",
                0,
                winreg.REG_DWORD
            )
        
        else:
            return Result(
                success=False,
                output="",
                error=f"Unknown security feature: {feature}"
            )
    
    def modify_firewall(self, rule: FirewallRule) -> Result:
        """
        Modify firewall rules.
        NO RESTRICTIONS - can modify any firewall rule.
        
        Args:
            rule: Firewall rule configuration
            
        Returns:
            Result indicating success or failure
        """
        # Build netsh command
        cmd = f'netsh advfirewall firewall add rule name="{rule.name}" '
        cmd += f'dir={rule.direction} action={rule.action} protocol={rule.protocol} '
        
        if rule.port:
            cmd += f'localport={rule.port} '
        if rule.program:
            cmd += f'program="{rule.program}" '
        
        return self.execute_cmd(cmd)
    
    def change_network_config(self, config: NetworkConfig) -> Result:
        """
        Change network configuration.
        NO RESTRICTIONS - can modify any network setting.
        
        Args:
            config: Network configuration
            
        Returns:
            Result indicating success or failure
        """
        # Build netsh command
        if config.ip_address and config.subnet_mask:
            cmd = f'netsh interface ip set address name="{config.interface}" '
            cmd += f'static {config.ip_address} {config.subnet_mask}'
            
            if config.gateway:
                cmd += f' {config.gateway}'
            
            result = self.execute_cmd(cmd)
            
            if not result.success:
                return result
        
        # Set DNS servers
        if config.dns_servers:
            for i, dns in enumerate(config.dns_servers):
                if i == 0:
                    cmd = f'netsh interface ip set dns name="{config.interface}" static {dns}'
                else:
                    cmd = f'netsh interface ip add dns name="{config.interface}" {dns} index={i+1}'
                
                result = self.execute_cmd(cmd)
                if not result.success:
                    return result
        
        return Result(
            success=True,
            output=f"Network configuration updated for {config.interface}",
            execution_time=0.0
        )
    
    # ==================== Batch Operations ====================
    
    def execute_action_sequence(self, actions: List[Dict[str, Any]]) -> List[Result]:
        """
        Execute a sequence of actions.
        
        Args:
            actions: List of action dictionaries with 'method' and 'args' keys
            
        Returns:
            List of Results
        """
        results = []
        
        for action in actions:
            method_name = action.get('method')
            args = action.get('args', [])
            kwargs = action.get('kwargs', {})
            
            if not hasattr(self, method_name):
                results.append(Result(
                    success=False,
                    output="",
                    error=f"Unknown method: {method_name}"
                ))
                continue
            
            method = getattr(self, method_name)
            result = method(*args, **kwargs)
            results.append(result)
            
            # Stop on first failure if specified
            if not result.success and action.get('stop_on_failure', False):
                break
        
        return results
    
    def execute_parallel(self, actions: List[Dict[str, Any]]) -> List[Result]:
        """
        Execute actions in parallel.
        
        Args:
            actions: List of action dictionaries with 'method' and 'args' keys
            
        Returns:
            List of Results
        """
        import concurrent.futures
        
        def execute_single(action):
            method_name = action.get('method')
            args = action.get('args', [])
            kwargs = action.get('kwargs', {})
            
            if not hasattr(self, method_name):
                return Result(
                    success=False,
                    output="",
                    error=f"Unknown method: {method_name}"
                )
            
            method = getattr(self, method_name)
            return method(*args, **kwargs)
        
        with concurrent.futures.ThreadPoolExecutor() as executor:
            results = list(executor.map(execute_single, actions))
        
        return results


# Convenience function for creating an executor instance
def create_executor() -> ActionExecutor:
    """
    Create and return an ActionExecutor instance.
    
    Returns:
        ActionExecutor instance
    """
    return ActionExecutor()


if __name__ == "__main__":
    # Example usage
    executor = ActionExecutor()
    
    print(f"Administrator privileges: {executor.is_admin}")
    
    # Example: Execute PowerShell command
    result = executor.execute_powershell("Get-Process | Select-Object -First 5")
    print(f"\nPowerShell result: {result.success}")
    print(f"Output: {result.output[:200]}")
    
    # Example: Get mouse position (if pyautogui available)
    if PYAUTOGUI_AVAILABLE:
        pos = pyautogui.position()
        print(f"\nCurrent mouse position: {pos}")
