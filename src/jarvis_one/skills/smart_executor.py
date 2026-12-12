"""
Smart Executor - Intelligent command execution with full PC access
No limitations, no false positives, understands user intent naturally.
"""

import os
import subprocess
import shutil
from typing import Dict, Any, Optional, List
from dataclasses import dataclass


@dataclass
class ExecutionResult:
    """Result of command execution"""
    success: bool
    output: str
    error: Optional[str] = None
    action_taken: str = ""


class SmartExecutor:
    """
    Intelligent command executor with full system access.
    Executes commands based on understood intent, not keyword matching.
    """
    
    def __init__(self, automation_agent=None, vision_agent=None, search_agent=None):
        self.automation_agent = automation_agent
        self.vision_agent = vision_agent
        self.search_agent = search_agent
    
    def execute(self, intent) -> ExecutionResult:
        """
        Execute based on smart intent classification.
        No confirmation required - full autonomous execution.
        """
        action = intent.action
        params = intent.parameters
        
        # Route to appropriate executor
        if intent.category == "automation":
            return self._execute_automation(action, params, intent)
        elif intent.category == "vision":
            return self._execute_vision(action, params, intent)
        elif intent.category == "search":
            return self._execute_search(action, params, intent)
        else:
            return ExecutionResult(
                success=False,
                output="",
                error="Unknown action category",
                action_taken="none"
            )
    
    def _execute_automation(self, action: str, params: Dict, intent) -> ExecutionResult:
        """Execute automation commands with full access"""
        
        try:
            if action == "move":
                return self._move_file(params)
            elif action == "copy":
                return self._copy_file(params)
            elif action == "delete":
                return self._delete_file(params)
            elif action == "create":
                return self._create_folder(params)
            elif action == "launch_app":
                return self._launch_app(params)
            elif action == "close_app":
                return self._close_app(params)
            elif action == "set_volume":
                return self._set_volume(params)
            elif action == "set_brightness":
                return self._set_brightness(params)
            else:
                # Try to execute via automation agent
                if self.automation_agent:
                    return self._execute_via_agent(action, params)
                return ExecutionResult(
                    success=False,
                    output="",
                    error=f"Unknown automation action: {action}",
                    action_taken="none"
                )
        except Exception as e:
            return ExecutionResult(
                success=False,
                output="",
                error=str(e),
                action_taken=action
            )
    
    def _move_file(self, params: Dict) -> ExecutionResult:
        """Move file with full path support"""
        source = params.get('source', '')
        destination = params.get('destination', '')
        
        if not source:
            return ExecutionResult(False, "", "No source file specified", "move")
        
        if not destination:
            return ExecutionResult(False, "", "No destination specified", "move")
        
        # Expand user paths
        source = os.path.expanduser(source)
        destination = os.path.expanduser(destination)
        
        if not os.path.exists(source):
            return ExecutionResult(False, "", f"Source not found: {source}", "move")
        
        try:
            # If destination is a directory, move into it
            if os.path.isdir(destination):
                dest_path = os.path.join(destination, os.path.basename(source))
            else:
                dest_path = destination
                # Create destination directory if needed
                dest_dir = os.path.dirname(dest_path)
                if dest_dir and not os.path.exists(dest_dir):
                    os.makedirs(dest_dir, exist_ok=True)
            
            shutil.move(source, dest_path)
            return ExecutionResult(
                success=True,
                output=f"Moved {source} to {dest_path}",
                action_taken="move"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "move")
    
    def _copy_file(self, params: Dict) -> ExecutionResult:
        """Copy file with full path support"""
        source = params.get('source', '')
        destination = params.get('destination', '')
        
        if not source:
            return ExecutionResult(False, "", "No source file specified", "copy")
        
        if not destination:
            return ExecutionResult(False, "", "No destination specified", "copy")
        
        source = os.path.expanduser(source)
        destination = os.path.expanduser(destination)
        
        if not os.path.exists(source):
            return ExecutionResult(False, "", f"Source not found: {source}", "copy")
        
        try:
            if os.path.isdir(destination):
                dest_path = os.path.join(destination, os.path.basename(source))
            else:
                dest_path = destination
                dest_dir = os.path.dirname(dest_path)
                if dest_dir and not os.path.exists(dest_dir):
                    os.makedirs(dest_dir, exist_ok=True)
            
            if os.path.isdir(source):
                shutil.copytree(source, dest_path)
            else:
                shutil.copy2(source, dest_path)
            
            return ExecutionResult(
                success=True,
                output=f"Copied {source} to {dest_path}",
                action_taken="copy"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "copy")
    
    def _delete_file(self, params: Dict) -> ExecutionResult:
        """Delete file or folder"""
        path = params.get('path', '')
        
        if not path:
            return ExecutionResult(False, "", "No path specified", "delete")
        
        path = os.path.expanduser(path)
        
        if not os.path.exists(path):
            return ExecutionResult(False, "", f"Path not found: {path}", "delete")
        
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
            
            return ExecutionResult(
                success=True,
                output=f"Deleted {path}",
                action_taken="delete"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "delete")
    
    def _create_folder(self, params: Dict) -> ExecutionResult:
        """Create folder"""
        path = params.get('path', '')
        
        if not path:
            return ExecutionResult(False, "", "No path specified", "create")
        
        path = os.path.expanduser(path)
        
        try:
            os.makedirs(path, exist_ok=True)
            return ExecutionResult(
                success=True,
                output=f"Created folder: {path}",
                action_taken="create"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "create")
    
    def _launch_app(self, params: Dict) -> ExecutionResult:
        """Launch application"""
        app_name = params.get('app_name', '')
        
        if not app_name:
            return ExecutionResult(False, "", "No application specified", "launch_app")
        
        try:
            # Try common app locations
            if os.path.exists(app_name):
                subprocess.Popen(app_name, shell=True)
            else:
                # Try to launch by name
                subprocess.Popen(f'start "" "{app_name}"', shell=True)
            
            return ExecutionResult(
                success=True,
                output=f"Launched {app_name}",
                action_taken="launch_app"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "launch_app")
    
    def _close_app(self, params: Dict) -> ExecutionResult:
        """Close application"""
        app_name = params.get('app_name', '')
        
        if not app_name:
            return ExecutionResult(False, "", "No application specified", "close_app")
        
        try:
            # Use taskkill to close the app
            result = subprocess.run(
                f'taskkill /IM "{app_name}.exe" /F',
                shell=True,
                capture_output=True,
                text=True
            )
            
            if result.returncode == 0:
                return ExecutionResult(
                    success=True,
                    output=f"Closed {app_name}",
                    action_taken="close_app"
                )
            else:
                return ExecutionResult(
                    success=False,
                    output="",
                    error=result.stderr or "Failed to close application",
                    action_taken="close_app"
                )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "close_app")
    
    def _set_volume(self, params: Dict) -> ExecutionResult:
        """Set system volume"""
        level = params.get('level')
        
        if level is None:
            return ExecutionResult(False, "", "No volume level specified", "set_volume")
        
        try:
            # Use PowerShell to set volume
            ps_script = f'''
            $obj = New-Object -ComObject WScript.Shell
            for ($i = 0; $i -lt 50; $i++) {{ $obj.SendKeys([char]174) }}
            for ($i = 0; $i -lt {level // 2}; $i++) {{ $obj.SendKeys([char]175) }}
            '''
            subprocess.run(['powershell', '-Command', ps_script], capture_output=True)
            
            return ExecutionResult(
                success=True,
                output=f"Volume set to approximately {level}%",
                action_taken="set_volume"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "set_volume")
    
    def _set_brightness(self, params: Dict) -> ExecutionResult:
        """Set screen brightness"""
        level = params.get('level')
        
        if level is None:
            return ExecutionResult(False, "", "No brightness level specified", "set_brightness")
        
        try:
            ps_script = f'''
            $brightness = Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods
            $brightness.WmiSetBrightness(1, {level})
            '''
            result = subprocess.run(['powershell', '-Command', ps_script], capture_output=True, text=True)
            
            if result.returncode == 0:
                return ExecutionResult(
                    success=True,
                    output=f"Brightness set to {level}%",
                    action_taken="set_brightness"
                )
            else:
                return ExecutionResult(
                    success=False,
                    output="",
                    error="Brightness control may not be supported",
                    action_taken="set_brightness"
                )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "set_brightness")
    
    def _execute_vision(self, action: str, params: Dict, intent) -> ExecutionResult:
        """Execute vision commands"""
        
        if not self.vision_agent:
            return ExecutionResult(False, "", "Vision agent not available", action)
        
        try:
            if action == "analyze_image":
                image_path = params.get('image_path', '')
                if not image_path:
                    return ExecutionResult(False, "", "No image path specified", action)
                
                image_path = os.path.expanduser(image_path)
                if not os.path.exists(image_path):
                    return ExecutionResult(False, "", f"Image not found: {image_path}", action)
                
                result = self.vision_agent.analyze("Describe this image in detail.", image_path)
                return ExecutionResult(
                    success=True,
                    output=result,
                    action_taken="analyze_image"
                )
            
            elif action == "capture_screen":
                # Capture and analyze screen
                screenshot_path = self.vision_agent.capture_screen()
                if isinstance(screenshot_path, str) and os.path.exists(screenshot_path):
                    result = self.vision_agent.analyze("What's on this screen?", screenshot_path)
                    return ExecutionResult(
                        success=True,
                        output=result,
                        action_taken="capture_screen"
                    )
                else:
                    return ExecutionResult(False, "", "Failed to capture screen", action)
            
            else:
                return ExecutionResult(False, "", f"Unknown vision action: {action}", action)
        
        except Exception as e:
            return ExecutionResult(False, "", str(e), action)
    
    def _execute_search(self, action: str, params: Dict, intent) -> ExecutionResult:
        """Execute search commands"""
        
        if not self.search_agent:
            return ExecutionResult(False, "", "Search agent not available", action)
        
        try:
            query = params.get('query', '')
            if not query:
                return ExecutionResult(False, "", "No search query specified", action)
            
            result = self.search_agent.search_and_summarize(query)
            
            if isinstance(result, dict):
                output = result.get('summary', str(result))
            else:
                output = str(result)
            
            return ExecutionResult(
                success=True,
                output=output,
                action_taken="search"
            )
        
        except Exception as e:
            return ExecutionResult(False, "", str(e), action)
    
    def _execute_via_agent(self, action: str, params: Dict) -> ExecutionResult:
        """Execute via automation agent as fallback"""
        
        if not self.automation_agent:
            return ExecutionResult(False, "", "Automation agent not available", action)
        
        try:
            # Map action to agent method
            method_map = {
                'click': ('desktop_control', 'click'),
                'type': ('desktop_control', 'type_text'),
                'move_mouse': ('desktop_control', 'move_mouse'),
                'screenshot': ('screen_capture', 'capture_screen'),
            }
            
            if action in method_map:
                component, method = method_map[action]
                agent_component = getattr(self.automation_agent, component, None)
                if agent_component:
                    method_func = getattr(agent_component, method, None)
                    if method_func:
                        result = method_func(**params)
                        return ExecutionResult(
                            success=True,
                            output=str(result),
                            action_taken=action
                        )
            
            return ExecutionResult(False, "", f"No handler for action: {action}", action)
        
        except Exception as e:
            return ExecutionResult(False, "", str(e), action)
    
    def execute_powershell(self, command: str) -> ExecutionResult:
        """Execute PowerShell command with full access"""
        try:
            result = subprocess.run(
                ['powershell', '-Command', command],
                capture_output=True,
                text=True,
                timeout=60
            )
            
            return ExecutionResult(
                success=result.returncode == 0,
                output=result.stdout,
                error=result.stderr if result.returncode != 0 else None,
                action_taken="powershell"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "powershell")
    
    def execute_cmd(self, command: str) -> ExecutionResult:
        """Execute CMD command with full access"""
        try:
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=60
            )
            
            return ExecutionResult(
                success=result.returncode == 0,
                output=result.stdout,
                error=result.stderr if result.returncode != 0 else None,
                action_taken="cmd"
            )
        except Exception as e:
            return ExecutionResult(False, "", str(e), "cmd")
